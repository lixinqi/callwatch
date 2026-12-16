/* Compact buffer for global and local sys.monitoring events on GIL-enabled CPython.
 * Only opaque code IDs are stored. Python retains the selected code objects
 * until decoding, and owns callback registration and source locations. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <time.h>

typedef struct {
    uintptr_t code_id;
    unsigned long thread_id;
    Py_ssize_t parent_id;
    int64_t start_ns, end_ns;
} CallEvent;

typedef struct ThreadCallStack {
    uint64_t thread_state_id;
    unsigned long thread_id;
    Py_ssize_t current_event_id, depth, skipped_depth;
    struct ThreadCallStack *next;
} ThreadCallStack;

/* Cache by identity. The Python selector owns strong references to every
 * accepted code until decoding. Cache entries also retain rejected codes. */
#define FILTER_CACHE_SIZE 1024
typedef struct {
    PyObject *code;
    int accepted;
} FilterCacheEntry;

typedef struct {
    PyObject_HEAD
    PyObject *accept_code;
    FilterCacheEntry *filter_cache;
    CallEvent *events;
    ThreadCallStack *thread_stacks;
    Py_ssize_t event_count, capacity, max_events, max_depth, suppressed, read_index;
    int record_time, failed;
} EventBuffer;

static int64_t now_ns(void) {
#ifdef __APPLE__
    return (int64_t)clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
#else
    struct timespec timestamp;
    if (clock_gettime(CLOCK_MONOTONIC, &timestamp)) return -1;
    return (int64_t)timestamp.tv_sec * 1000000000 + timestamp.tv_nsec;
#endif
}

static PyObject *origin(EventBuffer *buffer, PyObject *unused) {
    return PyLong_FromLongLong(now_ns());
}

static ThreadCallStack *get_thread_stack(EventBuffer *buffer) {
    uint64_t thread_state_id = PyThreadState_GetID(PyThreadState_Get());
    ThreadCallStack *stack = buffer->thread_stacks;
    while (stack && stack->thread_state_id != thread_state_id) stack = stack->next;
    if (!stack) {
        stack = PyMem_Calloc(1, sizeof(*stack));
        if (!stack) { buffer->failed = 1; return NULL; }
        stack->thread_state_id = thread_state_id;
        stack->thread_id = PyThread_get_thread_native_id();
        stack->next = buffer->thread_stacks;
        buffer->thread_stacks = stack;
    }
    return stack;
}

/* A cache miss consults Python once per code object, not per event.
 * The local path bypasses filtering entirely. */
static int accepts_code(EventBuffer *buffer, PyObject *code) {
    if (!buffer->accept_code) return 1;
    FilterCacheEntry *slot = &buffer->filter_cache[((uintptr_t)code >> 5) % FILTER_CACHE_SIZE];
    if (slot->code == code) return slot->accepted;
    PyObject *result = PyObject_CallOneArg(buffer->accept_code, code);
    if (!result) {
        PyErr_Clear();
        buffer->failed = 1;
        return 0;
    }
    int accepted = result == Py_True;
    Py_DECREF(result);
    Py_XSETREF(slot->code, Py_NewRef(code));
    slot->accepted = accepted;
    return accepted;
}

/* Event IDs and parent links are one-based, zero means no parent. On allocation
 * failure stop collecting and report the failure outside the traced code. */
static PyObject *begin_event(EventBuffer *buffer, PyObject *const *args, Py_ssize_t arg_count) {
    if (buffer->failed || !arg_count || !accepts_code(buffer, args[0])) Py_RETURN_NONE;
    ThreadCallStack *stack = get_thread_stack(buffer);
    if (!stack) Py_RETURN_NONE;
    if ((buffer->max_events && buffer->event_count >= buffer->max_events) ||
        stack->depth == buffer->max_depth) {
        buffer->suppressed++;
        stack->skipped_depth++;
        Py_RETURN_NONE;
    }
    if (buffer->event_count == buffer->capacity) {
        if (buffer->capacity > PY_SSIZE_T_MAX / (2 * (Py_ssize_t)sizeof(CallEvent))) {
            buffer->failed = 1;
            Py_RETURN_NONE;
        }
        Py_ssize_t new_capacity = buffer->capacity ? 2 * buffer->capacity : 256;
        if (buffer->max_events && new_capacity > buffer->max_events) {
            new_capacity = buffer->max_events;
        }
        CallEvent *events = PyMem_Realloc(buffer->events, new_capacity * sizeof(CallEvent));
        if (!events) { buffer->failed = 1; Py_RETURN_NONE; }
        buffer->events = events;
        buffer->capacity = new_capacity;
    }
    CallEvent *event = &buffer->events[buffer->event_count++];
    event->code_id = (uintptr_t)args[0];
    event->thread_id = stack->thread_id;
    event->parent_id = stack->current_event_id;
    stack->current_event_id = buffer->event_count;
    stack->depth++;
    event->end_ns = -1;
    event->start_ns = buffer->record_time ? now_ns() : 0;
    if (event->start_ns < 0) buffer->failed = 1;
    Py_RETURN_NONE;
}

static PyObject *end_event(EventBuffer *buffer, PyObject *const *args, Py_ssize_t arg_count) {
    if (buffer->failed || !arg_count || !accepts_code(buffer, args[0])) Py_RETURN_NONE;
    ThreadCallStack *stack = get_thread_stack(buffer);
    if (!stack) Py_RETURN_NONE;
    if (stack->skipped_depth) { stack->skipped_depth--; Py_RETURN_NONE; }
    if (!stack->current_event_id) Py_RETURN_NONE;  /* activation predates the window */
    CallEvent *event = &buffer->events[stack->current_event_id - 1];
    if (event->code_id != (uintptr_t)args[0]) { buffer->failed = 1; Py_RETURN_NONE; }
    event->end_ns = buffer->record_time ? now_ns() : 0;
    if (event->end_ns < 0) buffer->failed = 1;
    stack->current_event_id = event->parent_id;
    stack->depth--;
    Py_RETURN_NONE;
}

/* Metadata and plugin hooks associate extra fields with this event ID. */
static PyObject *current(EventBuffer *buffer, PyObject *unused) {
    ThreadCallStack *stack = get_thread_stack(buffer);
    return PyLong_FromSsize_t(stack && !stack->skipped_depth && !buffer->failed ? stack->current_event_id : 0);
}

static PyObject *stats(EventBuffer *buffer, PyObject *unused) {
    return Py_BuildValue("ni", buffer->suppressed, buffer->failed);
}

static PyObject *next_event(PyObject *obj) {
    EventBuffer *buffer = (EventBuffer *)obj;
    if (buffer->read_index >= buffer->event_count) return NULL;
    CallEvent *event = &buffer->events[buffer->read_index++];
    return Py_BuildValue("KknLL", (unsigned long long)event->code_id, event->thread_id,
                         event->parent_id, (long long)event->start_ns, (long long)event->end_ns);
}

static void destroy_buffer(PyObject *obj) {
    EventBuffer *buffer = (EventBuffer *)obj;
    while (buffer->thread_stacks) {
        ThreadCallStack *stack = buffer->thread_stacks;
        buffer->thread_stacks = stack->next;
        PyMem_Free(stack);
    }
    Py_XDECREF(buffer->accept_code);
    if (buffer->filter_cache) {
        for (int i = 0; i < FILTER_CACHE_SIZE; i++) Py_XDECREF(buffer->filter_cache[i].code);
        PyMem_Free(buffer->filter_cache);
    }
    PyMem_Free(buffer->events);
    Py_TYPE(obj)->tp_free(obj);
}

static PyObject *create_buffer(PyTypeObject *type, PyObject *args, PyObject *kwargs) {
    Py_ssize_t max_events, max_depth;
    int record_time;
    PyObject *accept_code = Py_None;
    if (!PyArg_ParseTuple(args, "nnp|O", &max_events, &max_depth, &record_time, &accept_code)) return NULL;
    if (max_events < 0 || max_depth < -1 || !max_depth) {
        PyErr_SetString(PyExc_ValueError, "invalid event limit or depth");
        return NULL;
    }
    EventBuffer *buffer = (EventBuffer *)type->tp_alloc(type, 0);
    if (!buffer) return NULL;
    buffer->max_events = max_events;
    buffer->max_depth = max_depth;
    buffer->record_time = record_time;
    if (accept_code != Py_None) {
        buffer->filter_cache = PyMem_Calloc(FILTER_CACHE_SIZE, sizeof(FilterCacheEntry));
        if (!buffer->filter_cache) { Py_DECREF(buffer); return PyErr_NoMemory(); }
        buffer->accept_code = Py_NewRef(accept_code);
    }
    return (PyObject *)buffer;
}

static PyMethodDef buffer_methods[] = {
    {"begin", (PyCFunction)begin_event, METH_FASTCALL, NULL},
    {"end", (PyCFunction)end_event, METH_FASTCALL, NULL},
    {"origin", (PyCFunction)origin, METH_NOARGS, NULL},
    {"current", (PyCFunction)current, METH_NOARGS, NULL},
    {"stats", (PyCFunction)stats, METH_NOARGS, NULL},
    {NULL}
};
static PyTypeObject EventBufferType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "callwatch._event_buffer.EventBuffer",
    .tp_basicsize = sizeof(EventBuffer),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_new = create_buffer,
    .tp_dealloc = destroy_buffer,
    .tp_methods = buffer_methods,
    .tp_iter = PyObject_SelfIter,
    .tp_iternext = next_event,
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_event_buffer", NULL, -1, NULL
};
PyMODINIT_FUNC PyInit__event_buffer(void) {
    if (PyType_Ready(&EventBufferType) < 0) return NULL;
    PyObject *event_module = PyModule_Create(&module);
    if (event_module && PyModule_AddObjectRef(event_module, "EventBuffer", (PyObject *)&EventBufferType) < 0) {
        Py_DECREF(event_module);
        return NULL;
    }
    return event_module;
}
