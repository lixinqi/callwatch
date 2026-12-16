import gc
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import weakref
from contextlib import contextmanager
from pathlib import Path
from types import FunctionType
from unittest.mock import patch

from callwatch import clear_watched, unwatch, watch
from callwatch.events import EventBuffer, EventRecorder, Plugin, _PythonEventBuffer
from callwatch.recorder import Recorder


def succeed():
    return None


def fail():
    raise ValueError("not part of the report")


class EventLifecycleTests(unittest.TestCase):
    def test_explicit_targets_are_isolated(self):
        watch(fail)
        self.addCleanup(unwatch, fail)
        with EventRecorder(targets=[succeed]) as recording:
            with self.assertRaises(ValueError):
                fail()
            succeed()
        self.assertNotIsInstance(recording, Recorder)
        self.assertEqual(
            [event["target"] for event in recording.events], [f"{__name__}:succeed"]
        )
        with EventRecorder(targets=[]) as empty:
            succeed()
        self.assertEqual(empty.events, [])
        with self.assertRaises(ValueError):
            EventRecorder(full=True, targets=[])

    def test_global_markers_can_be_removed(self):
        # Keep marks from other test modules intact.
        with patch("callwatch.events._marked_functions", {}):
            watch(succeed)
            self.assertTrue(unwatch(succeed))
            self.assertFalse(unwatch(succeed))
            watch(succeed)
            clear_watched()
            with EventRecorder(flow=True) as recording:
                succeed()
            self.assertEqual(recording.scope, "all")

    def test_missing_module_name(self):
        for module in ("", None):
            namespace = {"__name__": module}

            def bare():
                pass

            namespace["bare"] = FunctionType(bare.__code__, namespace)
            namespace["bare"].__qualname__ = "bare"
            for options in ({"targets": [namespace["bare"]]}, {"full": True}):
                with EventRecorder(**options) as recording:
                    namespace["bare"]()
                self.assertNotIn(":", recording.events[0]["target"])
                self.assertTrue(recording.events[0]["target"].endswith("bare"))

    def test_event_limits(self):
        for buffer_type in (_PythonEventBuffer, EventBuffer):
            if buffer_type is None:
                continue
            for limit, depth in [(-1, 1), (0, 0), (1, -2)]:
                with self.assertRaises(ValueError):
                    buffer_type(limit, depth, False)
        for native in (True, False):
            with self.assertRaises(ValueError):
                EventRecorder(native=native, max_user_code_stack_length=0)

    def test_incomplete_is_explicit(self):
        def stop_inside():
            recording.stop()

        for duration in (True, False):
            with EventRecorder(
                targets=[stop_inside], duration=duration, flow=True
            ) as recording:
                stop_inside()
            self.assertTrue(recording.events[0]["incomplete"])
            self.assertEqual(recording.as_dict()["summary"], {})

    @unittest.skipUnless(
        hasattr(sys, "monitoring") and not os.getenv("CALLWATCH_PROFILE"),
        "requires PY_UNWIND",
    )
    def test_unwind_is_distinct_from_returning_none(self):
        for native in (True, False):
            with EventRecorder(
                targets=[fail, succeed], metadata=True, native=native
            ) as recording:
                with self.assertRaises(ValueError):
                    fail()
                succeed()
            error, normal = recording.events
            self.assertEqual(error["exception_type"], "ValueError")
            self.assertNotIn("output", error)
            self.assertEqual(normal["output"], {"type": "NoneType"})
            self.assertNotIn("exception_type", normal)

    def test_mismatch_does_not_mutate_open_event(self):
        class MarkReturn(Plugin):
            def on_return(self, result, event):
                event["returned"] = True

        for buffer_type in (_PythonEventBuffer, EventBuffer):
            if buffer_type is None:
                continue
            frame = sys._getframe()
            recording = EventRecorder(
                targets=[self.test_mismatch_does_not_mutate_open_event],
                metadata=True,
                plugins=[MarkReturn()],
            )
            recording._event_buffer = buffer_type(0, -1, False)
            recording._event_buffer.begin(succeed.__code__)
            recording._extra_fields[1] = {}
            recording._record_result(frame, None, None)
            self.assertEqual(recording._extra_fields[1], {})
            self.assertTrue(recording._event_buffer.stats()[1])

    def test_plugin_exit_failure_still_decodes_and_cleans_up(self):
        class BrokenExit(Plugin):
            @contextmanager
            def recording(self, timeline):
                yield
                raise RuntimeError("cleanup failed")

        with (
            self.assertRaisesRegex(RuntimeError, "cleanup failed"),
            EventRecorder(targets=[succeed], plugins=[BrokenExit()]) as recording,
        ):
            succeed()
        self.assertEqual(len(recording.events), 1)
        self.assertIsNone(recording._event_buffer)
        self.assertFalse(recording._functions_by_code_id)

    @unittest.skipUnless(
        hasattr(sys, "monitoring") and not os.getenv("CALLWATCH_PROFILE"),
        "monitoring only",
    )
    def test_failure_after_buffer_install_releases_probe(self):
        recording = EventRecorder(full=True)
        ref = weakref.ref(recording)
        with (
            patch.object(Recorder, "start", side_effect=RuntimeError("failed")),
            self.assertRaisesRegex(RuntimeError, "failed"),
        ):
            recording.start()
        self.assertIsNone(recording._event_buffer)
        self.assertIsNone(sys.monitoring.get_tool(recording._tool_id))
        del recording
        gc.collect()
        self.assertIsNone(ref())

    def test_abandoned_window_releases_callbacks(self):
        previous = sys.getprofile()
        recording = EventRecorder(full=True)
        ref = weakref.ref(recording)
        recording.start()
        tool_id = recording._tool_id
        del recording
        gc.collect()
        self.assertIsNone(ref())
        self.assertIs(previous, sys.getprofile())
        if tool_id is not None:
            self.assertIsNone(sys.monitoring.get_tool(tool_id))

    @unittest.skipUnless(EventBuffer, "native buffer not built")
    def test_native_buffer_participates_in_gc(self):
        class Selector:
            def accepts(self, code):
                return True

        selector = Selector()
        ref = weakref.ref(selector)
        selector.buffer = EventBuffer(0, -1, False, selector.accepts)
        self.assertTrue(gc.is_tracked(selector.buffer))
        del selector
        gc.collect()
        self.assertIsNone(ref())

    def test_profile_override(self):
        with (
            patch.dict(os.environ, CALLWATCH_PROFILE="1"),
            EventRecorder(targets=[succeed], flow=True) as recording,
        ):
            succeed()
        self.assertEqual(recording.backend, "profile")
        self.assertEqual(recording.stacks.filter_name, "python")
        self.assertEqual(len(recording.events), 1)

    def test_concurrent_markers_and_new_threads(self):
        def process():
            watch(succeed)
            succeed()

        with (
            patch("callwatch.events._marked_functions", {}),
            EventRecorder(flow=True, metadata=True) as recording,
        ):
            workers = [threading.Thread(target=process) for _ in range(32)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
        self.assertEqual(len(recording.events), 32)
        self.assertFalse(recording.errors)
        self.assertTrue(
            all(
                event["parent_id"] is None and "output" in event
                for event in recording.events
            )
        )


class LaunchTests(unittest.TestCase):
    def run_cli(self, directory, *args, profile=False):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        if profile:
            env["CALLWATCH_PROFILE"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "callwatch", "--flow", *args],
            env=env,
            cwd=directory,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )

    def test_module_budget_starts_at_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "orders"
            package.mkdir()
            (package / "__init__.py").write_text("def setup(): pass\nsetup()\n")
            (package / "__main__.py").write_text("def execute(): pass\nexecute()\n")
            process = self.run_cli(directory, "--max-hits", "2", "-m", "orders")
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(
                [event["target"] for event in json.loads(process.stdout)["events"]],
                ["__main__:<module>", "__main__:execute"],
            )

    def test_no_empty_report_on_syntax_error(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "invalid.py").write_text("def :\n")
            for args in [("invalid.py",), ("-m", "invalid")]:
                process = self.run_cli(directory, *args)
                self.assertEqual(process.returncode, 1)
                self.assertIn("SyntaxError", process.stderr)
                self.assertEqual(process.stdout, "")

    def test_banner_uses_effective_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "valid.py").write_text(
                "def execute(): pass\nexecute()\n"
            )
            process = self.run_cli(directory, "-f", "text", "valid.py", profile=True)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertIn("filter=python", process.stdout)
            self.assertIn("backend=profile", process.stdout)
            self.assertNotIn('{"format"', process.stdout)
