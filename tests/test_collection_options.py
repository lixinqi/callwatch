"""Exercise the CLI parser, runtime, output and field ownership together."""

import itertools
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from callwatch.cli import main
from callwatch.trace import chrome_trace
from callwatch.watched import WatchedTimeline

FEATURE_NAMES = ("flow", "watched", "metadata")


def check_stacks(test, before, after):
    # calls also includes rejected frames (imports, installed plugins, etc.).
    # Compare every retained stack including paths, locations and counts.
    test.assertEqual(set(before), set(after))
    for key in ("filter", "scope", "allowed_dirs", "format", "hits"):
        test.assertEqual(before[key], after[key], key)
    for key in ("hits", "unique", "suppressed"):
        test.assertEqual(before["stats"][key], after["stats"][key], key)


class CollectionOptionTests(unittest.TestCase):
    def test_no_clocks_without_duration(self):
        def probe():
            return 42

        guard = patch(
            "callwatch.watched.monotonic_ns", side_effect=AssertionError("clock")
        )
        with (
            guard,
            WatchedTimeline(full=True, native=False, metadata=True, flow=True) as trace,
        ):
            probe()
        self.assertNotIn("clock", trace.as_dict())
        self.assertFalse(trace.errors)

    def test_all_cli_combinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo = Path(tmp) / "demo.py"
            out = Path(tmp) / "out.json"
            demo.write_text(
                "from callwatch import watch\n"
                "class Parser:\n"
                "    @watch\n"
                "    def parse(self, x, label): return x.split(',')\n"
                "Parser().parse('one,two', 'not-in-report')\n"
            )
            for bits in itertools.product((False, True), repeat=len(FEATURE_NAMES)):
                enabled = [k for k, v in zip(FEATURE_NAMES, bits) if v]
                with self.subTest(enabled=enabled):
                    args = ["--" + k for k in reversed(enabled)]
                    self.assertEqual(
                        main([*args, "-f", "json", "-o", str(out), str(demo)]), 0
                    )
                    data = json.loads(out.read_text())
                    if not enabled:
                        self.assertEqual(data["format"], "callwatch/1")
                        self.assertTrue(data["hits"])
                        baseline = data
                        continue
                    check_stacks(self, baseline, data["stacks"])
                    self.assertEqual(data["features"], enabled)
                    if "watched" in enabled:
                        expected_format = "callwatch/timeline-1"
                    elif "flow" in enabled:
                        expected_format = "callwatch/flow-1"
                    else:
                        expected_format = "callwatch/events-1"
                    self.assertEqual(data["format"], expected_format)
                    self.assertEqual(data["stats"]["errors"], {})
                    self.assertEqual(data["stats"]["incomplete"], 0)
                    self.assertEqual(len(data["events"]), 1)
                    row = data["events"][0]
                    self.assertNotIn("not-in-report", out.read_text())
                    self.assertEqual("clock" in data, "watched" in enabled)
                    self.assertEqual("origin_ns" in data, "watched" in enabled)
                    for mode, fields in (
                        ("flow", ["ordinal", "parent_id"]),
                        ("watched", ["start_ns", "end_ns", "duration_ns", "self_ns"]),
                        ("metadata", ["inputs", "output", "caller_line"]),
                    ):
                        for key in fields:
                            self.assertEqual(key in row, mode in enabled, key)
                    if "watched" in enabled:
                        self.assertEqual(row["duration_ns"], row["self_ns"])
                        self.assertEqual(len(chrome_trace(data)["traceEvents"]), 1)
                    else:
                        self.assertNotIn("duration_ns", data["summary"][row["target"]])
                        with self.assertRaises(ValueError):
                            chrome_trace(data)
                    if "metadata" in enabled:
                        self.assertEqual(
                            row["inputs"]["x"], {"type": "str", "length": 7}
                        )
                        self.assertEqual(row["output"]["length"], 2)
                        self.assertNotIn("one,two", out.read_text())

    def test_without_site_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo = Path(tmp) / "demo.py"
            demo.write_text("def parse(s): return s.split(',')\nparse('a,b')\n")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    "-m",
                    "callwatch",
                    *(f"--{k}" for k in FEATURE_NAMES),
                    str(demo),
                ],
                text=True,
                capture_output=True,
                check=True,
            )
            report = json.loads(proc.stdout)
            self.assertEqual(report["features"], list(FEATURE_NAMES))
            self.assertEqual(report["stacks"]["format"], "callwatch/1")
            self.assertEqual(report["events"][-1]["output"]["length"], 2)


class StackCompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.script = Path(tmp.name) / "app.py"
        self.script.write_text(
            "from callwatch import watch\n"
            "def leaf(): return 1\n"
            "def middle():\n"
            "    leaf()\n"
            "    leaf()\n"
            "def outer():\n"
            "    for _ in range(4): middle()\n"
            "def before(): pass\n"
            "before()\n"
            "watch(outer)\n"
            "watch(leaf)\n"
            "outer()\n"
        )

    def capture(self, *args):
        output = subprocess.check_output(
            [sys.executable, "-m", "callwatch", "-f", "json", *args, str(self.script)]
        )
        return json.loads(output)

    def test_unmarked_bridge_and_two_sites(self):
        for backend in ("auto", "python"):
            flags = ["--source", "--filter", backend]
            expected = self.capture(*flags)
            report = self.capture("--flow", *flags)
            check_stacks(self, expected, report["stacks"])
            self.assertEqual(report["scope"], "watched")
            self.assertEqual(report["stacks"]["scope"], "user-code")
            self.assertEqual(
                [x["parent_id"] for x in report["events"]], [None] + [1] * 8
            )
            hits = report["stacks"]["hits"]
            self.assertTrue(any(h["target"].endswith(":before") for h in hits))
            leaves = [h for h in hits if h["target"].endswith(":leaf")]
            self.assertEqual([h["count"] for h in leaves], [4, 4])
            self.assertEqual([h["frames"][-2]["line"] for h in leaves], [4, 5])
            for hit in leaves:
                self.assertEqual(hit["frames"][-2]["function"], "middle")
                self.assertIn("leaf()", hit["frames"][-2]["source"])

    def test_stack_controls(self):
        for opts in [
            ["--no-dedupe", "--source"],
            ["--max-hits", "2"],
            ["--max-user-code-stack-length", "3"],
            ["--allowed-dirs", str(self.script.parent)],
        ]:
            with self.subTest(opts=opts):
                check_stacks(
                    self,
                    self.capture(*opts),
                    self.capture("--watched", *opts)["stacks"],
                )

    def test_full_and_native_filters(self):
        from callwatch.cli import _native_capabilities

        caps = _native_capabilities() or {}
        self.script.write_text("def f(): pass\nfor _ in range(3): f()\n")
        for name in ["python", "auto", "c_native", "c_portable"]:
            if name.startswith("c_") and (
                not caps.get(name) or not hasattr(sys, "monitoring")
            ):
                continue
            flags = ["--all", "--filter", name]
            with self.subTest(name=name):
                check_stacks(
                    self,
                    self.capture(*flags),
                    self.capture("--metadata", *flags)["stacks"],
                )

    def test_human_formats(self):
        for fmt in ("text", "oneline"):
            result = subprocess.check_output(
                [
                    sys.executable,
                    "-m",
                    "callwatch",
                    "--flow",
                    "-f",
                    fmt,
                    str(self.script),
                ],
                text=True,
            )
            lines = result.strip().splitlines()
            self.assertIn("__main__:middle", "\n".join(lines[:-1]))
            self.assertEqual(json.loads(lines[-1])["features"], ["flow"])
