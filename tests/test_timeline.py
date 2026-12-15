import asyncio
import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

from callwatch.matcher import DirectoryMatcher
from callwatch.operators import attention, gemm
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


def sequence():
    yield 1
    yield 2


class Tests(unittest.TestCase):
    def test_nested_duration(self):
        with WatchedTimeline(MATCH, sequence=True, watched=True) as t:
            recurse(3)
            leaf(2)
        data = t.as_dict()
        self.assertEqual(data["stats"]["incomplete"], 0)
        self.assertEqual([x["parent_id"] for x in t.events], [None, 1, 2, 3, None])
        for e in t.events:
            self.assertEqual(e["end_ns"] - e["start_ns"], e["duration_ns"])
            children = sum(
                x["duration_ns"] for x in t.events if x["parent_id"] == e["id"]
            )
            self.assertEqual(e["self_ns"] + children, e["duration_ns"])
            self.assertGreaterEqual(e["self_ns"], 0)
        self.assertGreaterEqual(t.events[3]["duration_ns"], 2_000_000)
        self.assertEqual(data["summary"][t.events[0]["target"]]["calls"], 4)

    def test_thread_and_restore(self):
        prev = sys.getprofile()

        def observer(frame, event, arg):
            pass

        try:
            sys.setprofile(observer)
            with WatchedTimeline(MATCH, sequence=True, watched=True) as t:
                th = threading.Thread(target=recurse, args=(1,))
                th.start()
                leaf(1)
                th.join()
            self.assertIs(sys.getprofile(), observer)
            self.assertEqual(len({e["thread_id"] for e in t.events}), 2)
            by_id = {e["id"]: e for e in t.events}
            for e in t.events:
                if e["parent_id"]:
                    self.assertEqual(e["thread_id"], by_id[e["parent_id"]]["thread_id"])
            rec = Recorder(MATCH, fmt="json")
            rec.start()
            rec.stop()
            self.assertIs(sys.getprofile(), observer)
        finally:
            sys.setprofile(prev)

    def test_generators_and_exceptions(self):
        with WatchedTimeline(MATCH, sequence=True, watched=True) as t:
            with self.assertRaises(ValueError):
                fails()
            self.assertEqual(list(sequence()), [1, 2])
            leaf(9)
        self.assertTrue(all(e["parent_id"] is None for e in t.events))
        self.assertEqual(t.as_dict()["stats"]["incomplete"], 0)
        self.assertEqual(sum(e["target"].endswith("sequence") for e in t.events), 3)

    def test_coroutines(self):
        async def job():
            leaf(2)
            await asyncio.sleep(0.001)
            leaf(1)

        async def run():
            with WatchedTimeline(
                MATCH, metadata=True, sequence=True, watched=True
            ) as t:
                await asyncio.gather(job(), job())
            return t

        jobs = [e for e in asyncio.run(run()).events if e["target"].endswith("job")]
        self.assertEqual(len(jobs), 4)
        self.assertTrue(all(e["duration_ns"] >= 0 for e in jobs))
        self.assertEqual(len({e["task_id"] for e in jobs}), 2)
        self.assertTrue(all(e["caller_line"] for e in jobs))
        self.assertTrue(all(e["parent_id"] is None for e in jobs))

    def test_limit_and_depth(self):
        with WatchedTimeline(MATCH, max_hits=2) as t:
            recurse(4)
        self.assertEqual(len(t.events), 2)
        self.assertEqual(t.suppressed, 3)
        self.assertEqual(t.as_dict()["stats"]["incomplete"], 0)
        with WatchedTimeline(MATCH, max_user_code_stack_length=1) as t:
            recurse(2)
            leaf(1)
        self.assertEqual(len(t.events), 2)
        self.assertEqual(t.suppressed, 2)

    def test_plugins_and_safe_parameters(self):
        class Extension(Plugin):
            def on_call(self, frame, event):
                event["phase"] = "probe"

            def on_return(self, result, event):
                raise RuntimeError("plugin failed")

        a = []
        a.append(a)
        with WatchedTimeline(MATCH, metadata=True, plugins=[Extension()]) as t:
            self.assertEqual(leaf(2, a, label="secret-text", unused=1), 3)
        report = t.as_dict()
        self.assertNotIn("secret-text", json.dumps(report))
        self.assertEqual(t.events[0]["phase"], "probe")
        self.assertEqual(t.events[0]["inputs"]["label"]["length"], 11)
        self.assertEqual(t.events[0]["output"]["type"], "int")
        self.assertEqual(sum(t.errors.values()), 1)

    def test_open_event(self):
        def stop_inside(t):
            t.stop()

        with WatchedTimeline(MATCH, sequence=True, watched=True) as t:
            stop_inside(t)
        self.assertEqual(t.as_dict()["stats"]["incomplete"], 1)
        self.assertNotIn("duration_ns", t.events[0])

    def test_cli(self):
        cmd = [sys.executable, "-m", "callwatch", "--watched"]
        p = subprocess.run(
            cmd + ["demo/app.py"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        d = json.loads(p.stdout)
        self.assertEqual(d["format"], "callwatch/timeline-1")
        self.assertTrue(d["events"])
        self.assertNotIn("inputs", d["events"][0])
        p = subprocess.run(
            cmd + ["--filter=python", "demo/app.py"],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout)["stacks"]["filter"], "python")

    def test_flops(self):
        self.assertEqual(
            gemm((3, 1, 4, 5), (2, 5, 7))["logical_flops"], 2 * 6 * 4 * 5 * 7
        )
        self.assertEqual(gemm([2, 3], [7, 3], transpose_b=True)["logical_flops"], 84)
        with self.assertRaises(ValueError):
            gemm([2, 3], [4, 5])
        args = ([3, 32, 384, 128], [3, 8, 26, 128], [3, 8, 26, 128])
        self.assertEqual(attention(*args)["logical_flops"], 4 * 3 * 32 * 384 * 26 * 128)
        self.assertIsNone(attention(*args, causal=True)["logical_flops"])

    def test_export(self):
        from callwatch.trace import chrome_trace

        with WatchedTimeline(MATCH, sequence=True, watched=True) as t:
            leaf(1)
        data = chrome_trace(t.as_dict())
        row = data["traceEvents"][0]
        self.assertEqual(row["dur"], t.events[0]["duration_ns"] / 1000)
        self.assertGreaterEqual(row["ts"], 0)
        self.assertEqual(row["args"]["id"], 1)

    def test_json_chunks(self):
        from io import StringIO

        stream = StringIO()
        with WatchedTimeline(MATCH, stream=stream) as t:
            for _ in range(1027):
                leaf(1)
        t.finish()
        d = json.loads(stream.getvalue())
        self.assertEqual(len(d["events"]), 1027)
        self.assertEqual(d["events"][-1]["id"], 1027)
