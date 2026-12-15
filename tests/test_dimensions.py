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


class DimensionTests(unittest.TestCase):
    def test_no_clocks_without_duration(self):
        def probe():
            return 42

        guard = patch(
            "callwatch.watched.monotonic_ns", side_effect=AssertionError("clock")
        )
        with guard, WatchedTimeline(
            full=True, native=False, metadata=True, sequence=True
        ) as trace:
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
                        continue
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
