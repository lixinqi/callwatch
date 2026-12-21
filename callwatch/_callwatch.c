/* Native filters for callwatch.
 *
 * Two filters share one hash table and one per-thread shadow stack:
 *
 *   c_native - CPython 3.12+, uses the internal ``_PyInterpreterFrame`` chain.
 *              No PyFrameObject is materialised on repeat hits.
 *   c_portable - public C API only.  On 3.12+ it is driven by sys.monitoring
 *              PY_START callbacks; on older versions by PyEval_SetProfile.
 *
 * Both modes compute a 64 bit stack key incrementally, keep the count in C and
 * call back into Python only the first time a key is seen (or on every hit when
 * deduplication is disabled).
 */

#define Py_BUILD_CORE_MODULE 1
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if PY_VERSION_HEX >= 0x030C0000 && defined(__has_include)
#  if __has_include("internal/pycore_frame.h")
#    include "internal/pycore_frame.h"
#    define CW_HAVE_FAST 1
#  endif
#endif
#ifndef CW_HAVE_FAST
#  define CW_HAVE_FAST 0
#endif

#if PY_VERSION_HEX >= 0x030B0000
#  define CW_FRAME_LASTI(frame) PyFrame_GetLasti(frame)
#else
#  define CW_FRAME_LASTI(frame) ((frame)->f_lasti)
#endif

#if defined(_MSC_VER)
#  define CW_TLS __declspec(thread)
#  define CW_ALWAYS_INLINE __forceinline
#elif defined(__GNUC__)
#  define CW_TLS _Thread_local
#  define CW_ALWAYS_INLINE __attribute__((always_inline)) inline
#else
#  define CW_TLS _Thread_local
#  define CW_ALWAYS_INLINE inline
#endif

#define CW_BUMP_EXISTING 0
#define CW_BUMP_NEW 1
#define CW_BUMP_SUPPRESSED 2

typedef struct {
    uint64_t key;
    uint64_t count;
    unsigned char fired;
} Entry;

typedef struct {
    void *frame;
    uintptr_t code;
    uint64_t prefix;
    int user;
} StackEntry;

typedef struct {
    PyCodeObject *code;
    int allowed;
} CodeEntry;

static Entry *g_table = NULL;
static size_t g_cap = 0;
static size_t g_used = 0;

static CodeEntry *g_codes = NULL;
static size_t g_codes_cap = 0;
static size_t g_codes_used = 0;
static PyObject *g_should_record = NULL;

static CW_TLS StackEntry *t_stack = NULL;
static CW_TLS size_t t_len = 0;
static CW_TLS size_t t_user_len = 0;
static CW_TLS size_t t_cap = 0;

static unsigned long long g_calls = 0;
static unsigned long long g_hits = 0;
static unsigned long long g_suppressed = 0;
static unsigned long long g_max_hits = 0;
static unsigned long long g_max_user_frames = 0;
static int g_dedupe = 1;
static CW_TLS int g_in_callback = 0;
static PyObject *g_cb = NULL;
/* Only used by the profile fallback when first-hit I/O is enabled. */
static PyObject *g_pending_io = NULL;
static PyObject *g_profile_return = NULL;

static void
clear_thread_stack(void)
{
    free(t_stack);
    t_stack = NULL;
    t_len = t_cap = 0;
    t_user_len = 0;
}

static void
clear_codes(void)
{
    for (size_t i = 0; i < g_codes_cap; i++) {
        if (g_codes[i].code) {
            Py_DECREF(g_codes[i].code);
        }
    }
    free(g_codes);
    g_codes = NULL;
    g_codes_cap = g_codes_used = 0;
}

static void
reset_state(void)
{
    free(g_table);
    g_table = NULL;
    g_cap = g_used = 0;
    clear_thread_stack();
    clear_codes();
    Py_CLEAR(g_should_record);
    Py_CLEAR(g_pending_io);
    Py_CLEAR(g_profile_return);
    g_calls = g_hits = g_suppressed = 0;
    g_max_hits = 0;
    g_max_user_frames = 0;
    g_dedupe = 1;
    g_in_callback = 0;
}

static void
table_grow(void)
{
    size_t newcap = g_cap ? g_cap * 2 : 4096;
    Entry *tab = calloc(newcap, sizeof(Entry));
    if (!tab) {
        return;
    }
    for (size_t i = 0; i < g_cap; i++) {
        if (g_table[i].count) {
            size_t j = (size_t)g_table[i].key & (newcap - 1);
            while (tab[j].count) {
                j = (j + 1) & (newcap - 1);
            }
            tab[j] = g_table[i];
        }
    }
    free(g_table);
    g_table = tab;
    g_cap = newcap;
}

static inline uint64_t
frame_hash(uintptr_t code, int line)
{
    return (uint64_t)code ^ (uint64_t)(unsigned int)line * 0x9E3779B1ULL;
}

static inline uint64_t
hash_combine(uint64_t seed, uint64_t value)
{
    return seed ^ (value + 0x9E3779B9ULL + (seed << 6) + (seed >> 2));
}

static int
bump(uint64_t key)
{
    if (!g_cap || g_used * 4 >= g_cap * 3) {
        table_grow();
    }
    if (!g_cap) {
        return CW_BUMP_SUPPRESSED;
    }
    size_t i = (size_t)key & (g_cap - 1);
    while (g_table[i].count) {
        if (g_table[i].key == key) {
            g_table[i].count++;
            return CW_BUMP_EXISTING;
        }
        i = (i + 1) & (g_cap - 1);
    }
    g_table[i].key = key;
    g_table[i].count = 1;
    g_used++;
    if (g_max_hits && g_used > g_max_hits) {
        g_table[i].fired = 1;
        g_suppressed++;
        return CW_BUMP_SUPPRESSED;
    }
    g_table[i].fired = 1;
    return CW_BUMP_NEW;
}

static void
fire(PyFrameObject *frame, uint64_t key)
{
    if (!g_cb || !frame || g_in_callback) {
        return;
    }
    PyObject *k = PyLong_FromUnsignedLongLong(key);
    if (!k) {
        PyErr_Clear();
        return;
    }
    g_in_callback++;
    PyObject *result = PyObject_CallFunctionObjArgs(g_cb, (PyObject *)frame, k, NULL);
    g_in_callback--;
    Py_DECREF(k);
    if (result) {
        Py_DECREF(result);
    }
    else {
        PyErr_Clear();
    }
}

static void
record(uint64_t key, PyFrameObject *frame)
{
    int status = bump(key);
    if (status == CW_BUMP_NEW) {
        fire(frame, key);
    }
    else if (status == CW_BUMP_EXISTING && !g_dedupe) {
        fire(frame, key);
    }
}

/* Same as record(), but only materialises the frame object when a callback is
 * actually needed.  This keeps the fast path free of PyFrameObject creation. */
static CW_ALWAYS_INLINE void
record_lazy(uint64_t key)
{
    int status = bump(key);
    if (status == CW_BUMP_NEW || (status == CW_BUMP_EXISTING && !g_dedupe)) {
        fire(PyEval_GetFrame(), key);
    }
}

static int
push_frame(void *frame, uintptr_t code, uint64_t prefix, int user)
{
    if (t_len == t_cap) {
        size_t newcap = t_cap ? t_cap * 2 : 256;
        StackEntry *ns = realloc(t_stack, newcap * sizeof(StackEntry));
        if (!ns) {
            return -1;
        }
        t_stack = ns;
        t_cap = newcap;
    }
    t_stack[t_len].frame = frame;
    t_stack[t_len].code = code;
    t_stack[t_len].prefix = prefix;
    t_stack[t_len].user = user;
    t_len++;
    if (user) {
        t_user_len++;
    }
    return 0;
}

static size_t
code_slot(PyCodeObject *code, size_t cap)
{
    return ((size_t)(uintptr_t)code >> 4) & (cap - 1);
}

static int
codes_grow(void)
{
    size_t newcap = g_codes_cap ? g_codes_cap * 2 : 256;
    CodeEntry *tab = calloc(newcap, sizeof(CodeEntry));
    if (!tab) {
        return -1;
    }
    for (size_t i = 0; i < g_codes_cap; i++) {
        if (!g_codes[i].code) {
            continue;
        }
        size_t j = code_slot(g_codes[i].code, newcap);
        while (tab[j].code) {
            j = (j + 1) & (newcap - 1);
        }
        tab[j] = g_codes[i];
    }
    free(g_codes);
    g_codes = tab;
    g_codes_cap = newcap;
    return 0;
}

/* Ask the Python scope predicate once per code object.  The cache keeps a
 * reference so a recycled code object address cannot inherit an old answer. */
static int
code_allowed(PyCodeObject *code)
{
    if (!g_should_record) {
        return 1;
    }
    if (!g_codes_cap || g_codes_used * 4 >= g_codes_cap * 3) {
        if (codes_grow() < 0) {
            return 1;
        }
    }
    size_t i = code_slot(code, g_codes_cap);
    while (g_codes[i].code) {
        if (g_codes[i].code == code) {
            return g_codes[i].allowed;
        }
        i = (i + 1) & (g_codes_cap - 1);
    }

    int allowed = 0;
    g_in_callback++;
    PyObject *answer = PyObject_CallOneArg(g_should_record, (PyObject *)code);
    g_in_callback--;
    if (answer) {
        allowed = PyObject_IsTrue(answer);
        Py_DECREF(answer);
        if (allowed < 0) {
            PyErr_Clear();
            allowed = 0;
        }
    }
    else {
        PyErr_Clear();
    }

    Py_INCREF(code);
    g_codes[i].code = code;
    g_codes[i].allowed = allowed;
    g_codes_used++;
    return allowed;
}

/* ------------------------------------------------------------------ */
/* c_native: internal interpreter frames (3.12+)                       */
/* ------------------------------------------------------------------ */

#if CW_HAVE_FAST

static void
seed_iframes(void)
{
    PyThreadState *ts = PyThreadState_Get();
    struct _PyInterpreterFrame *cur = ts->cframe->current_frame;
    struct _PyInterpreterFrame **frames = NULL;
    size_t n = 0, cap = 32;

    frames = malloc(cap * sizeof(*frames));
    if (!frames) {
        return;
    }
    while (cur) {
        if (n == cap) {
            size_t newcap = cap * 2;
            struct _PyInterpreterFrame **grown = realloc(frames, newcap * sizeof(*frames));
            if (!grown) {
                free(frames);
                return;
            }
            frames = grown;
            cap = newcap;
        }
        frames[n++] = cur;
        cur = cur->previous;
    }

    uint64_t prefix = 0;
    for (size_t i = n; i-- > 0;) {
        struct _PyInterpreterFrame *frame = frames[i];
        int offset = _PyInterpreterFrame_LASTI(frame);
        int user = code_allowed(frame->f_code);
        push_frame((void *)frame, (uintptr_t)frame->f_code, prefix, user);
        uint64_t value = user ? frame_hash((uintptr_t)frame->f_code, offset) : 0;
        prefix = hash_combine(prefix, value);
    }
    free(frames);
}

static CW_ALWAYS_INLINE void
fast_enter(struct _PyInterpreterFrame *callee, int callee_offset)
{
    struct _PyInterpreterFrame *caller = callee->previous;
    int callee_user = code_allowed(callee->f_code);

    while (t_len && t_stack[t_len - 1].frame != (void *)caller) {
        if (t_stack[t_len - 1].user) {
            t_user_len--;
        }
        t_len--;
    }

    uint64_t parent = 0;
    if (t_len) {
        StackEntry *top = &t_stack[t_len - 1];
        parent = top->prefix;
        uint64_t value = 0;
        if (top->user && caller) {
            value = frame_hash(top->code, _PyInterpreterFrame_LASTI(caller));
        }
        parent = hash_combine(parent, value);
    }
    else if (caller) {
        int caller_user = code_allowed(caller->f_code);
        uint64_t value = 0;
        if (caller_user) {
            value = frame_hash((uintptr_t)caller->f_code, _PyInterpreterFrame_LASTI(caller));
        }
        parent = hash_combine(parent, value);
    }

    uint64_t value = callee_user ? frame_hash((uintptr_t)callee->f_code, callee_offset) : 0;
    uint64_t key = hash_combine(parent, value);
    push_frame((void *)callee, (uintptr_t)callee->f_code, parent, callee_user);
    g_calls++;
    if (g_max_user_frames && t_user_len > g_max_user_frames) {
        return;
    }
    if (callee_user) {
        g_hits++;
        record_lazy(key);
    }
}

static PyObject *
probe_fast(PyObject *self, PyObject *const *args, Py_ssize_t nargs)
{
    if (g_in_callback) {
        Py_RETURN_NONE;
    }
    struct _PyInterpreterFrame *callee = PyThreadState_Get()->cframe->current_frame;
    if (callee) {
        fast_enter(callee, _PyInterpreterFrame_LASTI(callee));
    }
    Py_RETURN_NONE;
}

static PyObject *
probe_fast_resume(PyObject *self, PyObject *const *args, Py_ssize_t nargs)
{
    if (g_in_callback) {
        Py_RETURN_NONE;
    }
    struct _PyInterpreterFrame *callee = PyThreadState_Get()->cframe->current_frame;
    if (callee) {
        fast_enter(callee, _PyInterpreterFrame_LASTI(callee));
    }
    Py_RETURN_NONE;
}

#endif /* CW_HAVE_FAST */

/* ------------------------------------------------------------------ */
/* c_portable: public API, monitoring or PyEval_SetProfile              */
/* ------------------------------------------------------------------ */

static void
seed_pyframes(void)
{
    PyFrameObject *top = PyEval_GetFrame();
    if (!top) {
        return;
    }
    Py_INCREF(top);
    size_t n = 0, cap = 32;
    PyFrameObject **frames = malloc(cap * sizeof(*frames));
    if (!frames) {
        Py_DECREF(top);
        return;
    }
    PyFrameObject *cur = top;
    while (cur) {
        if (n == cap) {
            size_t newcap = cap * 2;
            PyFrameObject **grown = realloc(frames, newcap * sizeof(*frames));
            if (!grown) {
                break;
            }
            frames = grown;
            cap = newcap;
        }
        frames[n++] = cur;
        cur = PyFrame_GetBack(cur); /* new reference */
    }

    uint64_t prefix = 0;
    for (size_t i = n; i-- > 0;) {
        PyFrameObject *frame = frames[i];
        PyCodeObject *code = PyFrame_GetCode(frame);
        int offset = CW_FRAME_LASTI(frame);
        int user = code_allowed(code);
        push_frame((void *)frame, (uintptr_t)code, prefix, user);
        uint64_t value = user ? frame_hash((uintptr_t)code, offset) : 0;
        prefix = hash_combine(prefix, value);
        Py_XDECREF(code);
    }
    for (size_t i = 0; i < n; i++) {
        Py_DECREF(frames[i]);
    }
    free(frames);
}

static void
portable_enter(PyFrameObject *callee, PyFrameObject *caller, PyCodeObject *callee_code, int callee_offset)
{
    int callee_user = code_allowed(callee_code);

    while (t_len && t_stack[t_len - 1].frame != (void *)caller) {
        if (t_stack[t_len - 1].user) {
            t_user_len--;
        }
        t_len--;
    }

    uint64_t parent = 0;
    if (t_len) {
        StackEntry *top = &t_stack[t_len - 1];
        parent = top->prefix;
        uint64_t value = 0;
        if (top->user && caller) {
            value = frame_hash(top->code, CW_FRAME_LASTI(caller));
        }
        parent = hash_combine(parent, value);
    }
    else if (caller) {
        PyCodeObject *caller_code = PyFrame_GetCode(caller);
        int caller_user = code_allowed(caller_code);
        uint64_t value = 0;
        if (caller_user) {
            value = frame_hash((uintptr_t)caller_code, CW_FRAME_LASTI(caller));
        }
        parent = hash_combine(parent, value);
        Py_XDECREF(caller_code);
    }

    uint64_t value = callee_user ? frame_hash((uintptr_t)callee_code, callee_offset) : 0;
    uint64_t key = hash_combine(parent, value);
    push_frame((void *)callee, (uintptr_t)callee_code, parent, callee_user);
    g_calls++;
    if (g_max_user_frames && t_user_len > g_max_user_frames) {
        return;
    }
    if (callee_user) {
        g_hits++;
        record(key, callee);
    }
}

static PyObject *
probe_portable(PyObject *self, PyObject *const *args, Py_ssize_t nargs)
{
    if (g_in_callback) {
        Py_RETURN_NONE;
    }
    PyCodeObject *code = nargs ? (PyCodeObject *)args[0] : NULL;
    PyFrameObject *callee = PyEval_GetFrame();
    if (!callee || !code) {
        Py_RETURN_NONE;
    }
    PyFrameObject *caller = PyFrame_GetBack(callee);
    portable_enter(callee, caller, code, CW_FRAME_LASTI(callee));
    Py_XDECREF(caller);
    Py_RETURN_NONE;
}

static PyObject *
probe_portable_resume(PyObject *self, PyObject *const *args, Py_ssize_t nargs)
{
    if (g_in_callback) {
        Py_RETURN_NONE;
    }
    PyCodeObject *code = nargs ? (PyCodeObject *)args[0] : NULL;
    PyFrameObject *callee = PyEval_GetFrame();
    if (!callee || !code) {
        Py_RETURN_NONE;
    }
    PyFrameObject *caller = PyFrame_GetBack(callee);
    portable_enter(callee, caller, code, CW_FRAME_LASTI(callee));
    Py_XDECREF(caller);
    Py_RETURN_NONE;
}

static int
profile_hook(PyObject *obj, PyFrameObject *frame, int what, PyObject *arg)
{
    if (g_in_callback) {
        return 0;
    }
    if (what == PyTrace_CALL) {
        PyFrameObject *caller = PyFrame_GetBack(frame);
        PyCodeObject *code = PyFrame_GetCode(frame);
        if (code) {
            portable_enter(frame, caller, code, CW_FRAME_LASTI(frame));
            Py_DECREF(code);
        }
        Py_XDECREF(caller);
    }
    else if (what == PyTrace_RETURN && g_pending_io &&
             PyDict_GetItem(g_pending_io, (PyObject *)frame)) {
        /* Repeated hits stay in C, even inside another pending first call. */
        g_in_callback++;
        PyObject *result = PyObject_CallFunctionObjArgs(
            g_profile_return, (PyObject *)frame, arg ? arg : Py_None, NULL);
        g_in_callback--;
        if (result) {
            Py_DECREF(result);
        }
        else {
            PyErr_Clear();
        }
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* module functions                                                    */
/* ------------------------------------------------------------------ */

static PyObject *
start(PyObject *self, PyObject *args)
{
    PyObject *cb;
    PyObject *should_record = Py_None;
    PyObject *pending_io = NULL, *profile_return = NULL;
    int dedupe = 1;
    unsigned long long max_hits = 0;
    unsigned long long max_user_frames = 0;
    if (!PyArg_ParseTuple(args, "O|pKOKO!O", &cb, &dedupe, &max_hits, &should_record,
                          &max_user_frames, &PyDict_Type, &pending_io, &profile_return)) {
        return NULL;
    }
    if (pending_io && (!profile_return || !PyCallable_Check(profile_return))) {
        PyErr_SetString(PyExc_TypeError, "pending_io requires a return callback");
        return NULL;
    }
    reset_state();
    g_dedupe = dedupe;
    g_max_hits = max_hits;
    g_max_user_frames = max_user_frames;
    if (should_record != Py_None) {
        if (!PyCallable_Check(should_record)) {
            PyErr_SetString(PyExc_TypeError, "should_record must be callable or None");
            return NULL;
        }
        Py_INCREF(should_record);
        g_should_record = should_record;
    }
    Py_XINCREF(pending_io);
    g_pending_io = pending_io;
    Py_XINCREF(profile_return);
    g_profile_return = profile_return;
    Py_INCREF(cb);
    Py_XSETREF(g_cb, cb);
    Py_RETURN_NONE;
}

static PyObject *
seed(PyObject *self, PyObject *args)
{
    const char *mode = NULL;
    if (!PyArg_ParseTuple(args, "s", &mode)) {
        return NULL;
    }
    if (strcmp(mode, "c_native") == 0) {
#if CW_HAVE_FAST
        seed_iframes();
#else
        PyErr_SetString(PyExc_RuntimeError, "c_native filter is not built");
        return NULL;
#endif
    }
    else {
        seed_pyframes();
    }
    Py_RETURN_NONE;
}

static PyObject *
install_current_thread(PyObject *self, PyObject *args)
{
    PyEval_SetProfile(profile_hook, Py_None);
    Py_RETURN_NONE;
}

static PyObject *
uninstall_current_thread(PyObject *self, PyObject *args)
{
    PyEval_SetProfile(NULL, NULL);
    Py_RETURN_NONE;
}

static PyObject *
stop(PyObject *self, PyObject *args)
{
    Py_CLEAR(g_cb);

    PyObject *counts = PyDict_New();
    if (!counts) {
        return NULL;
    }
    for (size_t i = 0; i < g_cap; i++) {
        if (!g_table[i].count) {
            continue;
        }
        PyObject *key = PyLong_FromUnsignedLongLong(g_table[i].key);
        PyObject *count = PyLong_FromUnsignedLongLong(g_table[i].count);
        if (!key || !count) {
            Py_XDECREF(key);
            Py_XDECREF(count);
            Py_DECREF(counts);
            return NULL;
        }
        int rc = PyDict_SetItem(counts, key, count);
        Py_DECREF(key);
        Py_DECREF(count);
        if (rc < 0) {
            Py_DECREF(counts);
            return NULL;
        }
    }

    PyObject *result = Py_BuildValue("(KKKKO)", g_calls, g_hits,
                                     (unsigned long long)g_used,
                                     g_suppressed, counts);
    Py_DECREF(counts);
    reset_state();
    return result;
}

static PyObject *
capabilities(PyObject *self, PyObject *args)
{
    return Py_BuildValue("{s:O,s:O,s:s}",
                         "c_native", CW_HAVE_FAST ? Py_True : Py_False,
                         "c_portable", Py_True,
                         "version", PY_VERSION);
}

static PyMethodDef methods[] = {
    {"start", start, METH_VARARGS, "start(callback, dedupe=True, max_hits=0, should_record=None, max_user_code_stack_length=0, [pending_io, profile_return])"},
    {"seed", seed, METH_VARARGS, "seed stack from the current frames"},
    {"stop", stop, METH_NOARGS, "stop and return (calls, unique, suppressed, counts)"},
    {"install_current_thread", install_current_thread, METH_NOARGS, ""},
    {"uninstall_current_thread", uninstall_current_thread, METH_NOARGS, ""},
    {"capabilities", capabilities, METH_NOARGS, ""},
#if CW_HAVE_FAST
    {"probe_fast", (PyCFunction)(void (*)(void))probe_fast, METH_FASTCALL, ""},
    {"probe_fast_resume", (PyCFunction)(void (*)(void))probe_fast_resume, METH_FASTCALL, ""},
#endif
    {"probe_portable", (PyCFunction)(void (*)(void))probe_portable, METH_FASTCALL, ""},
    {"probe_portable_resume", (PyCFunction)(void (*)(void))probe_portable_resume, METH_FASTCALL, ""},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT,
    "_callwatch",
    "native filters for callwatch",
    -1,
    methods,
};

PyMODINIT_FUNC
PyInit__callwatch(void)
{
    return PyModule_Create(&module);
}
