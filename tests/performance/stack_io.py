"""Compare stack-only and first-hit I/O recording, including JSON export."""

import argparse
import gc
import json
import platform
import random
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from workloads.short_calls import leaf, loop

HERE = Path(__file__).resolve().parent


def workloads(torch, scale):
    yield "short", loop, (200000 // scale,), [1, 200000 // scale]

    def repeat(fn, args, n):
        for _ in range(n):
            value = fn(*args)
        return value

    if torch:
        from workloads.tensor_calls import identity, project, relu

        x = torch.randn(16, 4096)
        for fn, args, n in [
            (identity, (x,), 200000),
            (relu, (x,), 8000),
            (project, (torch.randn(64, 512), torch.randn(512, 512)), 1000),
        ]:
            repeats = n // scale
            yield fn.__name__, repeat, (fn, args, repeats), [repeats]
        target, value = identity, x
    else:
        target, value = leaf, 1

    # Each caller line is distinct. Compile once outside the measured window.
    source = "def sites(fn, x):\n" + "    x = fn(x)\n" * 1000 + "    return x\n"
    namespace = {}
    code = compile(source, str(HERE / "workloads" / "sites.py"), "exec")
    exec(code, namespace)  # noqa: S102 - fixed synthetic source, no user input
    yield "new_sites", namespace["sites"], (target, value), [1] * 1001


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--torch", action="store_true")
    parser.add_argument("--filter", default="auto")
    parser.add_argument("--rounds", type=int, default=11)
    parser.add_argument("--baseline", type=Path, help="Run only the reference checkout")
    args = parser.parse_args()
    assert __debug__, "run with assertions enabled"
    root = (args.baseline or HERE.parents[1]).resolve()
    sys.path.insert(0, str(root))
    import callwatch
    from callwatch.cli import Options, _choose_filter
    from callwatch.matcher import DirectoryMatcher
    from callwatch.recorder import Recorder

    assert Path(callwatch.__file__).resolve().parent == root / "callwatch"
    backend = _choose_filter(Options(filter_name=args.filter))
    torch = None
    if args.torch:
        import torch

        torch.set_num_threads(1)
        torch.manual_seed(0)
        torch.set_grad_enabled(False)
    report = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "torch": torch.__version__ if torch else None,
        "filter": backend,
        "rounds": args.rounds,
        "cases": {},
    }
    rng = random.Random(42)
    modes = ["off", "baseline"] if args.baseline else ["off", "stack", "io"]
    for name, fn, inputs, counts in workloads(torch, 10 if backend == "python" else 1):
        expected = fn(*inputs)
        rows = {mode: {"work_ms": [], "total_ms": []} for mode in modes}
        for repeat in range(args.rounds + 1):
            rng.shuffle(modes)
            for mode in modes:
                gc.collect()
                with tempfile.TemporaryFile(mode="w+") as stream:
                    recorder = None
                    if mode != "off":
                        recorder = Recorder(
                            DirectoryMatcher([str(HERE / "workloads")]),
                            fmt="json",
                            stream=stream,
                            filter=backend,
                            **({"io": True} if mode == "io" else {}),
                        )
                    before = perf_counter_ns()
                    if recorder:
                        recorder.start()
                    start = perf_counter_ns()
                    result = fn(*inputs)
                    end = perf_counter_ns()
                    if recorder:
                        recorder.stop()
                        recorder.finish()
                    after = perf_counter_ns()
                    if torch and isinstance(result, torch.Tensor):
                        assert torch.equal(expected, result)
                    else:
                        assert expected == result
                    row = rows[mode]
                    if recorder:
                        assert not recorder.suppressed and not recorder._disabled
                        assert [h.count for h in recorder.hits] == counts
                        sampled = [h for h in recorder.hits if getattr(h, "io", None)]
                        assert len(sampled) == (len(counts) if mode == "io" else 0)
                        assert all(h.io["outcome"] == "return" for h in sampled)
                        if sampled and torch and name != "short":
                            assert sampled[-1].io["output"]["shape"] == list(
                                result.shape
                            )
                        row["bytes"] = stream.tell()
                    if repeat:
                        row["work_ms"].append((end - start) / 1e6)
                        row["total_ms"].append((after - before) / 1e6)
        for mode, row in rows.items():
            for key in ("work_ms", "total_ms"):
                row["median_" + key] = median(row[key])
            print(
                name,
                mode,
                round(row["median_work_ms"], 3),
                round(row["median_total_ms"], 3),
                file=sys.stderr,
            )
        report["cases"][name] = {
            "hits": sum(counts),
            "unique": len(counts),
            "modes": rows,
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
