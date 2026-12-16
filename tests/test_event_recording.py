import asyncio
import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder
from callwatch.watched import Plugin, WatchedTimeline

ROOT = Path(__file__).resolve().parent.parent
MATCH = DirectoryMatcher([str(ROOT / "tests")])


def leaf(n, *extra, label=None, **other):
    return n + 1


def recurse(n):
    if n:
        return recurse(n - 1)
    time.sleep(0.003)
    return 0


def fails():
    raise ValueError("expected")


def yield_values():
    yield 1
    yield 2


class EventRecordingTests(unittest.TestCase):
    def test_nested_duration(self):
        with WatchedTimeline(MATCH, flow=True, watched=True) as recording:
            recurse(3)
            leaf(2)
        data = recording.as_dict()
        self.assertEqual(data["stats"]["incomplete"], 0)
        self.assertEqual(
            [child["parent_id"] for child in recording.events], [None, 1, 2, 3, None]
        )
        for event in recording.events:
            self.assertEqual(event["end_ns"] - event["start_ns"], event["duration_ns"])
            child_duration_ns = sum(
                child["duration_ns"]
                for child in recording.events
                if child["parent_id"] == event["id"]
            )
            self.assertEqual(event["self_ns"] + child_duration_ns, event["duration_ns"])
            self.assertGreaterEqual(event["self_ns"], 0)
        self.assertGreaterEqual(recording.events[3]["duration_ns"], 2_000_000)
        self.assertEqual(data["summary"][recording.events[0]["target"]]["calls"], 4)

    def test_thread_and_restore(self):
        prev = sys.getprofile()

        def observer(frame, event, arg):
            pass

        try:
            sys.setprofile(observer)
            with WatchedTimeline(MATCH, flow=True, watched=True) as recording:
                th = threading.Thread(target=recurse, args=(1,))
                th.start()
                leaf(1)
                th.join()
            self.assertIs(sys.getprofile(), observer)
            self.assertEqual(len({event["thread_id"] for event in recording.events}), 2)
            events_by_id = {event["id"]: event for event in recording.events}
            for event in recording.events:
                if event["parent_id"]:
                    self.assertEqual(
                        event["thread_id"],
                        events_by_id[event["parent_id"]]["thread_id"],
                    )
            recorder = Recorder(MATCH, fmt="json")
            recorder.start()
            recorder.stop()
            self.assertIs(sys.getprofile(), observer)
        finally:
            sys.setprofile(prev)

    def test_generators_and_exceptions(self):
        with WatchedTimeline(MATCH, flow=True, watched=True) as recording:
            with self.assertRaises(ValueError):
                fails()
            self.assertEqual(list(yield_values()), [1, 2])
            leaf(9)
        self.assertTrue(all(event["parent_id"] is None for event in recording.events))
        self.assertEqual(recording.as_dict()["stats"]["incomplete"], 0)
        self.assertEqual(
            sum(event["target"].endswith("yield_values") for event in recording.events),
            3,
        )

    def test_coroutines(self):
        async def job():
            leaf(2)
            await asyncio.sleep(0.001)
            leaf(1)

        async def run():
            with WatchedTimeline(
                MATCH, metadata=True, flow=True, watched=True
            ) as recording:
                await asyncio.gather(job(), job())
            return recording

        jobs = [
            event
            for event in asyncio.run(run()).events
            if event["target"].endswith("job")
        ]
        self.assertEqual(len(jobs), 4)
        self.assertTrue(all(event["duration_ns"] >= 0 for event in jobs))
        self.assertEqual(len({event["task_id"] for event in jobs}), 2)
        self.assertTrue(all(event["caller_line"] for event in jobs))
        self.assertTrue(all(event["parent_id"] is None for event in jobs))

    def test_limit_and_depth(self):
        with WatchedTimeline(MATCH, max_hits=2) as recording:
            recurse(4)
        self.assertEqual(len(recording.events), 2)
        self.assertEqual(recording.suppressed, 3)
        self.assertEqual(recording.as_dict()["stats"]["incomplete"], 0)
        with WatchedTimeline(MATCH, max_user_code_stack_length=1) as recording:
            recurse(2)
            leaf(1)
        self.assertEqual(len(recording.events), 2)
        self.assertEqual(recording.suppressed, 2)

    def test_plugins_and_safe_parameters(self):
        class Extension(Plugin):
            def on_call(self, frame, event):
                event["phase"] = "probe"

            def on_return(self, result, event):
                raise RuntimeError("plugin failed")

        recursive_list = []
        recursive_list.append(recursive_list)
        with WatchedTimeline(MATCH, metadata=True, plugins=[Extension()]) as recording:
            self.assertEqual(leaf(2, recursive_list, label="secret-text", unused=1), 3)
        report = recording.as_dict()
        self.assertNotIn("secret-text", json.dumps(report))
        self.assertEqual(recording.events[0]["phase"], "probe")
        self.assertEqual(recording.events[0]["inputs"]["label"]["length"], 11)
        self.assertEqual(recording.events[0]["output"]["type"], "int")
        self.assertEqual(sum(recording.errors.values()), 1)

    def test_open_event(self):
        def stop_inside(recording):
            recording.stop()

        with WatchedTimeline(MATCH, flow=True, watched=True) as recording:
            stop_inside(recording)
        self.assertEqual(recording.as_dict()["stats"]["incomplete"], 1)
        self.assertNotIn("duration_ns", recording.events[0])

    def test_cli(self):
        command = [sys.executable, "-m", "callwatch", "--watched"]
        process = subprocess.run(
            command + ["demo/app.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        report = json.loads(process.stdout)
        self.assertEqual(report["format"], "callwatch/timeline-1")
        self.assertTrue(report["events"])
        self.assertNotIn("inputs", report["events"][0])
        process = subprocess.run(
            command + ["--filter=python", "demo/app.py"],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0)
        self.assertEqual(json.loads(process.stdout)["stacks"]["filter"], "python")

    def test_export(self):
        from callwatch.trace import chrome_trace

        with WatchedTimeline(MATCH, flow=True, watched=True) as recording:
            leaf(1)
        data = chrome_trace(recording.as_dict())
        row = data["traceEvents"][0]
        self.assertEqual(row["dur"], recording.events[0]["duration_ns"] / 1000)
        self.assertGreaterEqual(row["ts"], 0)
        self.assertEqual(row["args"]["id"], 1)

    def test_json_chunks(self):
        from io import StringIO

        stream = StringIO()
        with WatchedTimeline(MATCH, stream=stream) as recording:
            for _ in range(1027):
                leaf(1)
        recording.finish()
        report = json.loads(stream.getvalue())
        self.assertEqual(len(report["events"]), 1027)
        self.assertEqual(report["events"][-1]["id"], 1027)
