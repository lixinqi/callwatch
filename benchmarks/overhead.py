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

HERE = Path(__file__).resolve().parent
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
    root = args.baseline if args.worker.startswith("old-") else HERE.parent
    sys.path.insert(0, str(root))
    import callwatch
    from callwatch.cli import Options, _choose_filter
    from callwatch.matcher import DirectoryMatcher
    from callwatch.recorder import Recorder

    assert Path(callwatch.__file__).resolve().parent == root.resolve() / "callwatch"
    from inputs.work import loop, make_batch, summarize

    mode = args.worker
    kind = _choose_filter(Options()) if mode.endswith("-auto") else "python"
    env = {"python": platform.python_version(), "platform": platform.platform()}
    batch = make_batch()

    def recorder(case, stream):
        if mode == "off":
            return None
        scope = HERE / ("unmatched" if case == "miss" else "inputs")
        matcher = DirectoryMatcher([str(scope)])
        if "-" in mode:
            return Recorder(
                matcher,
                filter=kind,
                fmt="json",
                stream=stream,
                dedupe=mode != "old-every",
            )
        from callwatch.watched import WatchedTimeline

        return WatchedTimeline(
            matcher,
            stream=stream,
            watched=mode == "directory",
            metadata=mode == "metadata",
        )

    def run(case):
        if case != "batch":
            return loop(args.calls)
        result = 0
        for _ in range(args.batches):
            result += summarize(batch)
        return result

    rows = {}
    for case in args.cases:
        if case != "batch" and mode == "old-every":
            continue
        reference = run(case)
        checksum = str(reference)
        samples = []
        for repeat in range(args.repeats + 1):
            gc.collect()
            with tempfile.TemporaryFile(mode="w+") as stream:
                rec = recorder(case, stream)
                if rec:
                    rec.start()
                start = perf_counter_ns()
                result = run(case)
                elapsed = perf_counter_ns() - start
                if rec:
                    rec.stop()
                    # Old Python recorder may leave the bound callback installed.
                    sys.setprofile(None)
                    assert not rec.suppressed and not rec._disabled
                    if hasattr(rec, "errors"):
                        assert (
                            not rec.errors and not rec.as_dict()["stats"]["incomplete"]
                        )
                assert reference == result
                if repeat:
                    samples.append(elapsed / 1e6)
                if repeat == args.repeats:
                    write_ms = size = 0
                    if rec:
                        start = perf_counter_ns()
                        rec.finish()
                        write_ms = (perf_counter_ns() - start) / 1e6
                        size = stream.tell()
                    if hasattr(rec, "backend"):
                        kind = rec.backend
                    rows[case] = {
                        "median_ms": median(samples),
                        "samples_ms": samples,
                        "json_ms": write_ms,
                        "json_bytes": size,
                        "checksum": checksum,
                        "recorded": len(rec.hits) if rec else 0,
                    }
                del rec
    return {
        "environment": env,
        "filter": kind if mode != "off" else None,
        "cases": rows,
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
        out = subprocess.check_output(
            [sys.executable, __file__, *sys.argv[1:], "--worker", mode], text=True
        )
        row = json.loads(out)
        report["modes"][mode] = row
        for case, data in row["cases"].items():
            baseline = report["modes"]["off"]["cases"][case]
            assert data["checksum"] == baseline["checksum"]
            data["ratio"] = data["median_ms"] / baseline["median_ms"]
        print(
            mode,
            {k: round(v["median_ms"], 3) for k, v in row["cases"].items()},
            file=sys.stderr,
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
