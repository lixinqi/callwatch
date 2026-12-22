"""Compare stack recording with first-hit I/O per function or per stack."""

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

    # Keep the number of paths fixed but give each call a distinct function.
    definitions = "".join(f"def f{i}(x): return x\n" for i in range(1000))
    calls = "".join(f"    x = f{i}(x)\n" for i in range(1000))
    source = definitions + "def functions(x):\n" + calls + "    return x\n"
    code = compile(source, str(HERE / "workloads" / "functions.py"), "exec")
    exec(code, namespace)  # noqa: S102 - fixed synthetic source, no user input
    yield "new_functions", namespace["functions"], (value,), [1] * 1001


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--torch", action="store_true")
    parser.add_argument("--filter", default="auto")
    parser.add_argument("--rounds", type=int, default=11)
    reference = parser.add_mutually_exclusive_group()
    reference.add_argument("--baseline", type=Path, help="Stack-only checkout")
    reference.add_argument(
        "--per-stack", type=Path, help="Previous per-stack I/O checkout"
    )
    args = parser.parse_args()
    assert __debug__, "run with assertions enabled"
    root = (args.baseline or args.per_stack or HERE.parents[1]).resolve()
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
        "io_scope": None
        if args.baseline
        else ("stack" if args.per_stack else "function"),
        "cases": {},
    }
    rng = random.Random(42)
    modes = ["off", "baseline"] if args.baseline else ["off", "stack", "io"]
    for name, fn, inputs, counts in workloads(torch, 10 if backend == "python" else 1):
        expected = fn(*inputs)
        functions = 2 if name == "new_sites" else len(counts)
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
                        n_samples = len(counts) if args.per_stack else functions
                        assert len(sampled) == (n_samples if mode == "io" else 0)
                        refs = [h for h in recorder.hits if getattr(h, "io_ref", None)]
                        assert len(refs) == (len(counts) - n_samples if sampled else 0)
                        for hit in refs:
                            owner = recorder.hits[hit.io_ref - 1]
                            assert owner.io and owner.target == hit.target
                            assert owner.index < hit.index and hit.io is None
                        row["samples"] = len(sampled)
                        row["references"] = len(refs)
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
            "functions": functions,
            "modes": rows,
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
