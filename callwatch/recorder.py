"""Profile based call-stack recorder.

``sys.setprofile`` fires a ``call`` event for every Python function call.  When
the called code object is under an allowed directory (or every call is being
recorded), the current frame chain is captured before the call body starts
running.
"""

from __future__ import annotations

import json
import linecache
import os
import sys
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

_BOOTSTRAP_PREFIXES = (
    "<frozen importlib",
    "<frozen runpy",
    "<frozen zipimport",
)
_BOOTSTRAP_SUFFIXES = (
    os.sep + "runpy.py",
    os.sep + "importlib" + os.sep + "_bootstrap.py",
    os.sep + "importlib" + os.sep + "_bootstrap_external.py",
)

#: Longest source snippet kept per frame when ``--source`` is used.
_SOURCE_LIMIT = 200

#: Standard library root, used to shorten ``threading.py`` style frames.
_STDLIB_DIR = os.path.dirname(os.path.abspath(os.__file__))


@dataclass
class Frame:
    """One frame of a captured stack, outermost first."""

    file: str
    path: str
    line: int
    function: str
    qualname: str
    module: str
    source: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "file": self.file,
            "path": self.path,
            "line": self.line,
            "function": self.function,
            "qualname": self.qualname,
            "module": self.module,
            "source": self.source,
        }


@dataclass
class Hit:
    """One distinct stack that reached a watched function."""

    index: int
    target: str
    frames: List[Frame]
    count: int = 1
    key: int = 0
    io: Optional[Dict[str, Any]] = None
    io_ref: Optional[int] = None

    def as_dict(self) -> Dict[str, Any]:
        data = {
            "index": self.index,
            "target": self.target,
            "count": self.count,
            "frames": [frame.as_dict() for frame in self.frames],
        }
        if self.io is not None:
            data["io"] = self.io
        elif self.io_ref is not None:
            data["io_ref"] = self.io_ref
        return data

    def format_io(self) -> str:
        if self.io_ref is not None:
            return f"io_ref: #{self.io_ref}"
        return "io: " + json.dumps(self.io, ensure_ascii=False)

    def signature(self):
        return tuple((frame.path, frame.line, frame.function) for frame in self.frames)


def _legacy_qualname(frame):
    """Best-effort method identity on Python 3.9/3.10 without co_qualname."""
    code = frame.f_code
    if code.co_argcount and code.co_varnames[0] in ("self", "cls"):
        obj = frame.f_locals.get(code.co_varnames[0])
        cls = obj if isinstance(obj, type) else type(obj)
        for base in cls.__mro__:
            method = vars(base).get(code.co_name)
            if isinstance(method, classmethod):
                method = method.__func__
            if isinstance(method, type(_legacy_qualname)) and method.__code__ is code:
                return method.__qualname__
    return code.co_name


TOOL_DIR = os.path.dirname(os.path.abspath(__file__))


def monitoring_api():
    if not os.environ.get("CALLWATCH_PROFILE"):
        return getattr(sys, "monitoring", None)


def claim_tool_id(monitoring):
    for tool_id in (3, 4):
        try:
            monitoring.use_tool_id(tool_id, "callwatch")
        except ValueError:
            continue
        return tool_id
    raise RuntimeError("sys.monitoring tool ids 3 and 4 are both in use")


def function_label(module, qualname):
    return f"{module}:{qualname}" if module else qualname


class Recorder:
    """Install a profile hook and collect stacks that hit the selectors."""

    def __init__(
        self,
        matcher,
        *,
        fmt: str = "text",
        dedupe: bool = True,
        source: bool = False,
        io: bool = False,
        max_hits: int = 0,
        max_user_code_stack_length: int = 32,
        keep_bootstrap: bool = False,
        quiet: bool = False,
        cwd: Optional[str] = None,
        stream=None,
        filter: str = "python",
        full: bool = False,
    ) -> None:
        self.matcher = matcher
        self.fmt = fmt
        self.dedupe = dedupe
        self.source = source
        self.max_hits = max_hits
        self.max_user_code_stack_length = max_user_code_stack_length
        self.keep_bootstrap = keep_bootstrap
        self.quiet = quiet
        self.filter_name = filter
        self.full = full
        self._native = None
        self._monitoring = None
        self._tool_id = None
        self.cwd = cwd or os.getcwd()
        self.stream = stream if stream is not None else sys.stdout

        self.hits: List[Hit] = []
        self.calls_seen = 0
        self.total_hits = 0
        self.suppressed = 0
        self.limit_reached = False

        self._key_counts: Dict[Tuple[Tuple[int, int], ...], int] = {}
        self._path_cache: Dict[str, Tuple[str, str]] = {}
        self._label_cache: Dict[str, Tuple[str, str]] = {}
        self._frame_cache: Dict[Tuple[str, int, str, str], Frame] = {}
        self._internal_cache: Dict[str, bool] = {}
        self._lock = threading.RLock()
        self._io = None
        if io:
            from ._io import FunctionIO

            self._io = FunctionIO(self._lock)
        self._prev_profile = None
        self._prev_thread_profile = None
        self._disabled = False
        self.stdout_broken = False
        self._tool_dir = TOOL_DIR
        self._callback = None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self.filter_name != "python":
            self._start_native()
            return
        self._start_python_filter()

    def stop(self) -> None:
        if self.filter_name != "python":
            self._stop_native()
        else:
            self._stop_python_filter()
        if self._io is not None:
            self._io.link_hits(self.hits)

    # -- python filter -----------------------------------------------------

    def _start_python_filter(self) -> None:
        get_profile = getattr(threading, "getprofile", None)
        self._prev_thread_profile = get_profile() if get_profile is not None else None
        # Install the thread hook first so this very call is not recorded.
        self._callback = self._hook
        threading.setprofile(self._callback)
        self._prev_profile = sys.getprofile()
        sys.setprofile(self._callback)

    def _stop_python_filter(self) -> None:
        if sys.getprofile() is self._callback:
            sys.setprofile(self._prev_profile)
        threading.setprofile(self._prev_thread_profile)
        self._callback = None
        if self._io is not None:
            self._io.close()
        if self.dedupe:
            for hit in self.hits:
                hit.count = self._key_counts.get(hit.key, hit.count)

    # -- native filters ----------------------------------------------------

    def _start_native(self) -> None:
        from . import _callwatch as native

        self._native = native
        should_record = None if self.full else self._should_record
        monitoring = monitoring_api()
        profile_io = ()
        if monitoring is None and self._io is not None:
            profile_io = (self._io.pending, self._io.profile_return)
        native.start(
            self._on_new_stack,
            self.dedupe,
            self.max_hits,
            should_record,
            0 if self.max_user_code_stack_length == -1 else self.max_user_code_stack_length,
            *profile_io,
        )

        if monitoring:
            tool_id = claim_tool_id(monitoring)
            self._monitoring = monitoring
            self._tool_id = tool_id
            native.seed("c_native" if self.filter_name == "c_native" else "c_portable")
            events = monitoring.events
            if self.filter_name == "c_native":
                probe, resume_probe = native.probe_fast, native.probe_fast_resume
            else:
                probe, resume_probe = native.probe_portable, native.probe_portable_resume
            mask = events.PY_START
            monitoring.register_callback(tool_id, events.PY_START, probe)
            if hasattr(events, "PY_RESUME"):
                monitoring.register_callback(tool_id, events.PY_RESUME, resume_probe)
                mask |= events.PY_RESUME
            if self._io is not None:
                mask |= self._io.install(monitoring, tool_id)
            monitoring.set_events(tool_id, mask)
            return

        # Python < 3.12: PyEval_SetProfile, plus a Python shim that installs the
        # native hook on threads created later.
        native.seed("c_portable")
        native.install_current_thread()
        threading.setprofile(self._install_native_thread)

    def _install_native_thread(self, frame, event, arg):
        if self._native is not None:
            self._native.install_current_thread()
        return None

    def _stop_native(self) -> None:
        if self._monitoring is not None:
            monitoring = self._monitoring
            tool_id = self._tool_id
            monitoring.set_events(tool_id, 0)
            for event_name in ("PY_START", "PY_RESUME"):
                event = getattr(monitoring.events, event_name, 0)
                if event:
                    monitoring.register_callback(tool_id, event, None)
            if self._io is not None:
                self._io.close()
            monitoring.free_tool_id(tool_id)
            self._monitoring = None
            self._tool_id = None
        else:
            if self._native is not None:
                self._native.uninstall_current_thread()
            threading.setprofile(None)
            if self._io is not None:
                self._io.close()

        native = self._native
        self._native = None
        if native is None:
            return
        calls, hits, unique, suppressed, counts = native.stop()
        self.total_hits = hits
        self.suppressed = suppressed
        self.limit_reached = bool(suppressed)
        self.calls_seen = calls
        if self.dedupe:
            for hit in self.hits:
                hit.count = counts.get(hit.key, hit.count)
            self._merge_native_hits()

    def _merge_native_hits(self) -> None:
        merged = []
        by_signature = {}
        for hit in self.hits:
            signature = hit.signature()
            known = by_signature.get(signature)
            if known is not None:
                known.count += hit.count
                continue
            hit.index = len(merged) + 1
            merged.append(hit)
            by_signature[signature] = hit
        self.hits = merged

    def _on_new_stack(self, frame, key: int, raw=None) -> None:
        """Common callback: turn a newly seen stack into a Hit.

        The C filters pass ``(frame, key)``; the Python filter passes the raw
        frames it already captured as well.  Only the first occurrence of a key
        reaches this method (unless --no-dedupe is used).
        """
        if raw is None:
            raw = self._capture_raw(frame)
        if not raw:
            return
        frames = [self._describe(item) for item in raw]
        target = frames[-1]
        label = function_label(target.module, target.qualname)
        with self._lock:
            hit = Hit(
                index=len(self.hits) + 1,
                target=label,
                frames=frames,
                key=key,
            )
            self.hits.append(hit)
            if self._io is not None:
                if raw[-1] is frame and frame.f_code.co_flags & 0x01:  # CO_OPTIMIZED
                    self._io.begin(frame, hit)
            elif self.filter_name == "python":
                self._emit(hit)

    # -- profile hook ------------------------------------------------------

    def _hook(self, frame, event, arg):
        if self._callback is None:
            # A worker created during the window may still have this hook.
            sys.setprofile(self._prev_thread_profile)
            return
        if event == "call" and not self._disabled:
            self.calls_seen += 1
            try:
                self._maybe_record(frame)
            except BrokenPipeError:
                # ``| head`` closed the pipe; stop tracing but leave the exit
                # status to the CLI, which redirects stdout to /dev/null.
                self.stdout_broken = True
                self._disabled = True
            except Exception as exc:  # never break the watched program
                self._disabled = True
                sys.stderr.write(
                    "callwatch: internal error, tracing disabled: %r\n" % (exc,)
                )
        elif event == "return" and self._io is not None and frame in self._io.pending:
            self._io.profile_return(frame, arg)
        previous = self._prev_profile
        if previous is not None and previous is not self._callback:
            try:
                previous(frame, event, arg)
            except Exception:
                pass

    def _should_record(self, code) -> bool:
        return self.matcher.match(code)

    def _maybe_record(self, frame) -> None:
        if not self.full and not self._should_record(frame.f_code):
            return

        raw = self._capture_raw(frame)
        if not raw:
            return

        # Frame code objects are represented by ``id()``; see the note in the
        # original implementation history: hashing a code object is structural
        # and re-hashes the whole module code.  Frames outside the recorded
        # scope contribute a zero slot, like the C filters' zero frame hash.
        if self.full:
            key = tuple((id(item.f_code), item.f_lineno) for item in raw)
        else:
            key = tuple(
                (id(item.f_code), item.f_lineno)
                if self.matcher.match(item.f_code)
                else (0, 0)
                for item in raw
            )

        with self._lock:
            self.total_hits += 1
            if self.dedupe:
                known = self._key_counts.get(key)
                if known is not None:
                    self._key_counts[key] = known + 1
                    return
                self._key_counts[key] = 1
            if self.max_hits and len(self.hits) >= self.max_hits:
                self.limit_reached = True
                self.suppressed += 1
                return
            self._on_new_stack(frame, key, raw)

    # -- stack capture -----------------------------------------------------

    def _capture_raw(self, frame) -> List[object]:
        raw = []
        current = frame
        while current is not None:
            raw.append(current)
            current = current.f_back
        raw.reverse()
        if self.filter_name == "python" and self.max_user_code_stack_length != -1:
            if self.full:
                user_frames = len(raw)
            else:
                user_frames = sum(1 for item in raw if self.matcher.match(item.f_code))
            if user_frames > self.max_user_code_stack_length:
                return []

        kept = []
        for item in raw:
            if self.is_internal(item.f_code.co_filename):
                continue
            kept.append(item)

        return kept

    def is_internal(self, filename: str) -> bool:
        cached = self._internal_cache.get(filename)
        if cached is not None:
            return cached
        if filename.startswith(self._tool_dir + os.sep):
            internal = True
        elif self.keep_bootstrap:
            internal = False
        elif filename.startswith(_BOOTSTRAP_PREFIXES):
            internal = True
        else:
            internal = filename.endswith(_BOOTSTRAP_SUFFIXES)
        self._internal_cache[filename] = internal
        return internal

    def _describe(self, frame) -> Frame:
        code = frame.f_code
        filename = code.co_filename
        module = frame.f_globals.get("__name__") or ""
        line = frame.f_lineno
        qualname = getattr(code, "co_qualname", None) or _legacy_qualname(frame)
        key = (filename, line, module, qualname)
        cached = self._frame_cache.get(key)
        if cached is not None:
            return cached

        path_info = self._path_cache.get(filename)
        if path_info is None:
            path_info = (self._display(filename), self._absolute(filename))
            self._path_cache[filename] = path_info
        label_info = self._label_cache.get(qualname)
        if label_info is None:
            # A method reads better as ``Service.handle``; a plain function keeps
            # its short name even when it is nested in a closure.
            label = qualname if "." in qualname and ".<locals>." not in qualname else code.co_name
            label_info = (label, qualname)
            self._label_cache[qualname] = label_info
        file, path = path_info
        label, qualname = label_info

        source = None
        if self.source:
            text = linecache.getline(filename, line).strip()
            source = text[:_SOURCE_LIMIT] or None
        described = Frame(
            file=file,
            path=path,
            line=line,
            function=label,
            qualname=qualname,
            module=module,
            source=source,
        )
        self._frame_cache[key] = described
        return described

    def _display(self, filename: str) -> str:
        if filename.startswith("<"):
            return filename
        absolute = self._absolute(filename)
        if absolute.startswith(_STDLIB_DIR + os.sep):
            return "<stdlib>/" + os.path.relpath(absolute, _STDLIB_DIR)
        try:
            relative = os.path.relpath(filename, self.cwd)
        except ValueError:
            return filename
        if relative == os.pardir or relative.startswith(os.pardir + os.sep):
            return filename
        return relative

    @staticmethod
    def _absolute(filename: str) -> str:
        if filename.startswith("<"):
            return filename
        return os.path.abspath(filename)

    # -- output ------------------------------------------------------------

    def _emit(self, hit: Hit) -> None:
        if self.fmt == "text":
            print(self._format_text(hit), file=self.stream, flush=True)
        elif self.fmt == "oneline":
            print(self._format_oneline(hit), file=self.stream, flush=True)

    def _format_text(self, hit: Hit) -> str:
        top = hit.frames[-1]
        head = f"[{hit.index}] {hit.target}  ({top.file}:{top.line})"
        lines = [head]
        for frame in hit.frames:
            lines.append(f'  File "{frame.file}", line {frame.line}, in {frame.function}')
            if frame.source:
                lines.append(f"    {frame.source}")
        if hit.io is not None or hit.io_ref is not None:
            lines.append("  " + hit.format_io())
        lines.append("")
        return "\n".join(lines)

    def _format_oneline(self, hit: Hit) -> str:
        chain = " -> ".join(
            f"{frame.file}:{frame.line} {frame.function}" for frame in hit.frames
        )
        if hit.io is not None or hit.io_ref is not None:
            chain += "  " + hit.format_io()
        return f"[{hit.index}] {hit.target}  {chain}"

    # -- reporting ---------------------------------------------------------

    def _render_hits(self) -> None:
        for hit in self.hits:
            self._emit(hit)

    def finish(self) -> None:
        if self.fmt != "json" and (self.filter_name != "python" or self._io is not None):
            self._render_hits()
        if self.fmt == "json":
            json.dump(self.as_dict(), self.stream, indent=2, ensure_ascii=False)
            self.stream.write("\n")
            self.stream.flush()
            return
        if self.quiet:
            return

        if self.limit_reached:
            print(
                "callwatch: stopped after %d stacks, %d suppressed"
                % (self.max_hits, self.suppressed),
                file=sys.stderr,
            )
        if not self.hits:
            print(
                "callwatch: no matching call in %d traced call(s)" % self.calls_seen,
                file=self.stream,
            )
            self.stream.flush()
            return
        print(
            "callwatch: %d unique stack(s), %d hit(s), %d traced call(s)"
            % (len(self.hits), self.total_hits, self.calls_seen),
            file=self.stream,
        )
        for hit in sorted(self.hits, key=lambda item: (-item.count, item.index)):
            print(
                f"  #{hit.index:<3d} {hit.count:>4d}x  {hit.target}",
                file=self.stream,
            )
        self.stream.flush()

    def as_dict(self) -> Dict[str, Any]:
        if self.full:
            scope = "all"
            allowed_dirs: List[str] = []
        else:
            scope = self.matcher.scope
            allowed_dirs = self.matcher.allowed_dirs
        return {
            "format": "callwatch/1",
            "filter": self.filter_name,
            "scope": scope,
            "allowed_dirs": allowed_dirs,
            "stats": {
                "calls": self.calls_seen,
                "hits": self.total_hits,
                "unique": len(self.hits),
                "suppressed": self.suppressed,
            },
            "hits": [hit.as_dict() for hit in self.hits],
        }
