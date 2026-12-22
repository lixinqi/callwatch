"""Measure stack recording and JSON export separately. Run from repo root."""

import gc
import json
import platform
import random
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns

from workloads.log_processing import make_batch, summarize
from workloads.short_calls import loop

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from callwatch.cli import Options, _choose_filter
from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder


def measure(process_logs):
    if process_logs:
        batch = make_batch()
        groups, children = 50, 4

        def run_workload():
            total = 0
            for _ in range(groups):
                total += summarize(batch)
            return total
    else:
        groups, children = 1, 200000

        def run_workload():
            return loop(children)

    expected_result = run_workload()
    randomizer = random.Random(42)
    modes = ["off", _choose_filter(Options())]
    if "python" not in modes:
        modes.append("python")
    results = {mode: {"samples_ms": []} for mode in modes}
    matcher = DirectoryMatcher([str(Path(__file__).resolve().parent / "workloads")])
    for repeat in range(10):
        randomizer.shuffle(modes)
        for mode in modes:
            gc.collect()
            with tempfile.TemporaryFile(mode="w+") as stream:
                recorder = None
                if mode != "off":
                    recorder = Recorder(matcher, filter=mode, fmt="json", stream=stream)
                before_start = perf_counter_ns()
                if recorder:
                    recorder.start()
                before_work = perf_counter_ns()
                result = run_workload()
                after_work = perf_counter_ns()
                if recorder:
                    recorder.stop()
                after_stop = perf_counter_ns()
                if recorder:
                    recorder.finish()
                after_export = perf_counter_ns()
                assert expected_result == result
                row = results[mode]
                if recorder:
                    assert not recorder.suppressed and not recorder._disabled
                    assert recorder.total_hits == groups * (children + 1)
                    assert [hit.count for hit in recorder.hits] == [groups, groups * children]
                    row["backend"] = recorder.filter_name
                    row["unique_stacks"] = len(recorder.hits)
                    row["stack_hits"] = recorder.total_hits
                if repeat:
                    row["samples_ms"].append(
                        [
                            (before_work - before_start) / 1e6,
                            (after_work - before_work) / 1e6,
                            (after_stop - after_work) / 1e6,
                            (after_export - after_stop) / 1e6,
                            (after_export - before_start) / 1e6,
                        ]
                    )
                del recorder
    for row in results.values():
        keys = ["start", "work", "stop", "export", "total"]
        row["median_ms"] = dict(
            zip(keys, map(statistics.median, zip(*row["samples_ms"])))
        )
        print(row.get("backend", "off"), row["median_ms"], file=sys.stderr)
    return results


if __name__ == "__main__":
    assert __debug__, "correctness checks require assertions"
    print(
        json.dumps(
            {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "micro": measure(False),
                "batch": measure(True),
            },
            separators=(",", ":"),
        )
    )
