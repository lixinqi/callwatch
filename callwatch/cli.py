"""Command line interface: run a program and report its call stacks."""

from __future__ import annotations

import builtins
import importlib.machinery
import importlib.util
import io
import os
import sys
import traceback
import types
from dataclasses import dataclass, field
from typing import List, Optional

from . import __version__
from .matcher import DirectoryMatcher, UserCodeMatcher
from .recorder import Recorder

USAGE = """\
usage: python -m callwatch [options] SCRIPT [ARG ...]
       python -m callwatch [options] -m MODULE [ARG ...]

Run SCRIPT (or MODULE) and print the call stack every time a watched
function is called.  By default only user code is recorded; --all
records every call.
"""

HELP = USAGE + """
what to record:
      --allowed-dirs DIRS
                       colon-separated absolute directories; only calls to
                       functions defined under them are recorded
      --all            record every call, including the standard library and
                       third-party packages (default: user code only)

optional event fields (added to the original stack report):
      --flow           function call flow: entry order and recorded parent ID
      --duration        start, end, inclusive and self time
      --metadata       argument and result types, caller line and available task ID
  JSON includes the original callwatch/1 report under stacks. Markers only
  narrow the extra events, never the stack report. Unmarked events cover all
  Python calls. Explicit --all or --allowed-dirs overrides automatic selection.

what to show:
  -f, --format FORMAT  text, oneline or json (default with extra fields)
  -o, --output FILE    write callwatch output to FILE (default: stdout)
  -s, --source         print the source line under every frame
      --no-dedupe      print every hit instead of one line per unique stack
      --max-hits N     limit stacks and events independently (0 = unlimited)
      --max-user-code-stack-length N
                       skip stacks with more than N user-code frames
                       (-1 = unlimited; default: 32 for stacks, unlimited for events)
      --keep-bootstrap keep runpy/importlib frames in the stack
      --filter NAME    auto, python, c_portable or c_native (default: auto)

run control:
  -m, --module MODULE  run a library module as __main__ (like python -m)
  -q, --quiet          suppress the banner and the summary
      --strict         exit with status 3 when no call matched
  -h, --help           show this message
  -V, --version        show the version

Examples:
  python -m callwatch demo/app.py
  python -m callwatch --allowed-dirs=/repo/demo /repo/demo/app.py
  python -m callwatch --allowed-dirs=/repo/pkg -m pkg.cli -- --job x
  python -m callwatch --all -f json demo/app.py > stacks.json
"""

_TOOL_DIR = os.path.dirname(os.path.abspath(__file__))


class UsageError(Exception):
    pass


@dataclass
class Options:
    allowed_dirs: List[str] = field(default_factory=list)
    fmt: str = "text"
    explicit_format: bool = False
    output: Optional[str] = None
    source: bool = False
    dedupe: bool = True
    max_hits: int = 0
    max_user_code_stack_length: Optional[int] = None
    keep_bootstrap: bool = False
    quiet: bool = False
    strict: bool = False
    all_functions: bool = False
    filter_name: str = "auto"
    module: Optional[str] = None
    script: Optional[str] = None
    script_args: List[str] = field(default_factory=list)
    show_help: bool = False
    show_version: bool = False
    duration: bool = False
    flow: bool = False
    metadata: bool = False

    @property
    def event_mode(self):
        return self.flow or self.duration or self.metadata


def _value(argv: List[str], index: int, option: str) -> str:
    if index >= len(argv):
        raise UsageError(f"{option} needs a value")
    return argv[index]


def _integer(text: str, option: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise UsageError(f"{option} expects an integer, got {text!r}") from None
    if value < 0:
        raise UsageError(f"{option} expects a non-negative integer")
    return value


def _stack_length(text: str, option: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise UsageError(f"{option} expects an integer, got {text!r}") from None
    if value == 0 or value < -1:
        raise UsageError(f"{option} expects -1 (unlimited) or a positive integer")
    return value


def _directories(text: str, option: str) -> List[str]:
    parts = text.split(":")
    if any(not part for part in parts):
        raise UsageError(f"{option} needs absolute directories separated by ':'")
    return parts


def parse_args(argv: List[str]) -> Options:
    opts = Options()
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            index += 1
            break
        if token == "-" or not token.startswith("-"):
            break
        if token in ("-h", "--help"):
            opts.show_help = True
            return opts
        if token in ("-V", "--version"):
            opts.show_version = True
            return opts
        if token in ("-q", "--quiet"):
            opts.quiet = True
            index += 1
            continue
        if token in ("-s", "--source"):
            opts.source = True
            index += 1
            continue
        if token in ("--flow", "--duration", "--metadata"):
            setattr(opts, token[2:], True)
            index += 1
            continue
        if token == "--no-dedupe":
            opts.dedupe = False
            index += 1
            continue
        if token == "--keep-bootstrap":
            opts.keep_bootstrap = True
            index += 1
            continue
        if token == "--strict":
            opts.strict = True
            index += 1
            continue
        if token == "--all":
            opts.all_functions = True
            index += 1
            continue
        if token == "--filter":
            opts.filter_name = _value(argv, index + 1, token)
            index += 2
            continue
        if token.startswith("--filter="):
            opts.filter_name = token.split("=", 1)[1]
            index += 1
            continue
        if token == "--allowed-dirs":
            value = _value(argv, index + 1, token)
            opts.allowed_dirs.extend(_directories(value, token))
            index += 2
            continue
        if token.startswith("--allowed-dirs="):
            value = token.split("=", 1)[1]
            opts.allowed_dirs.extend(_directories(value, "--allowed-dirs"))
            index += 1
            continue
        if token in ("-f", "--format"):
            opts.explicit_format = True
            opts.fmt = _value(argv, index + 1, token)
            index += 2
            continue
        if token.startswith("--format="):
            opts.explicit_format = True
            opts.fmt = token.split("=", 1)[1]
            index += 1
            continue
        if token in ("-o", "--output"):
            opts.output = _value(argv, index + 1, token)
            index += 2
            continue
        if token.startswith("--output="):
            opts.output = token.split("=", 1)[1]
            index += 1
            continue
        if token == "--max-hits":
            opts.max_hits = _integer(_value(argv, index + 1, token), token)
            index += 2
            continue
        if token.startswith("--max-hits="):
            opts.max_hits = _integer(token.split("=", 1)[1], "--max-hits")
            index += 1
            continue
        if token == "--max-user-code-stack-length":
            opts.max_user_code_stack_length = _stack_length(_value(argv, index + 1, token), token)
            index += 2
            continue
        if token.startswith("--max-user-code-stack-length="):
            opts.max_user_code_stack_length = _stack_length(
                token.split("=", 1)[1], "--max-user-code-stack-length"
            )
            index += 1
            continue
        if token in ("-m", "--module"):
            opts.module = _value(argv, index + 1, token)
            index += 2
            continue
        if token.startswith("--module="):
            opts.module = token.split("=", 1)[1]
            index += 1
            continue
        raise UsageError(f"unknown option {token!r}")

    rest = argv[index:]
    if opts.module is not None:
        opts.script_args = rest
    else:
        if not rest:
            raise UsageError("missing SCRIPT")
        opts.script = rest[0]
        opts.script_args = rest[1:]
    return opts


def _native_capabilities():
    try:
        from . import _callwatch
    except Exception:
        return None
    try:
        return _callwatch.capabilities()
    except Exception:
        return None


def _choose_filter(opts: Options):
    caps = _native_capabilities()
    if opts.filter_name == "auto":
        if caps and caps.get("c_native"):
            return "c_native"
        if caps and caps.get("c_portable"):
            return "c_portable"
        return "python"
    if opts.filter_name == "python":
        return "python"
    if caps is None:
        raise UsageError("native extension is not built; use --filter=python")
    if opts.filter_name == "c_native" and not caps.get("c_native"):
        raise UsageError("c_native filter is not available for this Python version")
    return opts.filter_name


def _validate(opts: Options) -> None:
    if opts.fmt not in ("text", "oneline", "json"):
        raise UsageError(f"unknown --format {opts.fmt!r}; use text, oneline or json")
    if opts.filter_name not in ("auto", "python", "c_portable", "c_native"):
        raise UsageError(
            f"unknown --filter {opts.filter_name!r}; use auto, python, c_portable or c_native"
        )
    if opts.event_mode and not opts.explicit_format:
        opts.fmt = "json"
    if opts.max_user_code_stack_length is None and not opts.event_mode:
        opts.max_user_code_stack_length = 32
    if opts.all_functions:
        if opts.allowed_dirs:
            raise UsageError("--all records every call and cannot be combined with --allowed-dirs")
    for directory in opts.allowed_dirs:
        if not os.path.isabs(directory):
            raise UsageError(f"--allowed-dirs expects absolute paths, got {directory!r}")
    if opts.script is not None:
        script = os.path.abspath(opts.script)
        if not os.path.exists(script):
            raise UsageError(f"script not found: {opts.script}")
        if os.path.isdir(script):
            raise UsageError(
                f"{opts.script} is a directory; use -m <module> to run a package"
            )
    elif not opts.module:
        raise UsageError("missing SCRIPT or -m MODULE")


def _run_script(script_arg: str, args: List[str], on_entry=None) -> None:
    script = os.path.abspath(script_arg)
    script_dir = os.path.dirname(script)

    saved_argv = sys.argv[:]
    saved_path0 = sys.path[0] if sys.path else None
    # argv[0] keeps the spelling used on the command line, like python does.
    sys.argv = [script_arg] + list(args)
    if sys.path:
        sys.path[0] = script_dir
    else:
        sys.path.append(script_dir)

    saved_main = sys.modules.get("__main__")
    module = types.ModuleType("__main__")
    module.__dict__.update(
        {
            "__name__": "__main__",
            "__file__": script,
            "__builtins__": builtins,
            "__spec__": None,
            "__package__": None,
            "__loader__": importlib.machinery.SourceFileLoader("__main__", script),
            "__cached__": None,
        }
    )
    sys.modules["__main__"] = module

    try:
        with io.open_code(script) as handle:
            source = handle.read()
        code = compile(source, script, "exec", dont_inherit=True)
        observer = on_entry() if on_entry else None
        try:
            exec(code, module.__dict__)
        finally:
            if observer:
                observer.stop()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        _print_clean_exception(sys.exc_info()[1])
        raise SystemExit(130) from None
    except BaseException as exc:
        _print_clean_exception(exc)
        raise SystemExit(1) from None
    finally:
        if saved_path0 is not None and sys.path and sys.path[0] == script_dir:
            sys.path[0] = saved_path0
        sys.argv = saved_argv
        if saved_main is not None:
            sys.modules["__main__"] = saved_main


def _run_module(name: str, args: List[str], on_entry=None) -> None:
    import runpy

    saved_argv = sys.argv[:]
    sys.argv = [name] + list(args)
    try:
        if on_entry is None:
            runpy.run_module(name, run_name="__main__", alter_sys=True)
            return
        # Resolve packages and compile before enabling automatic event collection.
        spec = importlib.util.find_spec(name)
        if spec is not None and spec.submodule_search_locations is not None:
            name += ".__main__"
            spec = importlib.util.find_spec(name)
        if spec is None or not hasattr(spec.loader, "get_code"):
            raise ImportError(f"cannot run module {name!r}")
        code = spec.loader.get_code(name)
        if code is None:
            raise ImportError(f"no code for module {name!r}")
        module = types.ModuleType("__main__")
        module.__dict__.update(__spec__=spec, __package__=spec.parent,
                               __file__=spec.origin, __loader__=spec.loader,
                               __cached__=spec.cached)
        saved_main = sys.modules.get("__main__")
        sys.modules["__main__"] = module
        sys.argv[0] = spec.origin
        try:
            observer = on_entry()
            try:
                exec(code, module.__dict__)
            finally:
                observer.stop()
        finally:
            if saved_main is None:
                sys.modules.pop("__main__", None)
            else:
                sys.modules["__main__"] = saved_main
    except SystemExit:
        raise
    except KeyboardInterrupt:
        _print_clean_exception(sys.exc_info()[1])
        raise SystemExit(130) from None
    except BaseException as exc:
        _print_clean_exception(exc)
        raise SystemExit(1) from None
    finally:
        sys.argv = saved_argv


def _print_clean_exception(exc: Optional[BaseException]) -> None:
    if exc is None:
        return
    tb = _strip_internal_frames(exc.__traceback__)
    traceback.print_exception(type(exc), exc, tb, file=sys.stderr)


def _strip_internal_frames(tb):
    while tb is not None and _is_internal_frame(tb.tb_frame):
        tb = tb.tb_next
    return tb


def _is_internal_frame(frame) -> bool:
    filename = frame.f_code.co_filename
    if filename.startswith(_TOOL_DIR + os.sep):
        return True
    return filename.startswith("<frozen runpy") or filename.endswith(os.sep + "runpy.py")


def _silence_stdout() -> None:
    """Replace stdout with /dev/null after a broken pipe.

    Without this the interpreter fails to flush its buffer during shutdown and
    exits with status 120 instead of a useful code.
    """
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    except OSError:
        pass


def _main(argv: List[str]) -> int:
    try:
        opts = parse_args(argv)
    except UsageError as exc:
        print(f"callwatch: {exc}", file=sys.stderr)
        print(USAGE, file=sys.stderr, end="")
        return 2

    if opts.show_help:
        print(HELP, end="")
        return 0
    if opts.show_version:
        print(f"callwatch {__version__}")
        return 0

    # --all is the only way to disable the scope filter; --allowed-dirs
    # replaces the default user-code scope.
    if opts.all_functions:
        matcher = None
    elif opts.allowed_dirs:
        matcher = DirectoryMatcher(opts.allowed_dirs)
    else:
        matcher = UserCodeMatcher(_TOOL_DIR)

    try:
        _validate(opts)
    except UsageError as exc:
        print(f"callwatch: {exc}", file=sys.stderr)
        return 2

    try:
        filter_name = _choose_filter(opts)
    except UsageError as exc:
        print(f"callwatch: {exc}", file=sys.stderr)
        return 2
    recorder_type = Recorder
    recorder_options = {"matcher": matcher}
    if opts.event_mode:
        from .events import EventRecorder

        recorder_type = EventRecorder
        recorder_options = {
            "matcher": matcher if opts.allowed_dirs else None,
            "flow": opts.flow,
            "duration": opts.duration,
            "metadata": opts.metadata,
        }
    if opts.max_user_code_stack_length is not None:
        recorder_options["max_user_code_stack_length"] = opts.max_user_code_stack_length
    output_handle = None
    stream = sys.stdout
    if opts.output:
        try:
            output_handle = open(opts.output, "w", encoding="utf-8")
        except OSError as exc:
            print(
                f"callwatch: cannot open output file {opts.output!r}: {exc}",
                file=sys.stderr,
            )
            return 2
        stream = output_handle

    try:
        recorder = recorder_type(
            fmt=opts.fmt,
            dedupe=opts.dedupe,
            source=opts.source,
            max_hits=opts.max_hits,
            keep_bootstrap=opts.keep_bootstrap,
            quiet=opts.quiet,
            cwd=os.getcwd(),
            filter=filter_name,
            full=opts.all_functions,
            stream=stream,
            **recorder_options,
        )

        stacks = recorder.stacks if opts.event_mode else recorder
        started = False

        def start_recording():
            nonlocal started
            recorder.start()
            started = True
            if not opts.quiet and opts.fmt != "json":
                target = f"-m {opts.module}" if opts.module else opts.script
                if opts.all_functions:
                    what = "all calls"
                elif opts.allowed_dirs:
                    what = "calls under " + ", ".join(matcher.dirs)
                else:
                    what = "user code"
                print(
                    "callwatch: filter=%s, watching %s in %s" % (stacks.filter_name, what, target),
                    file=stream,
                    flush=True,
                )

            return recorder

        # Explicit --all retains the launcher's calls in the original stack report.
        on_entry = start_recording if opts.event_mode and not opts.all_functions else None
        if on_entry is None:
            start_recording()
        try:
            if opts.module:
                _run_module(opts.module, opts.script_args, on_entry)
            else:
                _run_script(opts.script or "", opts.script_args, on_entry)
        finally:
            if started:
                if on_entry is None:
                    recorder.stop()
                try:
                    recorder.finish()
                except BrokenPipeError:
                    stacks.stdout_broken = True
    finally:
        if output_handle is not None:
            output_handle.close()

    if stacks.stdout_broken:
        _silence_stdout()
        return 1

    if opts.strict and not (recorder.events if opts.event_mode else recorder.hits):
        print("callwatch: no call matched", file=sys.stderr)
        return 3
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return _main(list(sys.argv[1:] if argv is None else argv))
    except BrokenPipeError:
        _silence_stdout()
        return 1
    except KeyboardInterrupt:
        return 130
