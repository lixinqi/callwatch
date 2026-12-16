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
from callwatch.watched import Buffer, WatchedTimeline


@watch
def recurse(n):
    if n:
        recurse(n - 1)


@watch
def fail():
    raise ValueError("expected")


def unmarked():
    recurse(0)


class WatchedTests(unittest.TestCase):
    def test_backend_and_identity(self):
        self.assertIs(watch(recurse), recurse)
        with self.assertRaises(TypeError):
            watch(len)
        for native in (True, False):
            with WatchedTimeline(native=native, watched=True, flow=True) as t:
                unmarked()
                recurse(1)
            data = t.as_dict()
            if hasattr(sys, "monitoring"):
                self.assertEqual(
                    data["backend"], "local_c" if native and Buffer else "local_python"
                )
            self.assertEqual(data["scope"], "watched")
            self.assertEqual([e["parent_id"] for e in t.events], [None, None, 2])
            self.assertEqual(len(chrome_trace(data)["traceEvents"]), 3)
            parent, child = t.events[1:]
            self.assertEqual(
                parent["self_ns"] + child["duration_ns"], parent["duration_ns"]
            )
            self.assertGreaterEqual(parent["self_ns"], 0)
            self.assertGreaterEqual(parent["start_ns"], data["origin_ns"])
            self.assertTrue(parent["file"].endswith("test_watched.py"))

    def test_dynamic_methods(self):
        with WatchedTimeline() as t:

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
            [e["target"].split(":")[-1].split(".")[-1] for e in t.events],
            ["run", "recurse", "empty"],
        )

    def test_flow(self):
        with WatchedTimeline(flow=True) as t:
            recurse(4)
        d = t.as_dict()
        self.assertEqual(d["format"], "callwatch/flow-1")
        self.assertEqual(list(d["summary"].values()), [{"calls": 5}])
        self.assertNotIn("start_ns", d["events"][0])
        self.assertEqual([r["parent_id"] for r in d["events"]], [None, 1, 2, 3, 4])

    def test_flow_preorder_and_siblings(self):
        @watch
        def d():
            pass

        @watch
        def b():
            d()

        @watch
        def c():
            pass

        @watch
        def a():
            b()
            c()

        with WatchedTimeline(flow=True) as trace:
            a()
        report = trace.as_dict()
        self.assertEqual(report["features"], ["flow"])
        self.assertEqual(report["format"], "callwatch/flow-1")
        self.assertEqual(report["stacks"]["format"], "callwatch/1")
        rows = report["events"]
        self.assertEqual([e["target"].split(".")[-1] for e in rows], list("abdc"))
        self.assertEqual([e["ordinal"] for e in rows], [1, 2, 3, 4])
        self.assertEqual(
            [e["parent_id"] for e in rows],
            [None, rows[0]["id"], rows[1]["id"], rows[0]["id"]],
        )
        self.assertTrue(all("start_ns" not in e for e in rows))

    def test_limit_and_overflow(self):
        for native in (True, False):
            with WatchedTimeline(max_hits=2, native=native) as t:
                recurse(3)
                recurse(1)
            self.assertEqual(t.suppressed, 4)
            self.assertEqual(t.as_dict()["stats"]["incomplete"], 0)
            with WatchedTimeline(
                max_user_code_stack_length=1, native=native, flow=True
            ) as t:
                recurse(2)
                recurse(0)
            self.assertEqual(t.suppressed, 2)
            self.assertEqual([r["parent_id"] for r in t.events], [None, None])
            with WatchedTimeline(native=native, watched=True, flow=True) as t:
                for _ in range(1025):
                    recurse(1)
            self.assertEqual(len(t.events), 2050)
            self.assertEqual(t.events[-1]["parent_id"], 2049)

    def test_thread_exception_and_resume(self):
        @watch
        def gen():
            try:
                yield 1
            except ValueError:
                yield 2

        for native in (True, False):
            with WatchedTimeline(native=native, watched=True, flow=True) as t:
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
            self.assertEqual(len({r["thread_id"] for r in t.events}), 2)
            self.assertEqual(t.as_dict()["stats"]["incomplete"], 0)
            self.assertFalse(t.errors)
            self.assertEqual(
                [r["parent_id"] for r in t.events],
                [None, 1, None, None, None, None, None],
            )

    def test_async(self):
        @watch
        async def f():
            await asyncio.sleep(0)

        with WatchedTimeline(flow=True) as t:
            asyncio.run(f())
        self.assertEqual([r["parent_id"] for r in t.events], [None, None])
        self.assertEqual(t.as_dict()["stats"]["incomplete"], 0)

    def test_inside_stop(self):
        @watch
        def stop(t):
            t.stop()

        with WatchedTimeline() as t:
            stop(t)
        self.assertEqual(t.as_dict()["stats"]["incomplete"], 1)
        with self.assertRaises(RuntimeError):
            t.start()

    def test_profile_fallback(self):
        prev = sys.getprofile()
        busy = patch.object(WatchedTimeline, "_claim_tool_id", side_effect=RuntimeError)
        with busy, WatchedTimeline() as t:
            recurse(1)
        self.assertEqual(t.backend, "profile")
        self.assertIs(prev, sys.getprofile())
        self.assertEqual(len(t.events), 2)
        self.assertEqual(t.stacks.filter_name, "python")
        self.assertEqual(
            sum(h.count for h in t.stacks.hits if h.target.endswith(":recurse")), 2
        )

    @unittest.skipUnless(hasattr(sys, "monitoring"), "monitoring only")
    def test_release(self):
        mon = sys.monitoring
        with WatchedTimeline() as a:
            tool = a._tool_id
            with WatchedTimeline() as b:
                recurse(0)
            recurse(1)
        self.assertIsNone(mon.get_tool(tool))
        self.assertEqual([len(a.events), len(b.events)], [3, 1])
        self.assertEqual(
            [
                sum(h.count for h in r.stacks.hits if h.target.endswith(":recurse"))
                for r in (a, b)
            ],
            [3, 1],
        )
        mon.use_tool_id(tool, "test")
        try:
            self.assertFalse(mon.get_local_events(tool, recurse.__code__))
            self.assertFalse(mon.get_events(tool))
        finally:
            mon.free_tool_id(tool)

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
                p = run(flag, "--strict")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(
                    [e["target"] for e in json.loads(p.stdout)["events"]],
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
                p = subprocess.run(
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
                return json.loads(p.stdout)

            src = "def inner(): return 1\ndef outer(): return inner()\nouter()\n"
            for options in ([], ["--filter=python"]):
                report = capture(src, *options)
                self.assertEqual(report["scope"], "all")
                self.assertEqual(
                    [e["target"] for e in report["events"]],
                    ["__main__:<module>", "__main__:outer", "__main__:inner"],
                )
                self.assertEqual(
                    [e["parent_id"] for e in report["events"]], [None, 1, 2]
                )
                self.assertEqual(report["stats"]["errors"], {})
                # Exceed the limit before registering a function. Provisional
                # entries and their active frames must not leak into the report.
                late = src + "from callwatch import watch\nwatch(inner)\nouter()\n"
                report = capture(late, "--max-hits=1", *options)
                self.assertEqual(report["scope"], "watched")
                self.assertEqual(report["stats"]["suppressed"], 0)
                self.assertEqual(
                    [e["target"] for e in report["events"]], ["__main__:inner"]
                )
                self.assertIsNone(report["events"][0]["parent_id"])
                report = capture(late, "--all", *options)
                self.assertEqual(report["scope"], "all")
                self.assertEqual(
                    sum(e["target"] == "__main__:inner" for e in report["events"]), 2
                )
            report = capture(
                src + "from callwatch import watch\nwatch(outer)\nouter()\n",
                "--metadata",
            )
            self.assertEqual(len(report["events"]), 1)
            self.assertEqual(report["events"][0]["output"], {"type": "int"})

    def test_global_recording_retains_dynamic_code(self):
        def run():
            for _ in range(5):
                exec("def fresh(): return 7\nfresh()", {"__name__": "dynamic"})  # noqa: S102

        with WatchedTimeline(full=True) as t:
            run()
        self.assertFalse(t.errors)
        self.assertEqual(sum(e["target"] == "dynamic:fresh" for e in t.events), 5)
        self.assertEqual(t.as_dict()["stats"]["incomplete"], 0)

    def test_global_selection_does_not_capture_callwatch(self):
        with WatchedTimeline(full=True, flow=True) as t:
            unmarked()
        self.assertEqual([e["parent_id"] for e in t.events], [None, 1])
        self.assertEqual(t.as_dict()["scope"], "all")
