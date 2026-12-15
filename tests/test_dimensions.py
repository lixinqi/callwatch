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

try:
    import torch
except ImportError:
    torch = None

NAMES = ("sequence", "watched", "metadata", "pytorch", "operators")


def check_stacks(test, before, after):
    # calls also includes rejected frames (imports, installed plugins, etc.).
    # Compare every retained stack including paths, locations and counts.
    test.assertEqual(set(before), set(after))
    for key in ("filter", "scope", "allowed_dirs", "format", "hits"):
        test.assertEqual(before[key], after[key], key)
    for key in ("hits", "unique", "suppressed"):
        test.assertEqual(before["stats"][key], after["stats"][key], key)


class DimensionTests(unittest.TestCase):
    def test_no_clocks_without_duration(self):
        def probe():
            return 42

        guard = patch(
            "callwatch.watched.monotonic_ns", side_effect=AssertionError("clock")
        )
        with (
            guard,
            WatchedTimeline(
                full=True, native=False, metadata=True, sequence=True
            ) as trace,
        ):
            probe()
        self.assertNotIn("clock", trace.as_dict())
        self.assertFalse(trace.errors)

    def test_no_torch_for_python_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo = Path(tmp) / "demo.py"
            demo.write_text("import sys\nassert 'torch' not in sys.modules\n")
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "callwatch",
                    "--sequence",
                    "--watched",
                    "--metadata",
                    str(demo),
                ],
                capture_output=True,
                check=True,
            )

    @unittest.skipIf(torch is None, "requires torch")
    def test_all_cli_combinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo = Path(tmp) / "demo.py"
            out = Path(tmp) / "out.json"
            demo.write_text(
                "from callwatch import watch\nimport torch\n"
                "class M(torch.nn.Module):\n"
                "    @watch\n    def forward(self, x, label): return torch.mm(x, x)\n"
                "M()(torch.ones(2, 2), 'not-in-report')\n"
            )
            for bits in itertools.product((False, True), repeat=len(NAMES)):
                enabled = [k for k, v in zip(NAMES, bits) if v]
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
                    self.assertEqual(data["stats"]["errors"], {})
                    self.assertEqual(data["stats"]["incomplete"], 0)
                    self.assertEqual(len(data["events"]), 1)
                    row = data["events"][0]
                    self.assertNotIn("not-in-report", out.read_text())
                    self.assertEqual("clock" in data, "watched" in enabled)
                    self.assertEqual("origin_ns" in data, "watched" in enabled)
                    for mode, fields in (
                        ("sequence", ["ordinal", "parent_id"]),
                        ("watched", ["start_ns", "end_ns", "duration_ns", "self_ns"]),
                        ("metadata", ["inputs", "output", "caller_line"]),
                        ("pytorch", ["module_paths", "tensor_inputs", "tensor_output"]),
                        ("operators", ["operators"]),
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
                    if "pytorch" in enabled:
                        self.assertEqual(set(row["tensor_inputs"]), {"x"})
                        self.assertEqual(row["tensor_output"][0]["shape"], [2, 2])
                    if "metadata" in enabled:
                        self.assertEqual(row["inputs"]["x"], {"type": "Tensor"})
                    if "operators" in enabled:
                        (op,) = row["operators"]
                        self.assertNotIn("inputs", op)
                        self.assertEqual(op["workload"]["logical_flops"], 16)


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
            report = self.capture("--sequence", *flags)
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
                    "--sequence",
                    "-f",
                    fmt,
                    str(self.script),
                ],
                text=True,
            )
            lines = result.strip().splitlines()
            self.assertIn("__main__:middle", "\n".join(lines[:-1]))
            self.assertEqual(json.loads(lines[-1])["features"], ["sequence"])
