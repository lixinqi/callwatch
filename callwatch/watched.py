"""Explicit function selection without wrappers. Code identity is the selector."""

from __future__ import annotations

import sys
import threading
import weakref
from time import monotonic_ns

from .timeline import Timeline

try:
    from ._spans import Buffer
except ImportError:
    Buffer = None

_selected = {}
_recordings = weakref.WeakSet()
_registry_lock = threading.RLock()


def watch(fn):
    """Register the underlying Python code and return the original callable."""
    target = getattr(fn, "__func__", fn)
    code = getattr(target, "__code__", None)
    if code is None:
        raise TypeError("watch requires a Python function or method")
    key = id(code)
    name = f"{target.__module__}:{target.__qualname__}"

    def discard(ref):
        with _registry_lock:
            if _selected.get(key, (None,))[0] is ref:
                del _selected[key]

    with _registry_lock:
        _selected[key] = (weakref.ref(code, discard), name)
        for recording in list(_recordings):
            recording._select(code, name)
    return fn


class _PythonBuffer:
    """Portable equivalent of _spans.Buffer, including per-thread nesting."""

    origin = staticmethod(monotonic_ns)

    def __init__(self, limit, depth, timed):
        self.limit, self.depth, self.timed = limit, depth, timed
        self.rows = []
        self.local = threading.local()
        self.suppressed = self.failed = 0
        self.lock = threading.Lock()

    def begin(self, code, *unused):
        if not hasattr(self.local, "stack"):
            self.local.stack = []
            self.local.tid = threading.get_native_id()
        stack = self.local.stack
        with self.lock:
            if (self.limit and len(self.rows) >= self.limit) or len(
                stack
            ) >= self.depth > 0:
                self.suppressed += 1
                stack.append(0)
                return
            row = [id(code), self.local.tid, stack[-1] if stack else 0, 0, -1]
            self.rows.append(row)
            stack.append(len(self.rows))
        if self.timed:
            row[3] = monotonic_ns()

    def end(self, code, *unused):
        end = monotonic_ns() if self.timed else 0
        stack = getattr(self.local, "stack", None)
        if stack:
            index = stack.pop()
            if index:
                row = self.rows[index - 1]
                if row[0] == id(code):
                    row[4] = end
                else:
                    self.failed = 1

    def stats(self):
        return self.suppressed, self.failed

    def __iter__(self):
        return iter(self.rows)


class _WatchedScope:
    scope = "watched"


class WatchedTimeline(Timeline):
    """Capture marked calls only. Materialize the normal event schema at stop."""

    def __init__(self, *, sequence=False, native=True, **kwargs):
        super().__init__(_WatchedScope(), **kwargs)
        if self.metadata or self.plugins or self.full:
            raise ValueError("watched mode only supports timing or sequence")
        self.sequence = sequence
        self._codes = {}
        self._native_requested = native
        self._buffer = None
        self.backend = "profile"

    def _select(self, code, name):
        if id(code) in self._codes:
            return
        self._codes[id(code)] = (code, name)
        if self._mon is not None:
            self._mon.set_local_events(self._tool_id, code, self._mask)

    def _exception(self, code, *unused):
        # PY_UNWIND and PY_THROW cannot be enabled locally.
        if id(code) in self._codes:
            self._buffer.end(code)

    def _throw(self, code, *unused):
        if id(code) in self._codes:
            self._buffer.begin(code)

    def _profile(self, frame, event, arg):
        # Pre-3.12, or both monitoring slots already claimed.
        if not self._running and threading.get_ident() != self._owner:
            sys.setprofile(self._prev_thread_profile)
            return
        if (
            self._running
            and event in ("call", "return")
            and id(frame.f_code) in self._codes
        ):
            if event == "call":
                self._buffer.begin(frame.f_code)
            else:
                self._buffer.end(frame.f_code)
        if self._chain:
            prev = (
                self._prev_profile
                if threading.get_ident() == self._owner
                else self._prev_thread_profile
            )
            if prev is not None:
                try:
                    prev(frame, event, arg)
                except Exception:  # noqa: BLE001 - isolate the existing profiler
                    self.errors["previous_profile"] += 1

    def start(self):
        if self._started:
            raise RuntimeError("create a fresh WatchedTimeline per recording")
        mon = getattr(sys, "monitoring", None)
        if mon:
            try:
                self._tool_id = self._claim_tool_id(mon)
            except RuntimeError:
                mon = None
        self._mon = mon
        try:
            cls = Buffer if mon and self._native_requested and Buffer else _PythonBuffer
            self._buffer = cls(
                self.max_hits, self.max_user_code_stack_length, not self.sequence
            )
            if mon:
                self._started = self._running = True
                self.backend = "local_c" if cls is Buffer else "local_python"
                ev = mon.events
                self._mask = ev.PY_START | ev.PY_RESUME | ev.PY_RETURN | ev.PY_YIELD
                self._callbacks = {
                    ev.PY_START: self._buffer.begin,
                    ev.PY_RESUME: self._buffer.begin,
                    ev.PY_RETURN: self._buffer.end,
                    ev.PY_YIELD: self._buffer.end,
                    ev.PY_UNWIND: self._exception,
                    ev.PY_THROW: self._throw,
                }
                for event, cb in self._callbacks.items():
                    mon.register_callback(self._tool_id, event, cb)
                mon.set_events(self._tool_id, ev.PY_UNWIND | ev.PY_THROW)
            else:
                super().start()
            self.origin_ns = self._buffer.origin()
            with _registry_lock:
                _recordings.add(self)
                for ref, name in list(_selected.values()):
                    code = ref()
                    if code is not None:
                        self._select(code, name)
        except BaseException:
            self._detach()
            raise

    def _detach(self):
        with _registry_lock:
            _recordings.discard(self)
            if self._mon is None:
                super().stop()
                return
            mon = self._mon
            try:
                mon.set_events(self._tool_id, 0)
                for code, _ in self._codes.values():
                    mon.set_local_events(self._tool_id, code, 0)
                for event in getattr(self, "_callbacks", {}):
                    mon.register_callback(self._tool_id, event, None)
            finally:
                mon.free_tool_id(self._tool_id)
                self._running = False
                self._mon = None
                self._callbacks = {}

    def stop(self):
        if not self._running:
            return
        self._detach()
        self.suppressed, failed = self._buffer.stats()
        if failed:
            self.errors["buffer"] += 1
        for index, (key, tid, parent, start, end) in enumerate(self._buffer, 1):
            code, name = self._codes[key]
            row = {
                "id": index,
                "target": name,
                "file": code.co_filename,
                "line": code.co_firstlineno,
                "caller_line": None,
                "thread_id": tid,
                "parent_id": parent or None,
            }
            if not self.sequence:
                row["start_ns"] = start
                if end >= 0:
                    duration = end - start
                    row.update(end_ns=end, duration_ns=duration, self_ns=duration)
                    if parent:
                        p = self.hits[parent - 1]
                        if "self_ns" in p:
                            p["self_ns"] -= duration
            elif end < 0:
                row["incomplete"] = True
            self.hits.append(row)
        self.calls_seen = len(self.hits) + self.suppressed
        self._buffer = None
        self._codes.clear()

    def as_dict(self):
        if self._running:
            raise RuntimeError("stop the watched recording before reading its events")
        if self.sequence:
            summary = {}
            incomplete = 0
            for e in self.hits:
                if e.get("incomplete"):
                    incomplete += 1
                else:
                    summary.setdefault(e["target"], {"calls": 0})["calls"] += 1
            data = self._report(summary, incomplete)
            data.update(format="callwatch/sequence-1")
            del data["clock"], data["origin_ns"]
        else:
            data = super().as_dict()
            data["clock"] = "monotonic_ns"
        data["backend"] = self.backend
        return data
