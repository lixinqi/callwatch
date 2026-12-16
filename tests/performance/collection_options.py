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

from workloads.log_processing import make_batch, summarize

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
from callwatch.events import EventRecorder
from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder

FEATURE_NAMES = ("flow", "duration", "metadata")


def measure():
    assert __debug__, "run with assertions enabled"
    batch = make_batch()

    def run_workload():
        result = 0
        for _ in range(50):
            result += summarize(batch)
        return result

    expected = run_workload()
    assert expected == 10000
    scope = DirectoryMatcher([str(REPO_ROOT / "tests/performance/workloads")])
    modes = [None] + [
        combination
        for size in range(len(FEATURE_NAMES) + 1)
        for combination in itertools.combinations(FEATURE_NAMES, size)
    ]
    results = {mode: {"samples_ms": []} for mode in modes}
    randomizer = random.Random(42)
    baseline = None
    for repeat in range(8):
        randomizer.shuffle(modes)
        for mode in modes:
            recorder = None
            with tempfile.TemporaryFile(mode="w+") as stream:
                if mode == ():
                    recorder = Recorder(
                        scope, filter="c_native", fmt="json", stream=stream
                    )
                elif mode:
                    recorder = EventRecorder(
                        scope,
                        stream=stream,
                        **{feature: feature in mode for feature in FEATURE_NAMES},
                    )
                if recorder:
                    recorder.start()
                start = perf_counter_ns()
                actual = run_workload()
                elapsed_ms = (perf_counter_ns() - start) / 1e6
                if recorder:
                    recorder.stop()
                assert actual == expected
                row = results[mode]
                if repeat:
                    row["samples_ms"].append(elapsed_ms)
                if not recorder:
                    continue
                assert not recorder.suppressed
                row["records"] = len(recorder.events if mode else recorder.hits)
                stacks = recorder.stacks if mode else recorder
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
                assert (
                    recorder.backend == "global_c" and tuple(recorder.features) == mode
                )
                assert not recorder.errors and len(recorder.events) == 250
                for event_index, event in enumerate(recorder.events):
                    target = "count_errors" if event_index % 5 else "summarize"
                    assert event["target"].endswith(target)
                    assert ("duration_ns" in event) == ("duration" in mode)
                    assert ("parent_id" in event) == ("flow" in mode)
                    assert ("inputs" in event) == ("metadata" in mode)
                    assert "incomplete" not in event
                    if "flow" in mode:
                        assert event["parent_id"] == (
                            event_index - event_index % 5 + 1
                            if event_index % 5
                            else None
                        )
                    if "duration" in mode:
                        assert 0 <= event["self_ns"] <= event["duration_ns"]
    output = {}
    for mode, row in results.items():
        name = "off" if mode is None else "+".join(mode) or "stacks"
        row["median_ms"] = statistics.median(row["samples_ms"])
        row["delta_pct"] = round(
            100
            * (row["median_ms"] / statistics.median(results[None]["samples_ms"]) - 1),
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
