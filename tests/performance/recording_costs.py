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

from workloads.log_processing import count_errors, make_batch, summarize
from workloads.short_calls import leaf, loop

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
from callwatch import watch
from callwatch.events import EventRecorder
from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder


def check_events(events, functions, groups, children, timed):
    assert len(events) == groups * (children + 1)
    names = [f"{function.__module__}:{function.__qualname__}" for function in functions]
    previous = 0
    for event_index, event in enumerate(events):
        group_index = event_index % (children + 1)
        assert (
            event["id"] == event_index + 1
            and event["target"] == names[bool(group_index)]
        )
        assert ("parent_id" in event) == (not timed)
        if not timed:
            assert event["parent_id"] == (
                event_index + 1 - group_index if group_index else None
            )
            assert "start_ns" not in event
            continue
        start, end = event["start_ns"], event["end_ns"]
        assert previous <= start <= end and end - start == event["duration_ns"]
        if not group_index:
            last = end
            previous = start
            remaining = event["duration_ns"] - event["self_ns"]
        else:
            assert end <= last and event["duration_ns"] == event["self_ns"]
            remaining -= event["duration_ns"]
            previous = end
            if group_index == children:
                assert remaining == 0
                previous = last


def measure(process_logs):
    if process_logs:
        batch = make_batch()
        functions = [summarize, count_errors]
        groups, children = 50, 4

        def run_workload():
            total = 0
            for _ in range(groups):
                total += summarize(batch)
            return total
    else:
        functions = [loop, leaf]
        groups, children = 1, 200000

        def run_workload():
            return loop(children)

    for function in functions:
        assert watch(function) is function
    expected_result = run_workload()
    randomizer = random.Random(42)
    modes = [
        "off",
        "stacks",
        "all",
        "directory",
        "marked_duration_python",
        "duration",
        "flow",
    ]
    results = {mode: {"samples_ms": []} for mode in modes}
    matcher = DirectoryMatcher([str(REPO_ROOT / "tests/performance/workloads")])
    for repeat in range(10):
        randomizer.shuffle(modes)
        for mode in modes:
            gc.collect()
            with tempfile.TemporaryFile(mode="w+") as stream:
                recorder = None
                if mode == "stacks":
                    recorder = Recorder(
                        matcher, filter="c_native", fmt="json", stream=stream
                    )
                elif mode == "all":
                    recorder = EventRecorder(full=True, stream=stream)
                elif mode == "directory":
                    recorder = EventRecorder(matcher, stream=stream)
                elif mode != "off":
                    recorder = EventRecorder(
                        native=mode != "marked_duration_python",
                        flow=mode == "flow",
                        stream=stream,
                    )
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
                    assert not recorder.suppressed
                    row["records"] = len(
                        recorder.events
                        if hasattr(recorder, "events")
                        else recorder.hits
                    )
                    row["backend"] = (
                        recorder.backend
                        if hasattr(recorder, "backend")
                        else recorder.filter_name
                    )
                    stacks = recorder if mode == "stacks" else recorder.stacks
                    assert not stacks.suppressed and not stacks._disabled
                    row["unique_stacks"] = len(stacks.hits)
                    row["stack_hits"] = stacks.total_hits
                    if mode == "stacks":
                        assert recorder.total_hits == groups * (children + 1)
                    else:
                        if mode in ("duration", "flow"):
                            assert recorder.backend == "local_c"
                        assert not recorder.errors
                        if mode == "all":
                            assert recorder.backend == "global_c"
                            names = [
                                f"{function.__module__}:{function.__qualname__}"
                                for function in functions
                            ]
                            actual = [
                                event["target"]
                                for event in recorder.events
                                if event["target"] in names
                            ]
                            assert (
                                actual == ([names[0]] + [names[1]] * children) * groups
                            )
                            assert all(
                                event["self_ns"] >= 0 for event in recorder.events
                            )
                        else:
                            check_events(
                                recorder.events,
                                functions,
                                groups,
                                children,
                                mode != "flow",
                            )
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
