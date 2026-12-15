/* Compact buffer for global and local sys.monitoring events on GIL-enabled CPython.
 * Only opaque code IDs are stored. Python retains the selected code objects
 * until decoding, and owns callback registration and source locations. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <time.h>

typedef struct {
    uintptr_t code;
    unsigned long tid;
    Py_ssize_t parent;
    int64_t start, end;
} Span;

typedef struct Thread {
    uint64_t state_id;
    unsigned long tid;
    Py_ssize_t top, depth, skipped;
    struct Thread *next;
} Thread;

/* Cache by identity. The Python selector owns strong references to every
 * accepted code until decoding. Cache entries also retain rejected codes. */
#define CACHE_SIZE 1024
typedef struct {
    PyObject *code;
    int enabled;
} Decision;

typedef struct {
    PyObject_HEAD
    PyObject *selector;
    Decision *cache;
    Span *rows;
    Thread *threads;
    Py_ssize_t size, capacity, limit, depth, suppressed, cursor;
    int timed, failed;
} Buffer;

static int64_t now_ns(void) {
#ifdef __APPLE__
    return (int64_t)clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return -1;
    return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
#endif
}

static PyObject *origin(Buffer *b, PyObject *unused) {
    return PyLong_FromLongLong(now_ns());
}

static Thread *get_thread(Buffer *b) {
    uint64_t id = PyThreadState_GetID(PyThreadState_Get());
    Thread *t = b->threads;
    while (t && t->state_id != id) t = t->next;
    if (!t) {
        t = PyMem_Calloc(1, sizeof(*t));
        if (!t) { b->failed = 1; return NULL; }
        t->state_id = id;
        t->tid = PyThread_get_thread_native_id();
        t->next = b->threads;
        b->threads = t;
    }
    return t;
}

/* A cache miss consults Python once per code object, not per event.
 * The local path bypasses filtering entirely. */
static int accepts(Buffer *b, PyObject *code) {
    if (!b->selector) return 1;
    Decision *slot = &b->cache[((uintptr_t)code >> 5) % CACHE_SIZE];
    if (slot->code == code) return slot->enabled;
    PyObject *result = PyObject_CallOneArg(b->selector, code);
    if (!result) {
        PyErr_Clear();
        b->failed = 1;
        return 0;
    }
    int enabled = result == Py_True;
    Py_DECREF(result);
    Py_XSETREF(slot->code, Py_NewRef(code));
    slot->enabled = enabled;
    return enabled;
}

/* IDs and parent links are one-based, zero means no parent. On allocation
 * failure stop collecting and report the failure outside the traced code. */
static PyObject *begin(Buffer *b, PyObject *const *args, Py_ssize_t n) {
    if (b->failed || !n || !accepts(b, args[0])) Py_RETURN_NONE;
    Thread *t = get_thread(b);
    if (!t) Py_RETURN_NONE;
    if ((b->limit && b->size >= b->limit) || t->depth == b->depth) {
        b->suppressed++;
        t->skipped++;
        Py_RETURN_NONE;
    }
    if (b->size == b->capacity) {
        if (b->capacity > PY_SSIZE_T_MAX / (2 * (Py_ssize_t)sizeof(Span))) {
            b->failed = 1;
            Py_RETURN_NONE;
        }
        Py_ssize_t cap = b->capacity ? 2 * b->capacity : 256;
        if (b->limit && cap > b->limit) cap = b->limit;
        Span *rows = PyMem_Realloc(b->rows, cap * sizeof(Span));
        if (!rows) { b->failed = 1; Py_RETURN_NONE; }
        b->rows = rows;
        b->capacity = cap;
    }
    Span *row = &b->rows[b->size++];
    row->code = (uintptr_t)args[0];
    row->tid = t->tid;
    row->parent = t->top;
    t->top = b->size;
    t->depth++;
    row->end = -1;
    row->start = b->timed ? now_ns() : 0;
    if (row->start < 0) b->failed = 1;
    Py_RETURN_NONE;
}

static PyObject *end(Buffer *b, PyObject *const *args, Py_ssize_t n) {
    if (b->failed || !n || !accepts(b, args[0])) Py_RETURN_NONE;
    Thread *t = get_thread(b);
    if (!t) Py_RETURN_NONE;
    if (t->skipped) { t->skipped--; Py_RETURN_NONE; }
    if (!t->top) Py_RETURN_NONE;  /* activation predates the window */
    Span *row = &b->rows[t->top - 1];
    if (row->code != (uintptr_t)args[0]) { b->failed = 1; Py_RETURN_NONE; }
    row->end = b->timed ? now_ns() : 0;
    if (row->end < 0) b->failed = 1;
    t->top = row->parent;
    t->depth--;
    Py_RETURN_NONE;
}

/* Only the optional metadata adapter asks for an event ID. */
static PyObject *current(Buffer *b, PyObject *unused) {
    Thread *t = get_thread(b);
    return PyLong_FromSsize_t(t && !t->skipped && !b->failed ? t->top : 0);
}

static PyObject *stats(Buffer *b, PyObject *unused) {
    return Py_BuildValue("ni", b->suppressed, b->failed);
}

static PyObject *next_row(PyObject *obj) {
    Buffer *b = (Buffer *)obj;
    if (b->cursor >= b->size) return NULL;
    Span *r = &b->rows[b->cursor++];
    return Py_BuildValue("KknLL", (unsigned long long)r->code, r->tid,
                         r->parent, (long long)r->start, (long long)r->end);
}

static void destroy(PyObject *obj) {
    Buffer *b = (Buffer *)obj;
    while (b->threads) {
        Thread *t = b->threads;
        b->threads = t->next;
        PyMem_Free(t);
    }
    Py_XDECREF(b->selector);
    if (b->cache) {
        for (int i = 0; i < CACHE_SIZE; i++) Py_XDECREF(b->cache[i].code);
        PyMem_Free(b->cache);
    }
    PyMem_Free(b->rows);
    Py_TYPE(obj)->tp_free(obj);
}

static PyObject *create(PyTypeObject *type, PyObject *args, PyObject *kwargs) {
    Py_ssize_t limit, depth;
    int timed;
    PyObject *selector = Py_None;
    if (!PyArg_ParseTuple(args, "nnp|O", &limit, &depth, &timed, &selector)) return NULL;
    if (limit < 0 || depth < -1 || !depth) {
        PyErr_SetString(PyExc_ValueError, "invalid event limit or depth");
        return NULL;
    }
    Buffer *b = (Buffer *)type->tp_alloc(type, 0);
    if (b) { b->limit = limit; b->depth = depth; b->timed = timed; }
    if (b && selector != Py_None) {
        b->cache = PyMem_Calloc(CACHE_SIZE, sizeof(Decision));
        if (!b->cache) { Py_DECREF(b); return PyErr_NoMemory(); }
        b->selector = Py_NewRef(selector);
    }
    return (PyObject *)b;
}

static PyMethodDef methods[] = {
    {"begin", (PyCFunction)begin, METH_FASTCALL, NULL},
    {"end", (PyCFunction)end, METH_FASTCALL, NULL},
    {"origin", (PyCFunction)origin, METH_NOARGS, NULL},
    {"current", (PyCFunction)current, METH_NOARGS, NULL},
    {"stats", (PyCFunction)stats, METH_NOARGS, NULL},
    {NULL}
};
static PyTypeObject BufferType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "callwatch._spans.Buffer",
    .tp_basicsize = sizeof(Buffer),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_new = create,
    .tp_dealloc = destroy,
    .tp_methods = methods,
    .tp_iter = PyObject_SelfIter,
    .tp_iternext = next_row,
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_spans", NULL, -1, NULL
};
PyMODINIT_FUNC PyInit__spans(void) {
    if (PyType_Ready(&BufferType) < 0) return NULL;
    PyObject *m = PyModule_Create(&module);
    if (m && PyModule_AddObjectRef(m, "Buffer", (PyObject *)&BufferType) < 0) {
        Py_DECREF(m);
        return NULL;
    }
    return m;
}
