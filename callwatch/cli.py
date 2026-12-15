"""Command line interface: run a program and report its call stacks."""

from __future__ import annotations

import builtins
import importlib.machinery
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

execution timeline (JSON, one event per call segment):
      --watched        time all Python calls or only @watch functions when present
      --sequence       record call order without timestamps, same scope as --watched
                       explicit --all or --allowed-dirs overrides @watch selection
      --metadata       add argument and result types (implies --watched)
      --pytorch        include tensor metadata and module paths (implies --metadata)
      --operators      independently record GEMM and SDPA work (implies --watched)

what to show:
  -f, --format FORMAT  text (default), oneline, json
  -o, --output FILE    write callwatch output to FILE (default: stdout)
  -s, --source         print the source line under every frame
      --no-dedupe      print every hit instead of one line per unique stack
      --max-hits N     stop recording new stacks after N (0 = unlimited)
      --max-user-code-stack-length N
                       skip stacks with more than N user-code frames
                       (-1 = unlimited; default: 32 for stacks, unlimited for --watched)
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
    watched: bool = False
    sequence: bool = False
    metadata: bool = False
    pytorch: bool = False
    operators: bool = False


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
        if token in ("--watched", "--sequence"):
            opts.watched = True
            opts.sequence |= token == "--sequence"
            index += 1
            continue
        if token in ("--metadata", "--pytorch", "--operators"):
            opts.watched = True
            opts.metadata |= token in ("--metadata", "--pytorch")
            opts.pytorch |= token == "--pytorch"
            opts.operators |= token == "--operators"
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
            opts.fmt = _value(argv, index + 1, token)
            index += 2
            continue
        if token.startswith("--format="):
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
    if opts.watched:
        if opts.sequence and (opts.metadata or opts.operators):
            raise UsageError("--sequence cannot be combined with metadata or plugins")
        if opts.filter_name not in ("auto", "python"):
            raise UsageError("use --filter=auto or --filter=python with --watched")
        if opts.fmt not in ("text", "json") or opts.source:
            raise UsageError("watched reports use JSON without source")
        opts.fmt = "json"
    if opts.max_user_code_stack_length is None:
        opts.max_user_code_stack_length = -1 if opts.watched else 32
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


def _run_script(script_arg: str, args: List[str], observer=None) -> None:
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
        if observer:
            observer.start()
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


def _run_module(name: str, args: List[str]) -> None:
    import runpy

    saved_argv = sys.argv[:]
    sys.argv = [name] + list(args)
    try:
        runpy.run_module(name, run_name="__main__", alter_sys=True)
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
        filter_name = opts.filter_name if opts.watched else _choose_filter(opts)
    except UsageError as exc:
        print(f"callwatch: {exc}", file=sys.stderr)
        return 2
    recorder_type = Recorder
    extra = {"matcher": matcher}
    if opts.watched:
        from .watched import WatchedTimeline
        recorder_type = WatchedTimeline
        extra = {
            "matcher": matcher if opts.allowed_dirs else None,
            "sequence": opts.sequence,
            "metadata": opts.metadata,
        }
        if opts.pytorch or opts.operators:
            try:
                from .pytorch import TorchPlugin
            except ImportError as exc:
                print(f"callwatch: install callwatch[pytorch] for tensor tracing: {exc}", file=sys.stderr)
                return 2
            extra["plugins"] = [TorchPlugin(operators=opts.operators, modules=opts.pytorch)]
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
            max_user_code_stack_length=opts.max_user_code_stack_length,
            keep_bootstrap=opts.keep_bootstrap,
            quiet=opts.quiet,
            cwd=os.getcwd(),
            filter=filter_name,
            full=opts.all_functions,
            stream=stream,
            **extra,
        )

        if not opts.quiet and opts.fmt != "json":
            target = f"-m {opts.module}" if opts.module else opts.script
            if opts.all_functions:
                what = "all calls"
            elif opts.allowed_dirs:
                what = "calls under " + ", ".join(matcher.dirs)
            else:
                what = "user code"
            print(
                "callwatch: filter=%s, watching %s in %s" % (filter_name, what, target),
                file=stream,
                flush=True,
            )

        # Start watched scripts at exec so CLI setup cannot exhaust --max-hits.
        at_exec = opts.watched and not opts.module
        if not at_exec:
            recorder.start()
        try:
            if opts.module:
                _run_module(opts.module, opts.script_args)
            else:
                _run_script(opts.script or "", opts.script_args, recorder if at_exec else None)
        finally:
            if not at_exec:
                recorder.stop()
            try:
                recorder.finish()
            except BrokenPipeError:
                recorder.stdout_broken = True
    finally:
        if output_handle is not None:
            output_handle.close()

    if recorder.stdout_broken:
        _silence_stdout()
        return 1

    if opts.strict and not recorder.hits:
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
