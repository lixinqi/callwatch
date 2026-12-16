"""Run with a clean checkout of the reference version supplied via --baseline."""

import argparse
import gc
import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns

PERFORMANCE_DIR = Path(__file__).resolve().parent
MODES = [
    "off",
    "old-auto",
    "new-auto",
    "old-python",
    "new-python",
    "old-every",
    "directory",
    "metadata",
]


def measure(args):
    root = (
        args.baseline if args.worker.startswith("old-") else PERFORMANCE_DIR.parents[1]
    )
    sys.path.insert(0, str(root))
    import callwatch
    from callwatch.cli import Options, _choose_filter
    from callwatch.matcher import DirectoryMatcher
    from callwatch.recorder import Recorder

    assert Path(callwatch.__file__).resolve().parent == root.resolve() / "callwatch"
    from workloads.log_processing import make_batch, summarize
    from workloads.short_calls import loop

    mode = args.worker
    filter_name = _choose_filter(Options()) if mode.endswith("-auto") else "python"
    environment = {"python": platform.python_version(), "platform": platform.platform()}
    batch = make_batch()

    def create_recorder(case, stream):
        if mode == "off":
            return None
        scope = PERFORMANCE_DIR / ("unmatched" if case == "miss" else "workloads")
        matcher = DirectoryMatcher([str(scope)])
        if "-" in mode:
            return Recorder(
                matcher,
                filter=filter_name,
                fmt="json",
                stream=stream,
                dedupe=mode != "old-every",
            )
        from callwatch.events import EventRecorder

        return EventRecorder(
            matcher,
            stream=stream,
            duration=mode == "directory",
            metadata=mode == "metadata",
        )

    def run(case):
        if case != "batch":
            return loop(args.calls)
        result = 0
        for _ in range(args.batches):
            result += summarize(batch)
        return result

    results = {}
    for case in args.cases:
        if case != "batch" and mode == "old-every":
            continue
        reference = run(case)
        checksum = str(reference)
        samples = []
        for repeat in range(args.repeats + 1):
            gc.collect()
            with tempfile.TemporaryFile(mode="w+") as stream:
                recorder = create_recorder(case, stream)
                if recorder:
                    recorder.start()
                start = perf_counter_ns()
                result = run(case)
                elapsed_ns = perf_counter_ns() - start
                if recorder:
                    recorder.stop()
                    # Old Python recorder may leave the bound callback installed.
                    sys.setprofile(None)
                    assert not recorder.suppressed
                    if hasattr(recorder, "errors"):
                        assert (
                            not recorder.errors
                            and not recorder.as_dict()["stats"]["incomplete"]
                        )
                assert reference == result
                if repeat:
                    samples.append(elapsed_ns / 1e6)
                if repeat == args.repeats:
                    write_ms = size = 0
                    if recorder:
                        start = perf_counter_ns()
                        recorder.finish()
                        write_ms = (perf_counter_ns() - start) / 1e6
                        size = stream.tell()
                    if hasattr(recorder, "backend"):
                        filter_name = recorder.backend
                    results[case] = {
                        "median_ms": median(samples),
                        "samples_ms": samples,
                        "json_ms": write_ms,
                        "json_bytes": size,
                        "checksum": checksum,
                        "recorded": len(
                            recorder.events
                            if hasattr(recorder, "events")
                            else recorder.hits
                        )
                        if recorder
                        else 0,
                    }
                del recorder
    return {
        "environment": environment,
        "filter": filter_name if mode != "off" else None,
        "cases": results,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--worker", choices=MODES)
    parser.add_argument(
        "--cases",
        nargs="+",
        choices=["miss", "hit", "batch"],
        default=["miss", "hit", "batch"],
    )
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--calls", type=int, default=200000)
    parser.add_argument("--batches", type=int, default=50)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(measure(args)))
        return
    report = {
        "repeats": args.repeats,
        "calls": args.calls,
        "batches": args.batches,
        "modes": {},
    }
    for mode in MODES:
        result = subprocess.check_output(
            [sys.executable, __file__, *sys.argv[1:], "--worker", mode], text=True
        )
        row = json.loads(result)
        report["modes"][mode] = row
        for case, data in row["cases"].items():
            baseline = report["modes"]["off"]["cases"][case]
            assert data["checksum"] == baseline["checksum"]
            data["ratio"] = data["median_ms"] / baseline["median_ms"]
        print(
            mode,
            {key: round(value["median_ms"], 3) for key, value in row["cases"].items()},
            file=sys.stderr,
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
