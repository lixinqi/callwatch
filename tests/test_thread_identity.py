"""Verify per-hit process/native-thread IDs and per-thread stack deduplication."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

try:
    from callwatch import _callwatch as native
    CAPS = native.capabilities()
except ImportError:
    CAPS = {}

from convert_callwatch_results_to_set_of_func_names import (
    convert_callwatch_results_to_set_of_func_names as convert,
)

ROOT = Path(__file__).resolve().parents[1]
BACKENDS = ["python"] + [name for name in ("c_portable", "c_native") if CAPS.get(name)]
SOURCE = '''import json
import os
import threading

barrier = threading.Barrier(3)
ids = []

def leaf():
    pass

def exercise(count):
    ids.append(threading.get_native_id())
    barrier.wait()
    for _ in range(count):
        leaf()
    barrier.wait()

threads = [threading.Thread(target=exercise, args=(count,)) for count in (2, 3)]
for thread in threads:
    thread.start()
barrier.wait()
barrier.wait()
for thread in threads:
    thread.join()
print(json.dumps({"pid": os.getpid(), "tids": ids, "main_tid": threading.get_native_id()}))
'''


class ThreadIdentityTest(unittest.TestCase):
    def run_report(self, backend, *, no_dedupe=False, profile=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script, output = root / "app.py", root / "stacks.json"
            script.write_text(SOURCE, encoding="utf-8")
            options = ["--filter=" + backend, "--allowed-dirs=" + str(root),
                       "-f", "json", "-o", str(output)]
            if no_dedupe:
                options.append("--no-dedupe")
            env = {**os.environ, "PYTHONPATH": str(ROOT)}
            if profile:
                env["CALLWATCH_PROFILE"] = "1"
            else:
                env.pop("CALLWATCH_PROFILE", None)
            process = subprocess.run(
                [sys.executable, "-m", "callwatch", *options, str(script)],
                cwd=root, env=env, capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            return json.loads(output.read_text()), json.loads(process.stdout)

    def assert_ids(self, report, actual):
        tids = set(actual["tids"])
        self.assertEqual(len(tids), 2)
        self.assertNotIn(actual["main_tid"], tids)
        self.assertEqual({hit["pid"] for hit in report["hits"]}, {actual["pid"]})
        self.assertEqual({hit["tid"] for hit in report["hits"]}, tids | {actual["main_tid"]})
        for hit in report["hits"]:
            self.assertIs(type(hit["tid"]), int)
            self.assertGreater(hit["tid"], 0)

    def test_identical_stacks_are_separate_per_thread(self):
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                report, actual = self.run_report(backend)
                self.assert_ids(report, actual)
                leaves = [hit for hit in report["hits"] if hit["target"] == "__main__:leaf"]
                self.assertEqual(len(leaves), 2)
                self.assertEqual({hit["tid"] for hit in leaves}, set(actual["tids"]))
                self.assertEqual(sorted(hit["count"] for hit in leaves), [2, 3])
                signatures = {tuple((f["path"], f["line"], f["function"]) for f in h["frames"])
                              for h in leaves}
                self.assertEqual(len(signatures), 1)
                info = convert(report)
                stack = tuple(frame["function"] for frame in leaves[0]["frames"])
                self.assertEqual(info["stack2repeated_count"][stack], 5)

    def test_no_dedupe_preserves_thread_ids(self):
        for backend in BACKENDS:
            with self.subTest(backend=backend):
                report, actual = self.run_report(backend, no_dedupe=True)
                self.assert_ids(report, actual)
                leaves = [h for h in report["hits"] if h["target"] == "__main__:leaf"]
                self.assertEqual(len(leaves), 5)
                self.assertEqual({h["count"] for h in leaves}, {1})
                counts = sorted(sum(h["tid"] == tid for h in leaves) for tid in actual["tids"])
                self.assertEqual(counts, [2, 3])

    @unittest.skipUnless(CAPS.get("c_portable"), "C extension unavailable")
    def test_portable_profile_path(self):
        report, actual = self.run_report("c_portable", profile=True)
        self.assert_ids(report, actual)
        leaves = [h for h in report["hits"] if h["target"] == "__main__:leaf"]
        self.assertEqual(len(leaves), 2)
        self.assertEqual(sorted(h["count"] for h in leaves), [2, 3])

    def test_text_formats_include_ids(self):
        for backend in BACKENDS:
            for fmt in ("text", "oneline"):
                with self.subTest(backend=backend, fmt=fmt):
                    process = subprocess.run(
                        [sys.executable, "-m", "callwatch", "--filter=" + backend,
                         "-f", fmt, "demo/deco.py"],
                        cwd=ROOT, capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(process.returncode, 0, process.stderr)
                    self.assertRegex(process.stdout, r"pid=\d+ tid=\d+")


if __name__ == "__main__":
    unittest.main()
