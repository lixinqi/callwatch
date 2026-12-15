import json
import unittest
from pathlib import Path

from callwatch.matcher import DirectoryMatcher
from callwatch.watched import WatchedTimeline

try:
    import torch
except ImportError:
    torch = None

MATCH = DirectoryMatcher([str(Path(__file__).parent)])


@unittest.skipIf(torch is None, "requires torch")
class TorchTests(unittest.TestCase):
    def test_module_and_flops(self):
        from callwatch.pytorch import TorchPlugin

        class Model(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.q = torch.nn.Linear(8, 8)
                self.k = torch.nn.Linear(8, 8, bias=False)

            def forward(self, x):
                q = self.q(x)
                k = self.k(x)
                return torch.nn.functional.scaled_dot_product_attention(q, k, k)

        model = Model().eval()
        x = torch.randn(1, 2, 3, 8)
        with torch.no_grad():
            ref = model(x)
            with WatchedTimeline(
                MATCH, metadata=True, plugins=[TorchPlugin(operators=True)]
            ) as t:
                result = model(x)
        self.assertTrue(torch.equal(result, ref))
        self.assertEqual(t.errors, {})
        self.assertEqual(
            [e["module_paths"] for e in t.events], [["<root>"], ["q"], ["k"]]
        )
        self.assertEqual(t.events[1]["parent_id"], 1)
        self.assertEqual(t.events[0]["inputs"]["x"]["stride"], list(x.stride()))
        self.assertEqual(t.events[0]["output"]["shape"], list(result.shape))
        self.assertEqual(
            [
                op["workload"]["logical_flops"]
                for e in t.events
                for op in e["operators"]
            ],
            [4 * 2 * 3 * 3 * 8, 2 * 6 * 8 * 8, 2 * 6 * 8 * 8],
        )
        json.dumps(t.as_dict())

    def test_alias_and_meta(self):
        from callwatch.pytorch import TorchPlugin

        class Model(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.a = self.b = torch.nn.Identity()

            def forward(self, x):
                return self.a(x)

        x = torch.empty(2, 3, device="meta").T
        m = Model()
        with WatchedTimeline(MATCH, metadata=True, plugins=[TorchPlugin(m)]) as t:
            out = m(x)
        self.assertIs(out, x)
        self.assertEqual(t.events[-1]["module_paths"], ["a", "b"])
        self.assertEqual(t.events[-1]["output"]["device"], "meta")
        self.assertEqual(t.events[-1]["output"]["logical_bytes"], 24)

    def test_masked(self):
        from callwatch.pytorch import TorchPlugin

        def masked(t):
            return torch.nn.functional.scaled_dot_product_attention(
                query=t, key=t, value=t, is_causal=True
            )

        x = torch.rand(1, 1, 8, 4)
        with WatchedTimeline(MATCH, plugins=[TorchPlugin(operators=True)]) as t:
            masked(x)
        w = t.events[0]["operators"][0]["workload"]
        self.assertIsNone(w["logical_flops"])
        self.assertEqual(w["dense_flops"], 1024)

    def test_worker_operators(self):
        import threading

        from callwatch.pytorch import TorchPlugin

        def worker():
            return torch.mm(x, x)

        x = torch.rand(4, 4)
        with WatchedTimeline(MATCH, plugins=[TorchPlugin(operators=True)]) as t:
            thread = threading.Thread(target=worker)
            thread.start()
            thread.join()
        self.assertFalse(t.errors)
        self.assertEqual(t.events[0]["operators"][0]["workload"]["logical_flops"], 128)

    def test_independent_flags_on_marked_targets(self):
        import subprocess
        import sys
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.py"
            path.write_text(
                "from callwatch import watch\nimport torch\n"
                "class Layer(torch.nn.Module):\n"
                "    @watch\n    def forward(self, x): return torch.mm(x,x)\n"
                "Layer()(torch.ones(2,2))\n"
            )
            for flags in (["--operators"], ["--pytorch"], ["--pytorch", "--operators"]):
                proc = subprocess.run(
                    [sys.executable, "-m", "callwatch", "--watched", *flags, str(path)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                report = json.loads(proc.stdout)
                self.assertFalse(report["stats"]["errors"])
                self.assertEqual(len(report["events"]), 1)
                row = report["events"][0]
                self.assertEqual("module_paths" in row, "--pytorch" in flags)
                self.assertEqual("inputs" in row, "--pytorch" in flags)
                self.assertEqual("operators" in row, "--operators" in flags)
                if "--operators" in flags:
                    self.assertEqual(
                        row["operators"][0]["workload"]["logical_flops"], 16
                    )
                if "--pytorch" in flags:
                    self.assertEqual(row["inputs"]["x"]["shape"], [2, 2])
