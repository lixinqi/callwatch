"""One event buffer for automatic, directory and marked function monitoring."""

from __future__ import annotations

import json
import os
import sys
import threading
import weakref
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
from itertools import islice
from time import monotonic_ns

from .matcher import UserCodeMatcher
from .recorder import Recorder, _legacy_qualname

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

    def __init__(self, limit, depth, timed, selector=None):
        self.selector = selector
        self.limit, self.depth, self.timed = limit, depth, timed
        self.rows = []
        self.local = threading.local()
        self.suppressed = self.failed = 0
        self.lock = threading.Lock()

    def begin(self, code, *unused):
        if self.selector and not self.selector(code):
            return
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
        if self.selector and not self.selector(code):
            return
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

    def current(self):
        stack = getattr(self.local, "stack", None)
        return stack[-1] if stack else 0

    def stats(self):
        return self.suppressed, self.failed

    def __iter__(self):
        return iter(self.rows)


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

    def recording(self, timeline):
        return nullcontext()

    def describe(self, value):
        return None

    def on_call(self, frame, event):
        pass

    def on_return(self, result, event):
        pass


def optional_plugins(pytorch, operators):
    """Load only the requested PyTorch adapters."""
    if pytorch:
        from .pytorch import TorchPlugin

        yield TorchPlugin()
    if operators:
        from .operators.torch_backend import OperatorPlugin

        yield OperatorPlugin()


class WatchedTimeline(Recorder):
    """Auto-select marked functions or capture all Python calls if none are marked."""

    def __init__(
        self,
        matcher=None,
        *,
        sequence=False,
        watched=None,
        pytorch=False,
        operators=False,
        native=True,
        metadata=False,
        plugins=(),
        full=False,
        **kwargs,
    ):
        kwargs.setdefault("fmt", "json")
        # Keep the legacy filter, depth and unique-stack budget independent
        # of transient spans and of the dynamically registered watch set.
        options = dict(kwargs)
        options.setdefault("filter", "auto" if native else "python")
        kwargs.setdefault("max_user_code_stack_length", -1)
        super().__init__(matcher, full=full, **kwargs)
        if full and matcher is not None:
            raise ValueError("choose at most one explicit scope")
        if matcher is None and not full:
            stack_matcher = UserCodeMatcher(self._tool_dir)
        else:
            stack_matcher = matcher
        self.stacks = Recorder(stack_matcher, full=full, **options)
        self._stacks_started = False
        plugins = [*plugins, *optional_plugins(pytorch, operators)]
        # An empty Python context retains its original duration-only default.
        self.watched = (
            not (sequence or metadata or plugins) if watched is None else watched
        )
        self.sequence = sequence
        self.features = [
            key
            for key, enabled in (
                ("sequence", sequence),
                ("watched", self.watched),
                ("metadata", metadata),
            )
            if enabled
        ]
        self.features.extend(p.feature for p in plugins if getattr(p, "feature", None))
        if len(set(self.features)) != len(self.features):
            raise ValueError("duplicate collector")
        if not self.features and not plugins:
            raise ValueError("select at least one collection dimension")
        self._auto = matcher is None and not full
        self.scope = matcher.scope if matcher is not None else "all"
        self._native_requested = native and kwargs.get("filter") != "python"
        self.metadata = metadata
        self.plugins = tuple(plugins)
        self._rich = bool(metadata or self.plugins)
        self._contexts = ExitStack()
        self._local = threading.local()
        self._describing = threading.local()
        self._extras = {}
        self._codes = {}
        self._buffer = None
        self._started = self._running = False
        self._pid = os.getpid()
        self.origin_ns = 0
        self.errors = Counter()
        self.backend = "profile"

    @property
    def events(self):
        return self.hits

    def _accept(self, code, frame=None):
        key = id(code)
        if key in self._codes:
            return True
        if self.scope == "watched" or self._is_internal(code.co_filename):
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
        self._codes[key] = (code, f"{module}:{name}")
        return True

    def _select(self, code, name):
        # The CLI starts before the script defines its decorated functions.
        # Discard provisional all-call rows, open frames and limits together.
        if self.scope != "watched":
            if self._mon is not None:
                self._mon.set_events(self._tool_id, 0)
            self.scope = "watched"
            self._end_worker_scope()
            self._codes.clear()
            self._extras.clear()
            self.errors.clear()
            self._install()
        self._codes[id(code)] = (code, name)
        if self._mon is not None:
            self._mon.set_local_events(self._tool_id, code, self._mask)

    def _exception(self, code, offset, exc):
        if self.scope != "watched" or id(code) in self._codes:
            if self._rich:
                self._rich_end(sys._getframe(1), None)
            else:
                self._buffer.end(code)

    def _throw(self, code, offset, exc):
        if self.scope != "watched" or id(code) in self._codes:
            if self._rich:
                self._rich_begin(sys._getframe(1))
            else:
                self._buffer.begin(code)

    def _hook(self, frame, event, arg):
        # Compatibility adapter for Python without an available monitoring slot.
        if not self._running:
            if threading.get_ident() != self._owner:
                sys.setprofile(self._prev_thread_profile)
                self._end_worker_scope()
            return
        # A single profile hook fans out to the original stack recorder and
        # the event buffer. Do not install two competing profile callbacks.
        if event == "call":
            self.stacks._hook(frame, event, arg)
        if event in ("call", "return"):
            if self._rich:
                if event == "call":
                    self._rich_begin(frame)
                else:
                    self._rich_end(frame, arg)
            elif self._accept(frame.f_code, frame):
                if event == "call":
                    self._buffer.begin(frame.f_code)
                else:
                    self._buffer.end(frame.f_code)
        prev = (
            self._prev_profile
            if threading.get_ident() == self._owner
            else self._prev_thread_profile
        )
        if prev is not None:
            try:
                prev(frame, event, arg)
            except Exception:  # noqa: BLE001 - isolate previous observer
                self.errors["previous_profile"] += 1

    def _install(self):
        mon = self._mon
        local = self.scope == "watched"
        cls = Buffer if mon and self._native_requested and Buffer else _PythonBuffer
        selector = self._accept if mon and not local and not self._rich else None
        self._buffer = cls(
            self.max_hits, self.max_user_code_stack_length, self.watched, selector
        )
        if self.watched:
            self.origin_ns = self._buffer.origin()
        if not mon:
            return
        self.backend = ("local_" if local else "global_") + (
            "c" if cls is Buffer else "python"
        )
        ev = mon.events
        self._mask = ev.PY_START | ev.PY_RESUME | ev.PY_RETURN | ev.PY_YIELD
        begin = self._on_begin if self._rich else self._buffer.begin
        end = self._on_end if self._rich else self._buffer.end
        self._callbacks = {
            ev.PY_START: begin,
            ev.PY_RESUME: begin,
            ev.PY_RETURN: end,
            ev.PY_YIELD: end,
            ev.PY_UNWIND: self._exception,
            ev.PY_THROW: self._throw,
        }
        for event, cb in self._callbacks.items():
            mon.register_callback(self._tool_id, event, cb)
        if not self._stacks_started:
            self._start_stacks()
        mon.set_events(
            self._tool_id, ev.PY_UNWIND | ev.PY_THROW | (0 if local else self._mask)
        )

    def _start_stacks(self):
        # The native stack table is process-global. A nested window or a
        # runtime without a spare monitoring slot uses the Python recorder.
        stacks = self.stacks
        mon = self._mon
        if stacks.filter_name == "auto":
            from .cli import Options, _choose_filter

            stacks.filter_name = _choose_filter(Options())
        if (
            not mon
            or not stacks._native_use_monitoring()
            or not any(mon.get_tool(i) is None for i in (3, 4))
        ):
            stacks.filter_name = "python"
        stacks.start()
        self._stacks_started = True

    def start(self):
        if self._started:
            raise RuntimeError("create a fresh WatchedTimeline per recording")
        self._started = True
        self._owner = threading.get_ident()
        try:
            for plugin in self.plugins:
                self._contexts.enter_context(plugin.recording(self))
            mon = getattr(sys, "monitoring", None)
            if mon:
                try:
                    self._tool_id = self._claim_tool_id(mon)
                except RuntimeError:
                    mon = None
            self._mon = mon
            with _registry_lock:
                if self._auto:
                    _recordings.add(self)
                    for ref, name in list(_selected.values()):
                        code = ref()
                        if code is not None:
                            self._codes[id(code)] = (code, name)
                    if self._codes:
                        self.scope = "watched"
                self._running = True
                self._install()
                if mon and self.scope == "watched":
                    for code, _ in self._codes.values():
                        mon.set_local_events(self._tool_id, code, self._mask)
                elif not mon:
                    self.stacks.filter_name = "python"
                    self._start_python_filter()
        except BaseException:
            self._detach()
            raise

    def _detach(self):
        self._running = False
        mon = self._mon
        try:
            if mon:
                mon.set_events(self._tool_id, 0)
                if self.scope == "watched":
                    for code, _ in self._codes.values():
                        mon.set_local_events(self._tool_id, code, 0)
                for event in getattr(self, "_callbacks", {}):
                    mon.register_callback(self._tool_id, event, None)
            elif getattr(self, "_callback", None) is not None:
                self._stop_python_filter()
                self.stacks._finalize_python_hits()
        finally:
            if self._stacks_started:
                self._stacks_started = False
                self.stacks.stop()
            if mon:
                mon.free_tool_id(self._tool_id)
                self._mon = None
                self._callbacks = {}
            with _registry_lock:
                _recordings.discard(self)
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
        return {name: self.describe(value) for name, value in arguments(frame)}

    def _end_worker_scope(self):
        context = getattr(self._local, "worker_scope", None)
        if context is not None:
            self._local.worker_scope = None
            context.close()

    def _on_begin(self, code, offset):
        self._rich_begin(sys._getframe(1))

    def _on_end(self, code, offset, result):
        self._rich_end(sys._getframe(1), result)

    def _rich_begin(self, frame):
        code = frame.f_code
        if not self._accept(code, frame):
            return
        self._buffer.begin(code)
        index = self._buffer.current()
        if not index:
            return
        row = self._extras[index] = {}
        local = self._local
        try:
            self._describing.active = True
            if (
                self.plugins
                and threading.get_ident() != self._owner
                and not getattr(local, "worker_scope", None)
            ):
                local.worker_scope = ExitStack()
                for plugin in self.plugins:
                    if hasattr(plugin, "worker_scope"):
                        local.worker_scope.enter_context(plugin.worker_scope(self))
            for plugin in self.plugins:
                self._invoke(plugin, "on_call", frame, row)
            if self.metadata:
                row["inputs"] = self._inputs(frame)
                if frame.f_back is not None:
                    row["caller_line"] = frame.f_back.f_lineno
                aio = sys.modules.get("asyncio")
                if aio is not None and hasattr(aio, "current_task"):
                    try:
                        task = aio.current_task()
                    except RuntimeError:
                        task = None
                    if task is not None:
                        row["task_id"] = id(task)
        except Exception as exc:  # noqa: BLE001 - metadata must not affect execution
            self.errors[type(exc).__name__] += 1
        finally:
            self._describing.active = False

    def _rich_end(self, frame, result):
        code = frame.f_code
        if id(code) not in self._codes:
            return
        index = self._buffer.current()
        self._buffer.end(code)
        if not index:
            return
        row = self._extras.get(index)
        if row is None:
            return
        try:
            self._describing.active = True
            if self.metadata:
                row["output"] = self.describe(result)
            for plugin in self.plugins:
                self._invoke(plugin, "on_return", result, row)
        except Exception as exc:  # noqa: BLE001 - best effort summaries
            self.errors[type(exc).__name__] += 1
        finally:
            self._describing.active = False
            if self.plugins and not self._buffer.current():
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
        if self._running and not getattr(self._describing, "active", False):
            return self._extras.get(self._buffer.current())
        return None

    def stop(self):
        if not self._running:
            return
        # Exclude stack-hook teardown (notably threading.setprofile) from
        # application events before removing the original stack probe.
        if self._mon:
            self._mon.set_events(self._tool_id, 0)
            if self.scope == "watched":
                for code, _ in self._codes.values():
                    self._mon.set_local_events(self._tool_id, code, 0)
        # Stop the stack probe before any event processing. As in
        # Recorder.stop, dispatch directly to the installed backend.
        try:
            if self._stacks_started:
                self._stacks_started = False
                if self.stacks.filter_name == "python":
                    self.stacks._stop_python_filter()
                else:
                    self.stacks._stop_native()
        finally:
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
                "thread_id": tid,
            }
            if self.sequence:
                row.update(ordinal=index, parent_id=parent or None)
            if self.watched:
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
            if self._rich:
                row.update(self._extras.pop(index, {}))
            self.hits.append(row)
        self.calls_seen = len(self.hits) + self.suppressed
        self._buffer = None
        self._codes.clear()

    def as_dict(self):
        if self._running:
            raise RuntimeError("stop the recording before reading events")
        summary = {}
        incomplete = 0
        for row in self.events:
            if row.get("incomplete") or (self.watched and "end_ns" not in row):
                incomplete += 1
                continue
            entry = summary.setdefault(row["target"], {"calls": 0})
            entry["calls"] += 1
            if self.watched:
                for field in ("duration_ns", "self_ns"):
                    entry[field] = entry.get(field, 0) + row[field]
        data = {
            "format": (
                "callwatch/timeline-1"
                if self.watched
                else "callwatch/sequence-1"
                if self.sequence
                else "callwatch/events-1"
            ),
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
        if self.watched:
            data.update(clock="monotonic_ns", origin_ns=self.origin_ns)
        return data

    def finish(self):
        # Use the C JSON encoder per bounded chunk, rather than issuing a
        # write per individual token or allocating another full trace.
        data = self.as_dict()
        if self.fmt != "json":
            self.stacks.finish()
            data.pop("stacks")
        events = data.pop("events")
        encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
        self.stream.write(encode(data)[:-1] + ',"events":[')
        for start in range(0, len(events), 1024):
            if start:
                self.stream.write(",")
            self.stream.write(encode(events[start : start + 1024])[1:-1])
        self.stream.write("]}\n")
        self.stream.flush()
