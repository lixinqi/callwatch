import asyncio
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from callwatch import watch
from callwatch.trace import chrome_trace
from callwatch.watched import EventBuffer, WatchedTimeline


@watch
def recurse(n):
    if n:
        recurse(n - 1)


@watch
def fail():
    raise ValueError("expected")


def unmarked():
    recurse(0)


class FunctionSelectionTests(unittest.TestCase):
    def test_backend_and_identity(self):
        self.assertIs(watch(recurse), recurse)
        with self.assertRaises(TypeError):
            watch(len)
        for native in (True, False):
            with WatchedTimeline(native=native, watched=True, flow=True) as recording:
                unmarked()
                recurse(1)
            data = recording.as_dict()
            if hasattr(sys, "monitoring"):
                self.assertEqual(
                    data["backend"],
                    "local_c" if native and EventBuffer else "local_python",
                )
            self.assertEqual(data["scope"], "watched")
            self.assertEqual(
                [event["parent_id"] for event in recording.events], [None, None, 2]
            )
            self.assertEqual(len(chrome_trace(data)["traceEvents"]), 3)
            parent, child = recording.events[1:]
            self.assertEqual(
                parent["self_ns"] + child["duration_ns"], parent["duration_ns"]
            )
            self.assertGreaterEqual(parent["self_ns"], 0)
            self.assertGreaterEqual(parent["start_ns"], data["origin_ns"])
            self.assertEqual(Path(parent["file"]).resolve(), Path(__file__).resolve())

    def test_dynamic_methods(self):
        with WatchedTimeline() as recording:

            class Example:
                @watch
                @classmethod
                def run(cls):
                    unmarked()

                @staticmethod
                @watch
                def empty():
                    pass

            Example.run()
            Example.empty()
        self.assertEqual(
            [
                event["target"].split(":")[-1].split(".")[-1]
                for event in recording.events
            ],
            ["run", "recurse", "empty"],
        )

    def test_flow(self):
        with WatchedTimeline(flow=True) as recording:
            recurse(4)
        report = recording.as_dict()
        self.assertEqual(report["format"], "callwatch/flow-1")
        self.assertEqual(list(report["summary"].values()), [{"calls": 5}])
        self.assertNotIn("start_ns", report["events"][0])
        self.assertEqual(
            [event["parent_id"] for event in report["events"]], [None, 1, 2, 3, 4]
        )

    def test_flow_preorder_and_siblings(self):
        @watch
        def parse_items():
            pass

        @watch
        def load_order():
            parse_items()

        @watch
        def confirm_order():
            pass

        @watch
        def checkout():
            load_order()
            confirm_order()

        with WatchedTimeline(flow=True) as trace:
            checkout()
        report = trace.as_dict()
        self.assertEqual(report["features"], ["flow"])
        self.assertEqual(report["format"], "callwatch/flow-1")
        self.assertEqual(report["stacks"]["format"], "callwatch/1")
        rows = report["events"]
        self.assertEqual(
            [event["target"].split(".")[-1] for event in rows],
            ["checkout", "load_order", "parse_items", "confirm_order"],
        )
        self.assertEqual([event["ordinal"] for event in rows], [1, 2, 3, 4])
        self.assertEqual(
            [event["parent_id"] for event in rows],
            [None, rows[0]["id"], rows[1]["id"], rows[0]["id"]],
        )
        self.assertTrue(all("start_ns" not in event for event in rows))

    def test_limit_and_overflow(self):
        for native in (True, False):
            with WatchedTimeline(max_hits=2, native=native) as recording:
                recurse(3)
                recurse(1)
            self.assertEqual(recording.suppressed, 4)
            self.assertEqual(recording.as_dict()["stats"]["incomplete"], 0)
            with WatchedTimeline(
                max_user_code_stack_length=1, native=native, flow=True
            ) as recording:
                recurse(2)
                recurse(0)
            self.assertEqual(recording.suppressed, 2)
            self.assertEqual(
                [recorder["parent_id"] for recorder in recording.events], [None, None]
            )
            with WatchedTimeline(native=native, watched=True, flow=True) as recording:
                for _ in range(1025):
                    recurse(1)
            self.assertEqual(len(recording.events), 2050)
            self.assertEqual(recording.events[-1]["parent_id"], 2049)

    def test_thread_exception_and_resume(self):
        @watch
        def gen():
            try:
                yield 1
            except ValueError:
                yield 2

        for native in (True, False):
            with WatchedTimeline(native=native, watched=True, flow=True) as recording:
                thread = threading.Thread(target=recurse, args=(1,))
                thread.start()
                thread.join()
                with self.assertRaises(ValueError):
                    fail()
                it = gen()
                next(it)
                it.throw(ValueError)
                it.close()
                recurse(0)
            self.assertEqual(
                len({recorder["thread_id"] for recorder in recording.events}), 2
            )
            self.assertEqual(recording.as_dict()["stats"]["incomplete"], 0)
            self.assertFalse(recording.errors)
            self.assertEqual(
                [recorder["parent_id"] for recorder in recording.events],
                [None, 1, None, None, None, None, None],
            )

    def test_async(self):
        @watch
        async def f():
            await asyncio.sleep(0)

        with WatchedTimeline(flow=True) as recording:
            asyncio.run(f())
        self.assertEqual(
            [recorder["parent_id"] for recorder in recording.events], [None, None]
        )
        self.assertEqual(recording.as_dict()["stats"]["incomplete"], 0)

    def test_inside_stop(self):
        @watch
        def stop(recording):
            recording.stop()

        with WatchedTimeline() as recording:
            stop(recording)
        self.assertEqual(recording.as_dict()["stats"]["incomplete"], 1)
        with self.assertRaises(RuntimeError):
            recording.start()

    def test_profile_fallback(self):
        prev = sys.getprofile()
        busy = patch.object(WatchedTimeline, "_claim_tool_id", side_effect=RuntimeError)
        with busy, WatchedTimeline() as recording:
            recurse(1)
        self.assertEqual(recording.backend, "profile")
        self.assertIs(prev, sys.getprofile())
        self.assertEqual(len(recording.events), 2)
        self.assertEqual(recording.stacks.filter_name, "python")
        self.assertEqual(
            sum(
                hit.count
                for hit in recording.stacks.hits
                if hit.target.endswith(":recurse")
            ),
            2,
        )

    @unittest.skipUnless(hasattr(sys, "monitoring"), "monitoring only")
    def test_release(self):
        monitoring = sys.monitoring
        with WatchedTimeline() as outer_recording:
            tool_id = outer_recording._tool_id
            with WatchedTimeline() as inner_recording:
                recurse(0)
            recurse(1)
        self.assertIsNone(monitoring.get_tool(tool_id))
        self.assertEqual(
            [len(outer_recording.events), len(inner_recording.events)], [3, 1]
        )
        self.assertEqual(
            [
                sum(
                    hit.count
                    for hit in recorder.stacks.hits
                    if hit.target.endswith(":recurse")
                )
                for recorder in (outer_recording, inner_recording)
            ],
            [3, 1],
        )
        monitoring.use_tool_id(tool_id, "test")
        try:
            self.assertFalse(monitoring.get_local_events(tool_id, recurse.__code__))
            self.assertFalse(monitoring.get_events(tool_id))
        finally:
            monitoring.free_tool_id(tool_id)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.py"
            path.write_text(
                "from callwatch import watch\n@watch\ndef abc(): pass\nabc()\n"
            )

            def run(*flags):
                return subprocess.run(
                    [sys.executable, "-m", "callwatch", *flags, str(path)],
                    check=False,
                    capture_output=True,
                    text=True,
                )

            for flag in ("--watched", "--flow"):
                process = run(flag, "--strict")
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(
                    [event["target"] for event in json.loads(process.stdout)["events"]],
                    ["__main__:abc"],
                )
            report = json.loads(run("--watched", "--source").stdout)
            self.assertTrue(report["stacks"]["hits"][-1]["frames"][-1]["source"])
            path.write_text("from callwatch import watch\n@watch\ndef unused(): pass\n")
            self.assertEqual(run("--watched", "--strict").returncode, 3)

    def test_cli_automatic_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "main.py"

            def capture(code, *flags):
                path.write_text(code)
                process = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "callwatch",
                        "--watched",
                        "--flow",
                        *flags,
                        str(path),
                    ],
                    text=True,
                    capture_output=True,
                    check=True,
                )
                return json.loads(process.stdout)

            source = "def inner(): return 1\ndef outer(): return inner()\nouter()\n"
            for options in ([], ["--filter=python"]):
                report = capture(source, *options)
                self.assertEqual(report["scope"], "all")
                self.assertEqual(
                    [event["target"] for event in report["events"]],
                    ["__main__:<module>", "__main__:outer", "__main__:inner"],
                )
                self.assertEqual(
                    [event["parent_id"] for event in report["events"]], [None, 1, 2]
                )
                self.assertEqual(report["stats"]["errors"], {})
                # Exceed the limit before registering a function. Provisional
                # entries and their active frames must not leak into the report.
                late = source + "from callwatch import watch\nwatch(inner)\nouter()\n"
                report = capture(late, "--max-hits=1", *options)
                self.assertEqual(report["scope"], "watched")
                self.assertEqual(report["stats"]["suppressed"], 0)
                self.assertEqual(
                    [event["target"] for event in report["events"]], ["__main__:inner"]
                )
                self.assertIsNone(report["events"][0]["parent_id"])
                report = capture(late, "--all", *options)
                self.assertEqual(report["scope"], "all")
                self.assertEqual(
                    sum(
                        event["target"] == "__main__:inner"
                        for event in report["events"]
                    ),
                    2,
                )
            report = capture(
                source + "from callwatch import watch\nwatch(outer)\nouter()\n",
                "--metadata",
            )
            self.assertEqual(len(report["events"]), 1)
            self.assertEqual(report["events"][0]["output"], {"type": "int"})

    def test_global_recording_retains_dynamic_code(self):
        def run():
            for _ in range(5):
                exec("def fresh(): return 7\nfresh()", {"__name__": "dynamic"})  # noqa: S102

        with WatchedTimeline(full=True) as recording:
            run()
        self.assertFalse(recording.errors)
        self.assertEqual(
            sum(event["target"] == "dynamic:fresh" for event in recording.events), 5
        )
        self.assertEqual(recording.as_dict()["stats"]["incomplete"], 0)

    def test_global_selection_does_not_capture_callwatch(self):
        with WatchedTimeline(full=True, flow=True) as recording:
            unmarked()
        self.assertEqual([event["parent_id"] for event in recording.events], [None, 1])
        self.assertEqual(recording.as_dict()["scope"], "all")
