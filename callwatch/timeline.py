"""Opt-in host timeline. Only keep IDs and summaries, never frames or arguments."""

from __future__ import annotations

import json
import os
import sys
import threading
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from itertools import islice
from time import perf_counter_ns

from .recorder import Recorder, _legacy_qualname


class Plugin:
    """Optional extension. Return JSON primitives only. Hooks run in the application."""

    def recording(self, timeline):
        return nullcontext()

    def describe(self, value):
        return None

    def on_call(self, frame, event):
        pass

    def on_return(self, result, event):
        pass


class Timeline(Recorder):
    """One entry per active Python call segment, including generator resumptions."""

    def __init__(self, matcher, *, metadata=False, plugins=(), **kwargs):
        kwargs.setdefault("fmt", "json")
        super().__init__(matcher, **kwargs)
        if self.filter_name != "python" or self.fmt != "json":
            raise ValueError("timelines require the Python filter and JSON")
        self.plugins = tuple(plugins)
        self.metadata = metadata
        self._forward_checks = [
            p.include_forward for p in self.plugins if hasattr(p, "include_forward")
        ]
        self.errors = Counter()
        self._local = threading.local()
        self._contexts = ExitStack()
        self._running = False
        self._started = False
        self._callback = None
        self._pid = os.getpid()
        self._names = {}
        self._describing = threading.local()

    @property
    def events(self):
        return self.hits

    def start(self):
        if self._started:
            raise RuntimeError("create a fresh Timeline per recording")
        self._started = True
        try:
            for plugin in self.plugins:
                self._contexts.enter_context(plugin.recording(self))
            self._prev_profile = sys.getprofile()
            self._prev_thread_profile = getattr(threading, "getprofile", lambda: None)()
            self._owner = threading.get_ident()
            self._callback = self._profile
            self._chain = self._prev_profile is not None or self._prev_thread_profile is not None
            self.origin_ns = perf_counter_ns()
            self._running = True
            threading.setprofile(self._callback)
            sys.setprofile(self._callback)
        except BaseException:
            self._running = False
            self._contexts.close()
            raise

    def stop(self):
        if not self._running:
            return
        self._running = False
        if sys.getprofile() is self._callback:
            sys.setprofile(self._prev_profile)
        if getattr(threading, "getprofile", lambda: self._callback)() is self._callback:
            threading.setprofile(self._prev_thread_profile)
        self._callback = None
        self._contexts.close()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def _invoke(self, plugin, action, *args):
        try:
            return getattr(plugin, action)(*args)
        except Exception:  # noqa: BLE001 - isolate third-party callbacks
            self.errors[type(plugin).__name__ + "." + action] += 1

    def describe(self, value, depth=0):
        """Bound traversal, never stringify application data or inspect tensor values."""
        for plugin in self.plugins:
            info = self._invoke(plugin, "describe", value)
            if info is not None:
                return info
        kind = type(value)
        out = {"type": kind.__name__}
        if kind in (list, tuple, dict, str, bytes):
            out["length"] = len(value)
        if depth < 2 and kind in (tuple, list, dict):
            seq = value.values() if kind is dict else value
            out["items"] = [self.describe(x, depth + 1) for x in islice(seq, 8)]
        return out

    def _inputs(self, frame):
        code = frame.f_code
        count = code.co_argcount + code.co_kwonlyargcount
        count += bool(code.co_flags & 4) + bool(code.co_flags & 8)
        local = frame.f_locals
        return {k: self.describe(local[k]) for k in code.co_varnames[:count] if k in local}

    def _profile(self, frame, event, arg):
        if not self._running and threading.get_ident() != self._owner:
            # threading.setprofile only affects future threads. Retire the
            # observer in a long-lived worker at its next profile event.
            sys.setprofile(self._prev_thread_profile)
            self._end_worker_scope()
            return
        if event not in ("call", "return") and not self._chain:
            return
        if self._running:
            try:
                if event == "call":
                    self.calls_seen += 1
                    code = frame.f_code
                    matched = (
                        self.full
                        or self.matcher.match(code)
                        or (
                            self._forward_checks
                            and code.co_name == "forward"
                            and any(check(frame) for check in self._forward_checks)
                        )
                    )
                    if matched and not self._is_internal(code.co_filename):
                        self._enter(frame)
                elif event == "return":
                    stack = getattr(self._local, "stack", None)
                    if stack and stack[-1][0] == id(frame):
                        self._leave(stack, arg, perf_counter_ns())
            except Exception as exc:  # noqa: BLE001 - never raise into the target
                self.errors[type(exc).__name__] += 1
        if not self._chain:
            return
        previous = (
            self._prev_profile if threading.get_ident() == self._owner else self._prev_thread_profile
        )
        if previous is not None:
            try:
                previous(frame, event, arg)
            except Exception:  # noqa: BLE001 - isolate third-party callbacks
                self.errors["previous_profile"] += 1

    def _end_worker_scope(self):
        context = getattr(self._local, "worker_scope", None)
        if context is not None:
            self._local.worker_scope = None
            context.close()

    def _enter(self, frame):
        local = self._local
        if not hasattr(local, "stack"):
            local.stack = []
            local.tid = threading.get_native_id()
        stack = local.stack
        if self.max_user_code_stack_length != -1 and len(stack) >= self.max_user_code_stack_length:
            self.suppressed += 1
            return
        if self.max_hits and len(self.events) >= self.max_hits:
            self.suppressed += 1
            return
        code = frame.f_code
        name = self._names.get(id(code))
        if name is None or name[0] is not code:
            label = getattr(code, "co_qualname", None) or _legacy_qualname(frame)
            name = (code, f"{frame.f_globals.get('__name__', '')}:{label}")
            self._names[id(code)] = name
        parent = stack[-1][1] if stack else None
        caller = frame.f_back
        row = {
            "target": name[1],
            "file": code.co_filename,
            "line": code.co_firstlineno,
            "caller_line": caller.f_lineno if caller else None,
            "parent_id": parent["id"] if parent else None,
            "thread_id": local.tid,
        }
        aio = sys.modules.get("asyncio")
        if aio is not None and hasattr(aio, "current_task"):
            try:
                task = aio.current_task()
            except RuntimeError:
                task = None
            if task is not None:
                row["task_id"] = id(task)
        with self._lock:
            if self.max_hits and len(self.events) >= self.max_hits:
                self.suppressed += 1
                return
            row["id"] = len(self.events) + 1
            self.events.append(row)
        if self.plugins and not stack and threading.get_ident() != self._owner:
            # Operator modes are thread local. Enter them in the worker
            # responsible for the outermost matched frame.
            local.worker_scope = ExitStack()
            for plugin in self.plugins:
                if hasattr(plugin, "worker_scope"):
                    local.worker_scope.enter_context(plugin.worker_scope(self))
        if self.metadata or self.plugins:
            self._describing.active = True
            try:
                for plugin in self.plugins:
                    self._invoke(plugin, "on_call", frame, row)
                if self.metadata:
                    row["inputs"] = self._inputs(frame)
            finally:
                self._describing.active = False
        stack.append((id(frame), row))
        row["start_ns"] = perf_counter_ns()

    def _leave(self, stack, result, end):
        _, row = stack.pop()
        elapsed = end - row["start_ns"]
        row["end_ns"] = end
        row["duration_ns"] = elapsed
        row["self_ns"] = elapsed - row.pop("_child_ns", 0)
        if stack:
            parent = stack[-1][1]
            parent["_child_ns"] = parent.get("_child_ns", 0) + elapsed
        if self.metadata or self.plugins:
            self._describing.active = True
            try:
                if self.metadata:
                    row["output"] = self.describe(result)
                for plugin in self.plugins:
                    self._invoke(plugin, "on_return", result, row)
            finally:
                self._describing.active = False

        if self.plugins and not stack:
            self._end_worker_scope()

    @contextmanager
    def pause_operators(self):
        local = self._describing
        old = getattr(local, "active", False)
        local.active = True
        try:
            yield
        finally:
            local.active = old

    def current_event(self):
        """For external collectors running on the same thread."""
        stack = getattr(self._local, "stack", None)
        if not self._running or not stack or getattr(self._describing, "active", False):
            return None
        if self.suppressed:
            return None
        return stack[-1][1]

    def as_dict(self):
        summary = {}
        incomplete = 0
        for row in self.events:
            if "end_ns" not in row:
                incomplete += 1
                continue
            entry = summary.setdefault(row["target"], {"calls": 0, "duration_ns": 0, "self_ns": 0})
            entry["calls"] += 1
            entry["duration_ns"] += row["duration_ns"]
            entry["self_ns"] += row["self_ns"]
        return self._report(summary, incomplete)

    def _report(self, summary, incomplete):
        return {
            "format": "callwatch/timeline-1",
            "clock": "perf_counter_ns",
            "pid": self._pid,
            "origin_ns": self.origin_ns,
            "scope": "all" if self.full else self.matcher.scope,
            "stats": {
                "calls": self.calls_seen,
                "events": len(self.events),
                "incomplete": incomplete,
                "suppressed": self.suppressed,
                "errors": dict(self.errors),
            },
            "events": self.events,
            "summary": summary,
        }

    def finish(self):
        # Use the C JSON encoder per bounded chunk, rather than issuing a
        # write per individual token or allocating another full trace.
        data = self.as_dict()
        events = data.pop("events")
        encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
        self.stream.write(encode(data)[:-1] + ',"events":[')
        for start in range(0, len(events), 1024):
            if start:
                self.stream.write(",")
            self.stream.write(encode(events[start : start + 1024])[1:-1])
        self.stream.write("]}\n")
        self.stream.flush()
