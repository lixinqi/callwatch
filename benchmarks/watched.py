"""Compare equal target sets with/without local monitoring. Run from repo root."""

import gc
import json
import platform
import random
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from inputs.work import leaf, loop

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from callwatch import watch
from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder
from callwatch.watched import WatchedTimeline


def check(events, functions, groups, children, timed):
    assert len(events) == groups * (children + 1)
    names = [f"{f.__module__}:{f.__qualname__}" for f in functions]
    previous = 0
    for i, event in enumerate(events):
        pos = i % (children + 1)
        assert event["id"] == i + 1 and event["target"] == names[bool(pos)]
        assert ("parent_id" in event) == (not timed)
        if not timed:
            assert event["parent_id"] == (i + 1 - pos if pos else None)
            assert "start_ns" not in event
            continue
        start, end = event["start_ns"], event["end_ns"]
        assert previous <= start <= end and end - start == event["duration_ns"]
        if not pos:
            last = end
            previous = start
            remaining = event["duration_ns"] - event["self_ns"]
        else:
            assert end <= last and event["duration_ns"] == event["self_ns"]
            remaining -= event["duration_ns"]
            previous = end
            if pos == children:
                assert remaining == 0
                previous = last


def measure(model):
    if model:
        import torch
        from inputs.model import Block, Network

        torch.set_num_threads(1)
        torch.set_grad_enabled(False)
        torch.manual_seed(42)
        net = Network().eval()
        x = torch.randn(1, 128, 256)
        functions = [Network.forward, Block.forward]
        groups, children = 50, 4

        def work():
            for _ in range(groups):
                y = net(x)
            return y
    else:
        functions = [loop, leaf]
        groups, children = 1, 200000

        def work():
            return loop(children)

    for fn in functions:
        assert watch(fn) is fn
    ref = work()
    rng = random.Random(42)
    modes = [
        "off",
        "stacks",
        "all",
        "directory",
        "watched_python",
        "watched",
        "sequence",
    ]
    rows = {m: {"samples_ms": []} for m in modes}
    matcher = DirectoryMatcher([str(ROOT / "benchmarks/inputs")])
    for repeat in range(10):
        rng.shuffle(modes)
        for mode in modes:
            gc.collect()
            with tempfile.TemporaryFile(mode="w+") as stream:
                rec = None
                if mode == "stacks":
                    rec = Recorder(
                        matcher, filter="c_native", fmt="json", stream=stream
                    )
                elif mode == "all":
                    rec = WatchedTimeline(full=True, stream=stream)
                elif mode == "directory":
                    rec = WatchedTimeline(matcher, stream=stream)
                elif mode != "off":
                    rec = WatchedTimeline(
                        native=mode != "watched_python",
                        sequence=mode == "sequence",
                        stream=stream,
                    )
                t0 = perf_counter_ns()
                if rec:
                    rec.start()
                t1 = perf_counter_ns()
                out = work()
                t2 = perf_counter_ns()
                if rec:
                    rec.stop()
                t3 = perf_counter_ns()
                if rec:
                    rec.finish()
                t4 = perf_counter_ns()
                assert torch.equal(ref, out) if model else ref == out
                row = rows[mode]
                if rec:
                    assert not rec.suppressed and not rec._disabled
                    row["records"] = len(rec.hits)
                    row["backend"] = getattr(rec, "backend", rec.filter_name)
                    stacks = rec if mode == "stacks" else rec.stacks
                    assert not stacks.suppressed and not stacks._disabled
                    row["unique_stacks"] = len(stacks.hits)
                    row["stack_hits"] = stacks.total_hits
                    if mode == "stacks":
                        assert rec.total_hits == groups * (children + 1)
                    else:
                        if mode in ("watched", "sequence"):
                            assert rec.backend == "local_c"
                        assert not rec.errors
                        if mode == "all":
                            assert rec.backend == "global_c"
                            names = [
                                f"{fn.__module__}:{fn.__qualname__}" for fn in functions
                            ]
                            actual = [
                                e["target"] for e in rec.hits if e["target"] in names
                            ]
                            assert (
                                actual == ([names[0]] + [names[1]] * children) * groups
                            )
                            assert all(e["self_ns"] >= 0 for e in rec.hits)
                        else:
                            check(
                                rec.hits,
                                functions,
                                groups,
                                children,
                                mode != "sequence",
                            )
                if repeat:
                    row["samples_ms"].append(
                        [
                            (t1 - t0) / 1e6,
                            (t2 - t1) / 1e6,
                            (t3 - t2) / 1e6,
                            (t4 - t3) / 1e6,
                            (t4 - t0) / 1e6,
                        ]
                    )
                del rec
    for row in rows.values():
        keys = ["start", "work", "stop", "export", "total"]
        row["median_ms"] = dict(
            zip(keys, map(statistics.median, zip(*row["samples_ms"])))
        )
        print(row.get("backend", "off"), row["median_ms"], file=sys.stderr)
    return rows


if __name__ == "__main__":
    assert __debug__, "correctness checks require assertions"
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "micro": measure(False),
                "model": measure(True),
                "torch": str(sys.modules["torch"].__version__),
            },
            separators=(",", ":"),
        )
    )
