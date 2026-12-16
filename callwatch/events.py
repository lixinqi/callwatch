"""One event buffer for automatic, directory and marked function monitoring."""

from __future__ import annotations

import json
import os
import sys
import threading
import weakref
from collections import Counter
from contextlib import ExitStack, nullcontext
from functools import partial
from itertools import islice
from time import monotonic_ns

from .matcher import UserCodeMatcher
from .recorder import (
    TOOL_DIR,
    Recorder,
    _legacy_qualname,
    claim_tool_id,
    function_label,
    monitoring_api,
)

try:
    from ._event_buffer import EventBuffer
except ImportError:
    EventBuffer = None

_marked_functions = {}
_active_recorders = weakref.WeakSet()
_registry_lock = threading.RLock()


def _outside_event_recorder(code):
    # Keep the extra recorder's own lifecycle out of the native --all quota.
    return code.co_filename != __file__


def _function_info(function):
    target = getattr(function, "__func__", function)
    code = getattr(target, "__code__", None)
    if code is None:
        raise TypeError("watch requires a Python function or method")
    return code, function_label(target.__module__, target.__qualname__)


def unwatch(function):
    """Remove a global marker for future recording windows."""
    code, _ = _function_info(function)
    with _registry_lock:
        return _marked_functions.pop(id(code), None) is not None


def clear_watched():
    """Clear global markers without changing already open windows."""
    with _registry_lock:
        _marked_functions.clear()


def watch(fn):
    """Register the underlying Python code and return the original callable."""
    code, name = _function_info(fn)
    code_id = id(code)

    def discard(code_ref):
        with _registry_lock:
            if _marked_functions.get(code_id, (None,))[0] is code_ref:
                del _marked_functions[code_id]

    with _registry_lock:
        _marked_functions[code_id] = (weakref.ref(code, discard), name)
        for recording in list(_active_recorders):
            recording._mark_function(code, name)
    return fn


class _PythonEventBuffer:
    """Portable equivalent of _event_buffer.EventBuffer, including per-thread nesting."""

    origin = staticmethod(monotonic_ns)

    def __init__(self, max_events, max_depth, record_time, accept_code=None):
        if max_events < 0 or max_depth < -1 or max_depth == 0:
            raise ValueError("invalid event limit or depth")
        self.accept_code = accept_code
        self.max_events, self.max_depth, self.record_time = (
            max_events,
            max_depth,
            record_time,
        )
        self.events = []
        self.local = threading.local()
        self.suppressed = self.failed = 0
        self.lock = threading.Lock()

    def begin(self, code, *unused):
        if self.failed or (self.accept_code and not self.accept_code(code)):
            return
        if not hasattr(self.local, "stack"):
            self.local.stack = []
            self.local.thread_id = threading.get_native_id()
        stack = self.local.stack
        with self.lock:
            if (self.max_events and len(self.events) >= self.max_events) or len(
                stack
            ) >= self.max_depth > 0:
                self.suppressed += 1
                stack.append(0)
                return
            event = [id(code), self.local.thread_id, stack[-1] if stack else 0, 0, -1]
            self.events.append(event)
            stack.append(len(self.events))
        if self.record_time:
            event[3] = monotonic_ns()

    def end(self, code, *unused):
        if self.failed or (self.accept_code and not self.accept_code(code)):
            return
        end_ns = monotonic_ns() if self.record_time else 0
        stack = getattr(self.local, "stack", None)
        if stack:
            event_id = stack.pop()
            if event_id:
                event = self.events[event_id - 1]
                if event[0] == id(code):
                    event[4] = end_ns
                    return event_id if not unused else None
                else:
                    self.failed = 1

    def current(self):
        stack = getattr(self.local, "stack", None)
        return stack[-1] if stack else 0

    def stats(self):
        return self.suppressed, self.failed

    def __iter__(self):
        return iter(self.events)


def arguments(frame):
    """Only formal parameters. Never return the frame itself."""
    code = frame.f_code
    count = code.co_argcount + code.co_kwonlyargcount
    count += bool(code.co_flags & 4) + bool(code.co_flags & 8)
    local = frame.f_locals
    for name in code.co_varnames[:count]:
        if name in local:
            yield name, local[name]


class Plugin:
    """Optional extension. Return JSON primitives only. Hooks run in the application."""

    def recording(self, recorder):
        return nullcontext()

    def describe(self, value):
        return None

    def on_call(self, frame, event):
        pass

    def on_return(self, result, event):
        pass


class EventRecorder:
    """Auto-select marked functions or capture all Python calls if none are marked."""

    def __init__(
        self,
        matcher=None,
        *,
        flow=False,
        duration=None,
        native=True,
        metadata=False,
        plugins=(),
        targets=None,
        full=False,
        **kwargs,
    ):
        kwargs.setdefault("fmt", "json")
        if sum((full, matcher is not None, targets is not None)) > 1:
            raise ValueError("choose one of full, matcher or targets")
        self.matcher = matcher
        self.max_hits = kwargs.get("max_hits", 0)
        self.max_user_code_stack_length = kwargs.get("max_user_code_stack_length", -1)
        if (
            self.max_hits < 0
            or self.max_user_code_stack_length < -1
            or self.max_user_code_stack_length == 0
        ):
            raise ValueError("invalid event limit or depth")
        kwargs.setdefault("filter", "auto" if native else "python")
        stack_matcher = (
            matcher if full or matcher is not None else UserCodeMatcher(TOOL_DIR)
        )
        self.stacks = Recorder(stack_matcher, full=full, **kwargs)
        self.events = []
        self.calls_seen = self.suppressed = 0
        self._monitoring = self._tool_id = None
        self._callbacks = {}
        self._stack_recorder_started = False
        plugins = tuple(plugins)
        # An empty Python context retains its original duration-only default.
        self.duration = (
            not (flow or metadata or plugins) if duration is None else duration
        )
        self.flow = flow
        self.features = [
            feature
            for feature, enabled in (
                ("flow", flow),
                ("duration", self.duration),
                ("metadata", metadata),
            )
            if enabled
        ]
        self.features.extend(
            plugin.feature for plugin in plugins if getattr(plugin, "feature", None)
        )
        if len(set(self.features)) != len(self.features):
            raise ValueError("duplicate collector")
        if not self.features and not plugins:
            raise ValueError("select at least one collection dimension")
        self._automatic_scope = matcher is None and not full and targets is None
        self.scope = matcher.scope if matcher is not None else "all"
        self._native_requested = native and kwargs.get("filter") != "python"
        self.metadata = metadata
        self.plugins = plugins
        self._needs_frame_data = bool(metadata or self.plugins)
        self._contexts = ExitStack()
        self._extra_fields = {}
        self._functions_by_code_id = {}
        if targets is not None:
            self.scope = "watched"
            for function in targets:
                code, name = _function_info(function)
                self._functions_by_code_id[id(code)] = (code, name)
        self._event_buffer = None
        self._started = self._running = False
        self._pid = os.getpid()
        self.origin_ns = 0
        self.errors = Counter()
        self.backend = "profile"

    def _callback_for(self, method):
        # The interpreter owns registered callbacks. They must not keep a
        # forgotten recording window alive. partial adds no Python frame.
        return partial(method, weakref.proxy(self))

    def __del__(self):
        if getattr(self, "_running", False):
            self.stop()

    def _accept_code(self, code, frame=None):
        with _registry_lock:
            return self._register_code(code, frame)

    def _register_code(self, code, frame=None):
        code_id = id(code)
        if code_id in self._functions_by_code_id:
            return True
        if self.scope == "watched" or self.stacks.is_internal(code.co_filename):
            return False
        if self.matcher is not None and not self.matcher.match(code):
            return False
        # Native callback misses arrive directly from the monitored frame.
        if frame is None:
            frame = sys._getframe(1)
            while frame is not None and frame.f_code is not code:
                frame = frame.f_back
        module = frame.f_globals.get("__name__", "") if frame is not None else ""
        name = getattr(code, "co_qualname", None) or _legacy_qualname(frame)
        self._functions_by_code_id[code_id] = (code, function_label(module, name))
        return True

    def _mark_function(self, code, name):
        # The CLI starts before the script defines its decorated functions.
        # Discard provisional all-call rows, open frames and limits together.
        if self.scope != "watched":
            if self._monitoring is not None:
                self._monitoring.set_events(self._tool_id, 0)
            self.scope = "watched"
            self._functions_by_code_id.clear()
            self._extra_fields.clear()
            self.errors.clear()
            self._install_callbacks()
        self._functions_by_code_id[id(code)] = (code, name)
        if self._monitoring is not None:
            self._monitoring.set_local_events(self._tool_id, code, self._event_mask)

    def _on_unwind(self, code, offset, exc):
        with _registry_lock:
            if not self._running or (
                self.scope == "watched" and id(code) not in self._functions_by_code_id
            ):
                return
            if self._needs_frame_data:
                self._end_with_frame(sys._getframe(1), None, exception=exc)
            else:
                self._event_buffer.end(code)

    def _on_throw(self, code, offset, exc):
        with _registry_lock:
            if not self._running or (
                self.scope == "watched" and id(code) not in self._functions_by_code_id
            ):
                return
            if self._needs_frame_data:
                self._begin_with_frame(sys._getframe(1))
            else:
                self._event_buffer.begin(code)

    def _profile_event(self, frame, event, arg):
        if event not in ("call", "return"):
            return
        with _registry_lock:
            if not self._running:
                return
            if self._needs_frame_data:
                if event == "call":
                    self._record_inputs(frame)
                else:
                    self._record_result(frame, arg, None)
            elif self._register_code(frame.f_code, frame):
                if event == "call":
                    self._event_buffer.begin(frame.f_code)
                else:
                    self._event_buffer.end(frame.f_code)

    def _install_callbacks(self):
        monitoring = self._monitoring
        local = self.scope == "watched"
        buffer_type = (
            EventBuffer
            if monitoring and self._native_requested and EventBuffer
            else _PythonEventBuffer
        )
        accept_code = (
            self._callback_for(EventRecorder._accept_code)
            if monitoring and not local and not self._needs_frame_data
            else None
        )
        self._event_buffer = buffer_type(
            self.max_hits, self.max_user_code_stack_length, self.duration, accept_code
        )
        if self.duration:
            self.origin_ns = self._event_buffer.origin()
        if not monitoring:
            return
        self.backend = ("local_" if local else "global_") + (
            "c" if buffer_type is EventBuffer else "python"
        )
        monitoring_events = monitoring.events
        self._event_mask = (
            monitoring_events.PY_START
            | monitoring_events.PY_RESUME
            | monitoring_events.PY_RETURN
            | monitoring_events.PY_YIELD
        )
        on_enter = (
            self._callback_for(EventRecorder._on_begin)
            if self._needs_frame_data
            else self._event_buffer.begin
        )
        on_exit = (
            self._callback_for(EventRecorder._on_end)
            if self._needs_frame_data
            else self._event_buffer.end
        )
        self._callbacks = {
            monitoring_events.PY_START: on_enter,
            monitoring_events.PY_RESUME: on_enter,
            monitoring_events.PY_RETURN: on_exit,
            monitoring_events.PY_YIELD: on_exit,
            monitoring_events.PY_UNWIND: self._callback_for(EventRecorder._on_unwind),
            monitoring_events.PY_THROW: self._callback_for(EventRecorder._on_throw),
        }
        for event, callback in self._callbacks.items():
            monitoring.register_callback(self._tool_id, event, callback)
        if not self._stack_recorder_started:
            self._start_stack_recorder()
        monitoring.set_events(
            self._tool_id,
            monitoring_events.PY_UNWIND
            | monitoring_events.PY_THROW
            | (0 if local else self._event_mask),
        )

    def _start_stack_recorder(self):
        # The native stack table is process-global. A nested window or a
        # runtime without a spare monitoring slot uses the Python recorder.
        stacks = self.stacks
        monitoring = self._monitoring
        if stacks.filter_name == "auto":
            from .cli import Options, _choose_filter

            stacks.filter_name = _choose_filter(Options())
        if not monitoring or not any(monitoring.get_tool(i) is None for i in (3, 4)):
            stacks.filter_name = "python"
        stacks.start(full_filter=_outside_event_recorder)
        self._stack_recorder_started = True

    def start(self):
        if self._started:
            raise RuntimeError("create a fresh EventRecorder per recording")
        self._started = True
        try:
            for plugin in self.plugins:
                self._contexts.enter_context(plugin.recording(self))
            monitoring = monitoring_api()
            if monitoring:
                try:
                    self._tool_id = claim_tool_id(monitoring)
                except RuntimeError:
                    monitoring = None
            self._monitoring = monitoring
            with _registry_lock:
                if self._automatic_scope:
                    _active_recorders.add(self)
                    for code_ref, name in list(_marked_functions.values()):
                        code = code_ref()
                        if code is not None:
                            self._functions_by_code_id[id(code)] = (code, name)
                    if self._functions_by_code_id:
                        self.scope = "watched"
                self._running = True
                self._install_callbacks()
                if monitoring and self.scope == "watched":
                    for code, _ in self._functions_by_code_id.values():
                        monitoring.set_local_events(
                            self._tool_id, code, self._event_mask
                        )
                elif not monitoring:
                    self.stacks.filter_name = "python"
                    self.stacks.start(
                        profile_listener=self._callback_for(
                            EventRecorder._profile_event
                        )
                    )
                    self._stack_recorder_started = True
        except BaseException:
            self._close(decode=False)
            raise

    def _close(self, *, decode):
        try:
            with _registry_lock:
                self._running = False
                monitoring = self._monitoring
                try:
                    if monitoring:
                        monitoring.set_events(self._tool_id, 0)
                        if self.scope == "watched":
                            for code, _ in self._functions_by_code_id.values():
                                monitoring.set_local_events(self._tool_id, code, 0)
                        for event in self._callbacks:
                            monitoring.register_callback(self._tool_id, event, None)
                finally:
                    try:
                        if self._stack_recorder_started:
                            self._stack_recorder_started = False
                            self.stacks.stop()
                    finally:
                        if monitoring:
                            monitoring.free_tool_id(self._tool_id)
                            self._monitoring = None
                        self._callbacks.clear()
                        _active_recorders.discard(self)
            if decode:
                self._decode_events()
        finally:
            self._event_buffer = None
            self._functions_by_code_id.clear()
            self._extra_fields.clear()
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
        """Bound traversal and avoid stringifying application values."""
        for plugin in self.plugins:
            info = self._invoke(plugin, "describe", value)
            if info is not None:
                return info
        kind = type(value)
        description = {"type": kind.__name__}
        if kind in (list, tuple, dict, str, bytes):
            description["length"] = len(value)
        if depth < 2 and kind in (tuple, list, dict):
            items = value.values() if kind is dict else value
            description["items"] = [
                self.describe(item, depth + 1) for item in islice(items, 8)
            ]
        return description

    def _inputs(self, frame):
        return {name: self.describe(value) for name, value in arguments(frame)}

    def _on_begin(self, code, offset):
        self._begin_with_frame(sys._getframe(1))

    def _on_end(self, code, offset, result):
        self._end_with_frame(sys._getframe(1), result)

    def _begin_with_frame(self, frame):
        with _registry_lock:
            if self._running:
                self._record_inputs(frame)

    def _record_inputs(self, frame):
        code = frame.f_code
        if not self._register_code(code, frame):
            return
        self._event_buffer.begin(code)
        event_id = self._event_buffer.current()
        if not event_id:
            return
        event = self._extra_fields[event_id] = {}
        try:
            for plugin in self.plugins:
                self._invoke(plugin, "on_call", frame, event)
            if self.metadata:
                event["inputs"] = self._inputs(frame)
                if frame.f_back is not None:
                    event["caller_line"] = frame.f_back.f_lineno
                asyncio_module = sys.modules.get("asyncio")
                if asyncio_module is not None and hasattr(
                    asyncio_module, "current_task"
                ):
                    try:
                        task = asyncio_module.current_task()
                    except RuntimeError:
                        task = None
                    if task is not None:
                        event["task_id"] = id(task)
        except Exception as exc:  # noqa: BLE001 - metadata must not affect execution
            self.errors[type(exc).__name__] += 1

    def _end_with_frame(self, frame, result, exception=None):
        with _registry_lock:
            if self._running:
                self._record_result(frame, result, exception)

    def _record_result(self, frame, result, exception):
        code = frame.f_code
        if id(code) not in self._functions_by_code_id:
            return
        event_id = self._event_buffer.end(code)
        if not event_id:
            return
        event = self._extra_fields.get(event_id)
        if event is None:
            return
        try:
            if exception is not None:
                if self.metadata:
                    event["exception_type"] = type(exception).__name__
                return
            if self.metadata:
                event["output"] = self.describe(result)
            for plugin in self.plugins:
                self._invoke(plugin, "on_return", result, event)
        except Exception as exc:  # noqa: BLE001 - best effort summaries
            self.errors[type(exc).__name__] += 1

    def stop(self):
        if self._running:
            self._close(decode=True)

    def _decode_events(self):
        self.suppressed, failed = self._event_buffer.stats()
        if failed:
            self.errors["buffer"] += 1
        for event_id, (code_id, thread_id, parent_id, start_ns, end_ns) in enumerate(
            self._event_buffer, 1
        ):
            code, name = self._functions_by_code_id[code_id]
            event = {
                "id": event_id,
                "target": name,
                "file": code.co_filename,
                "line": code.co_firstlineno,
                "thread_id": thread_id,
            }
            if self.flow:
                event.update(ordinal=event_id, parent_id=parent_id or None)
            if self.duration:
                event["start_ns"] = start_ns
                if end_ns >= 0:
                    duration_ns = end_ns - start_ns
                    event.update(
                        end_ns=end_ns, duration_ns=duration_ns, self_ns=duration_ns
                    )
                    if parent_id:
                        parent_event = self.events[parent_id - 1]
                        if "self_ns" in parent_event:
                            parent_event["self_ns"] -= duration_ns
            if end_ns < 0:
                event["incomplete"] = True
            if self._needs_frame_data:
                event.update(self._extra_fields.pop(event_id, {}))
            self.events.append(event)
        self.calls_seen = len(self.events) + self.suppressed

    def as_dict(self):
        if self._running:
            raise RuntimeError("stop the recording before reading events")
        summary = {}
        incomplete = 0
        for event in self.events:
            if event.get("incomplete"):
                incomplete += 1
                continue
            entry = summary.setdefault(event["target"], {"calls": 0})
            entry["calls"] += 1
            if self.duration:
                for field in ("duration_ns", "self_ns"):
                    entry[field] = entry.get(field, 0) + event[field]
        data = {
            "format": "callwatch/events-1",
            "stacks": self.stacks.as_dict(),
            "features": list(self.features),
            "backend": self.backend,
            "pid": self._pid,
            "scope": self.scope,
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
        if self.duration:
            data.update(clock="monotonic_ns", origin_ns=self.origin_ns)
        return data

    def finish(self):
        # Use the C JSON encoder per bounded chunk, rather than issuing a
        # write per individual token or allocating another full trace.
        data = self.as_dict()
        if self.stacks.fmt != "json":
            self.stacks.finish()
            fields = ", ".join(self.features)
            print(
                f"callwatch: {len(self.events)} events ({fields}), backend={self.backend}",
                file=self.stacks.stream,
            )
            for event in self.events:
                details = " ".join(
                    f"{name}={value}"
                    for name, value in event.items()
                    if name not in ("id", "target", "file", "line", "thread_id")
                )
                print(
                    f"[{event['id']}] {event['target']} {details}",
                    file=self.stacks.stream,
                )
            return
        events = data.pop("events")
        encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
        self.stacks.stream.write(encode(data)[:-1] + ',"events":[')
        for offset in range(0, len(events), 1024):
            if offset:
                self.stacks.stream.write(",")
            self.stacks.stream.write(encode(events[offset : offset + 1024])[1:-1])
        self.stacks.stream.write("]}\n")
        self.stacks.stream.flush()
