"""First-hit input/output snapshots on every available stack filter."""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
import weakref
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from callwatch import _io
from callwatch.cli import _native_capabilities
from callwatch.matcher import DirectoryMatcher
from callwatch.recorder import Recorder

ROOT = Path(__file__).resolve().parents[1]
CAPS = _native_capabilities() or {}
BACKENDS = ["python"] + [name for name in ("c_portable", "c_native") if CAPS.get(name)]
if CAPS.get("c_portable") and hasattr(sys, "monitoring"):
    BACKENDS.append("profile")


class StackIOTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def capture(self, backend, source, *args, fmt="json"):
        tmp = self.tmp
        script = Path(tmp) / "target.py"
        script.write_text(textwrap.dedent(source), encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        if backend == "profile":
            backend = "c_portable"
            env["CALLWATCH_PROFILE"] = "1"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "callwatch",
                "--filter",
                backend,
                "--allowed-dirs",
                tmp,
                "-f",
                fmt,
                *args,
                str(script),
            ],
            cwd=tmp,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("internal error", result.stderr)
        return json.loads(result.stdout) if fmt == "json" else result.stdout

    def test_snapshot_once_per_function_with_unchanged_stacks(self):
        source = """
            def f(x, /, *rest, option, **kw):
                x.append(3)
                return x
            for i in range(3):
                f([i] * i, 2, option=True, key="hidden-value")
                f([i, i], option=False)
        """
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                plain = self.capture(backend, source)
                report = self.capture(backend, source, "--io")
                hits = [h for h in report["hits"] if h["target"] == "__main__:f"]
                self.assertEqual([h["count"] for h in hits], [3, 3])
                self.assertNotIn("hidden-value", json.dumps(report))
                self.assertEqual(hits[0]["io"]["inputs"]["x"]["length"], 0)
                self.assertEqual(hits[0]["io"]["output"]["length"], 1)
                self.assertEqual(hits[1]["io_ref"], hits[0]["index"])
                self.assertNotIn("io", hits[1])
                args = hits[0]["io"]["inputs"]
                self.assertEqual(args["rest"]["items"], [{"type": "int"}])
                self.assertEqual(args["option"], {"type": "bool"})
                self.assertEqual(args["kw"]["items"], [{"type": "str", "length": 12}])
                del hits[0]["io"], hits[1]["io_ref"]
                self.assertEqual(plain, report)

    def test_repeated_calls_are_not_described_even_without_dedupe(self):
        def leaf(value):
            return value

        for backend in BACKENDS:
            if backend == "profile":
                continue
            for dedupe in (True, False):
                with self.subTest(backend=backend, dedupe=dedupe):
                    recorder = Recorder(
                        DirectoryMatcher([str(ROOT / "tests")]),
                        fmt="json",
                        dedupe=dedupe,
                        io=True,
                        filter=backend,
                    )
                    with patch.object(_io, "describe", wraps=_io.describe) as describe:
                        recorder.start()
                        try:
                            for x in range(10):
                                leaf(x)
                                leaf("other call site")
                        finally:
                            recorder.stop()
                    self.assertEqual(describe.call_count, 2)
                    self.assertEqual(len(recorder.hits), 2 if dedupe else 20)
                    self.assertEqual(recorder.hits[0].io["output"], {"type": "int"})
                    for hit in recorder.hits[1:]:
                        self.assertIsNone(hit.io)
                        self.assertEqual(hit.io_ref, recorder.hits[0].index)

    def test_same_line_calls_keep_only_the_first_sample(self):
        source = """
            def visit(x):
                return x
            visit("first"), visit(2)
        """
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                report = self.capture(backend, source, "--io")
                hits = [h for h in report["hits"] if h["target"].endswith(":visit")]
                self.assertEqual([h["count"] for h in hits], [2])
                self.assertEqual(hits[0]["io"]["output"], {"type": "str", "length": 5})

    def test_reference_uses_final_index_after_same_line_merge(self):
        source = """
            def first(): pass
            def second(x): return x
            first(), first()
            second(1)
            second("later")
        """
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                hits = self.capture(backend, source, "--io")["hits"]
                self.assertEqual([h["count"] for h in hits], [1, 2, 1, 1])
                self.assertEqual(hits[-1]["io_ref"], hits[-2]["index"])
                self.assertEqual(hits[-2]["io"]["output"], {"type": "int"})

    def test_function_identity_across_instances_aliases_and_redefinition(self):
        source = """
            class Layer:
                def apply(self, x): return x
            alias = Layer().apply
            alias(1)
            Layer().apply("other")
            def f(x): return x
            f(1)
            def f(x): return x
            f("new")
        """
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                hits = self.capture(backend, source, "--io")["hits"]
                methods = [h for h in hits if h["target"].endswith("Layer.apply")]
                self.assertEqual(len(methods), 2)
                self.assertEqual(methods[1]["io_ref"], methods[0]["index"])
                functions = [h for h in hits if h["target"] == "__main__:f"]
                self.assertEqual(
                    [h["io"]["output"]["type"] for h in functions], ["int", "str"]
                )

    def test_completed_samples_release_arguments_and_results(self):
        class Payload:
            pass

        def project(value):
            return Payload()

        for backend in BACKENDS:
            if backend == "profile":
                continue
            with self.subTest(backend=backend):
                recorder = Recorder(
                    DirectoryMatcher([str(ROOT / "tests")]),
                    fmt="json",
                    filter=backend,
                    io=True,
                )
                value = Payload()
                recorder.start()
                try:
                    result = project(value)
                    refs = (weakref.ref(value), weakref.ref(result))
                    del value, result
                    self.assertIsNone(refs[0]())
                    self.assertIsNone(refs[1]())
                finally:
                    recorder.stop()
                self.assertEqual(recorder.hits[0].io["output"], {"type": "Payload"})

    def test_io_stays_within_hit_and_depth_limits(self):
        source = """
            def inner():
                pass
            def outer():
                inner()
            outer()
        """
        for backend in BACKENDS:
            for option in ("--max-hits=2", "--max-user-code-stack-length=2"):
                with self.subTest(backend=backend, option=option):
                    report = self.capture(backend, source, "--io", option)
                    samples = [h["target"] for h in report["hits"] if "io" in h]
                    self.assertEqual(samples, ["__main__:outer"])

    def test_recursion_unwind_and_suspension(self):
        source = """
            def descend(n):
                if n:
                    descend(n-1)
                return [None] * n
            def sometimes(x):
                if x:
                    raise RuntimeError('secret')
            def returns_none():
                return None
            def values():
                yield 2
            descend(3)
            for flag in (True, False):
                try:
                    sometimes(flag)
                except RuntimeError:
                    pass
            sometimes(False)
            returns_none()
            list(values())
        """
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                report = self.capture(backend, source, "--io")
                hits = report["hits"]
                desc = [h for h in hits if h["target"].endswith(":descend")]
                self.assertEqual(len(desc), 4)
                self.assertEqual(desc[0]["io"]["output"]["length"], 3)
                for h in desc[1:]:
                    self.assertEqual(h["io_ref"], desc[0]["index"])
                    self.assertNotIn("io", h)
                calls = [h for h in hits if h["target"].endswith(":sometimes")]
                self.assertEqual(calls[0]["count"], 2)
                self.assertEqual(calls[0]["io"]["outcome"], "unwind")
                self.assertNotIn("output", calls[0]["io"])
                self.assertEqual(calls[1]["io_ref"], calls[0]["index"])
                self.assertNotIn("io", calls[1])
                normal = next(h for h in hits if h["target"].endswith(":returns_none"))
                self.assertEqual(normal["io"]["output"], {"type": "NoneType"})
                values = [h for h in hits if h["target"].endswith(":values")]
                self.assertEqual(values[0]["io"]["outcome"], "yield")
                self.assertEqual(values[0]["io"]["output"], {"type": "int"})
                for h in values[1:]:
                    self.assertEqual(h["io_ref"], values[0]["index"])

    def test_concurrent_returns_do_not_replace_the_first_sample(self):
        source = """
            from threading import Thread, Event
            entered, release = Event(), Event()
            def work(x):
                if x:
                    entered.set()
                    assert release.wait(5)
                return x
            def other_path():
                work(0)
            first = Thread(target=work, args=("private",))
            first.start()
            assert entered.wait(5)
            second = Thread(target=other_path)
            second.start()
            second.join()
            release.set()
            first.join()
        """
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                report = self.capture(backend, source, "--io")
                calls = [h for h in report["hits"] if h["target"].endswith(":work")]
                self.assertEqual([h["count"] for h in calls], [1, 1])
                self.assertEqual(calls[1]["io_ref"], calls[0]["index"])
                self.assertEqual(calls[0]["io"]["output"], {"type": "str", "length": 7})

    def test_close_while_first_call_active(self):
        def finish():
            recorder.stop()

        for backend in BACKENDS:
            if backend == "profile":
                continue
            with self.subTest(backend=backend):
                recorder = Recorder(
                    DirectoryMatcher([str(ROOT / "tests")]),
                    filter=backend,
                    fmt="json",
                    io=True,
                )
                recorder.start()
                tool_id = recorder._tool_id
                finish()
                self.assertEqual(recorder.hits[0].io["outcome"], "incomplete")
                self.assertFalse(recorder._io.pending)
                if tool_id is not None:
                    self.assertIsNone(sys.monitoring.get_tool(tool_id))
                    self.assertEqual(
                        sys.monitoring.get_local_events(tool_id, finish.__code__), 0
                    )

    def test_safe_bounded_containers(self):
        class Sensitive:
            def __repr__(self):
                raise AssertionError("repr called")

            @property
            def shape(self):
                raise AssertionError("attribute read")

        cyclic = [Sensitive()]
        cyclic.append(cyclic)
        data = _io.describe({"secret": cyclic, "other": list(range(100))})
        self.assertNotIn("secret", json.dumps(data))
        self.assertEqual(
            data["items"][0]["items"],
            [
                {"type": "Sensitive"},
                {"type": "list", "length": 2},
            ],
        )
        self.assertEqual(len(data["items"][1]["items"]), 8)

    def test_text_formats(self):
        for backend in ("python", "auto"):
            for fmt in ("text", "oneline"):
                with self.subTest(backend=backend, fmt=fmt):
                    out = self.capture(
                        backend, "def f(x): return x\nf(1)\nf(2)", "--io", fmt=fmt
                    )
                    self.assertIn('"output": {"type": "int"}', out)
                    self.assertEqual(out.count("io: "), 1)
                    self.assertEqual(out.count("io_ref: #2"), 1)

    @unittest.skipUnless(find_spec("torch"), "optional torch not installed")
    def test_tensor_shape_dtype_and_device(self):
        import torch

        def layer(x):
            return x.T

        for backend in BACKENDS:
            if backend == "profile":
                continue
            with self.subTest(backend=backend):
                recorder = Recorder(
                    DirectoryMatcher([str(ROOT / "tests")]),
                    fmt="json",
                    filter=backend,
                    io=True,
                )
                tensors = [torch.zeros((n, 4), dtype=torch.bfloat16) for n in (2, 8)]
                recorder.start()
                try:
                    for tensor in tensors:
                        layer(tensor)
                    layer(tensors[-1])
                finally:
                    recorder.stop()
                hit = recorder.hits[0]
                self.assertEqual(hit.count, 2)
                self.assertEqual(recorder.hits[1].io_ref, hit.index)
                self.assertIsNone(recorder.hits[1].io)
                info = {"type": "Tensor", "dtype": "torch.bfloat16", "device": "cpu"}
                self.assertEqual(hit.io["inputs"]["x"], {**info, "shape": [2, 4]})
                self.assertEqual(hit.io["output"], {**info, "shape": [4, 2]})
