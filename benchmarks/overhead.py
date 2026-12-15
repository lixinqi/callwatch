"""Run with a clean checkout of the reference version supplied via --baseline."""

import argparse
import gc
import hashlib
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
    "pytorch",
    "operators",
    "both",
]


def measure(args):
    root = args.baseline if args.worker.startswith("old-") else HERE.parent
    sys.path.insert(0, str(root))
    import callwatch
    from callwatch.cli import Options, _choose_filter
    from callwatch.matcher import DirectoryMatcher
    from callwatch.recorder import Recorder

    assert Path(callwatch.__file__).resolve().parent == root.resolve() / "callwatch"
    from inputs.work import loop

    mode = args.worker
    kind = _choose_filter(Options()) if mode.endswith("-auto") else "python"
    env = {"python": platform.python_version(), "platform": platform.platform()}
    if "torch" in args.cases:
        import torch
        from inputs.model import Network

        env["torch"] = str(torch.__version__)
        torch.set_num_threads(1)
        torch.manual_seed(42)
        torch.set_grad_enabled(False)
        model = Network().eval()
        x = torch.randn(1, 128, 256)
    if mode in ("pytorch", "operators", "both"):
        from callwatch.pytorch import TorchPlugin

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

        plugins = (
            [
                TorchPlugin(
                    operators=mode in ("operators", "both"),
                    modules=mode in ("pytorch", "both"),
                )
            ]
            if mode in ("pytorch", "operators", "both")
            else []
        )
        return WatchedTimeline(
            matcher,
            stream=stream,
            metadata=mode in ("metadata", "pytorch", "both"),
            plugins=plugins,
        )

    def run(case):
        if case != "torch":
            return loop(args.calls)
        for _ in range(args.forwards):
            result = model(x)
        return result

    rows = {}
    for case in args.cases:
        if case != "torch" and mode in ("pytorch", "operators", "both", "old-every"):
            continue
        # Initialize BLAS and any lazy dispatch caches outside measurements.
        reference = run(case)
        if case == "torch":
            checksum = hashlib.sha256(reference.numpy().tobytes()).hexdigest()
        else:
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
                        assert not rec.errors and all("end_ns" in e for e in rec.events)
                if case == "torch":
                    assert torch.equal(reference, result)
                    if mode in ("operators", "both"):
                        work = [
                            op["workload"]
                            for e in rec.events
                            for op in e.get("operators", [])
                        ]
                        assert len(work) == args.forwards * 4 * 3
                        assert sum(
                            w["logical_flops"] for w in work
                        ) == args.forwards * 4 * (
                            2 * 128 * 256 * (768 + 256) + 4 * 4 * 128 * 128 * 64
                        )
                else:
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
        choices=["miss", "hit", "torch"],
        default=["miss", "hit", "torch"],
    )
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--calls", type=int, default=200000)
    parser.add_argument("--forwards", type=int, default=50)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(measure(args)))
        return
    report = {
        "repeats": args.repeats,
        "calls": args.calls,
        "forwards": args.forwards,
        "modes": {},
    }
    for mode in MODES:
        if (
            mode in ("pytorch", "operators", "both", "old-every")
            and "torch" not in args.cases
        ):
            continue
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
