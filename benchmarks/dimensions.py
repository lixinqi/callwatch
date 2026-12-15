"""Eight CLI-equivalent configurations plus a no-observer reference on one workload."""

import itertools
import json
import platform
import random
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from inputs.work import make_batch, summarize

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder
from callwatch.watched import WatchedTimeline

NAMES = ("sequence", "watched", "metadata")


def measure():
    assert __debug__, "run with assertions enabled"
    batch = make_batch()

    def work():
        result = 0
        for _ in range(50):
            result += summarize(batch)
        return result

    expected = work()
    assert expected == 10000
    scope = DirectoryMatcher([str(ROOT / "benchmarks/inputs")])
    modes = [None] + [
        combo
        for size in range(len(NAMES) + 1)
        for combo in itertools.combinations(NAMES, size)
    ]
    rows = {m: {"samples_ms": []} for m in modes}
    rng = random.Random(42)
    baseline = None
    for repeat in range(8):
        rng.shuffle(modes)
        for mode in modes:
            rec = None
            with tempfile.TemporaryFile(mode="w+") as stream:
                if mode == ():
                    rec = Recorder(scope, filter="c_native", fmt="json", stream=stream)
                elif mode:
                    rec = WatchedTimeline(
                        scope, stream=stream, **{n: n in mode for n in NAMES}
                    )
                if rec:
                    rec.start()
                start = perf_counter_ns()
                actual = work()
                elapsed = (perf_counter_ns() - start) / 1e6
                if rec:
                    rec.stop()
                assert actual == expected
                row = rows[mode]
                if repeat:
                    row["samples_ms"].append(elapsed)
                if not rec:
                    continue
                assert not rec.suppressed and not rec._disabled
                row["records"] = len(rec.hits)
                stacks = rec.stacks if mode else rec
                assert stacks.total_hits == 250 and not stacks.suppressed
                assert not stacks._disabled and len(stacks.hits) == 2
                signature = [hit.as_dict() for hit in stacks.hits]
                if baseline is None:
                    baseline = signature
                assert signature == baseline
                row["unique_stacks"] = len(signature)
                row["stack_hits"] = stacks.total_hits
                if mode == ():
                    continue
                assert rec.backend == "global_c" and tuple(rec.features) == mode
                assert not rec.errors and len(rec.hits) == 250
                for i, e in enumerate(rec.hits):
                    target = "count_errors" if i % 5 else "summarize"
                    assert e["target"].endswith(target)
                    assert ("duration_ns" in e) == ("watched" in mode)
                    assert ("parent_id" in e) == ("sequence" in mode)
                    assert ("inputs" in e) == ("metadata" in mode)
                    assert "incomplete" not in e
                    if "sequence" in mode:
                        assert e["parent_id"] == (i - i % 5 + 1 if i % 5 else None)
                    if "watched" in mode:
                        assert 0 <= e["self_ns"] <= e["duration_ns"]
    output = {}
    for mode, row in rows.items():
        name = "off" if mode is None else "+".join(mode) or "stacks"
        row["median_ms"] = statistics.median(row["samples_ms"])
        row["delta_pct"] = round(
            100 * (row["median_ms"] / statistics.median(rows[None]["samples_ms"]) - 1),
            2,
        )
        output[name] = row
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "modes": output,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
