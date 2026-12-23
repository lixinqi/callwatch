"""Regression checks for StackInfo and mean relative count difference."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from convert_callwatch_results_to_set_of_func_names import (
    convert_callwatch_results_to_set_of_func_names as convert,
)
from get_stacks_diff_by_func_name import get_stacks_diff_by_func_name as distance

ROOT = Path(__file__).resolve().parents[1]


def info(counts):
    return {"stacks": set(counts), "stack2repeated_count": dict(counts)}


def report(*items):
    return {
        "format": "callwatch/1",
        "hits": [
            {"frames": [{"function": name} for name in stack], "count": count}
            for stack, count in items
        ],
    }


class StackConversionTest(unittest.TestCase):
    def test_aggregates_same_function_names_and_preserves_order(self):
        result = report((("main", "leaf"), 2), (("main", "leaf"), 3), (("leaf", "main"), 4))
        for index, hit in enumerate(result["hits"]):
            for frame in hit["frames"]:
                frame.update(path=f"/different/{index}.py", line=index + 10)
        self.assertEqual(convert(result), info({("main", "leaf"): 5, ("leaf", "main"): 4}))

    def test_json_text_and_path(self):
        result = report((("a" * 300,), 2))
        expected = info({("a" * 300,): 2})
        self.assertEqual(convert(json.dumps(result)), expected)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps(result), encoding="utf-8")
            self.assertEqual(convert(path), expected)
            self.assertEqual(convert(str(path)), expected)

    def test_empty_report(self):
        self.assertEqual(convert(report()), info({}))

    def test_rejects_invalid_reports(self):
        cases = [[], {"hits": []}, {"format": "callwatch/events-1", "hits": []},
                 {"format": "callwatch/1", "hits": None}]
        for count in (None, True, 0, -1, 1.5, "2"):
            cases.append(report((("main",), count)))
        invalid_frame = report((("main",), 1))
        invalid_frame["hits"][0]["frames"] = []
        cases.append(invalid_frame)
        for case in cases:
            with self.subTest(case=case), self.assertRaises((TypeError, ValueError)):
                convert(case)


class StackDistanceTest(unittest.TestCase):
    def test_complete_intersection(self):
        a = info({("main", "leaf"): 10})
        self.assertEqual(distance(a, a), 0.0)

    def test_partial_intersection(self):
        a, b = info({("main", "leaf"): 10}), info({("main", "leaf"): 11})
        expected = 1 / 21
        self.assertAlmostEqual(distance(a, b), expected)
        self.assertAlmostEqual(distance(a, info({("main", "leaf"): 100})), 90 / 110)
        self.assertLess(distance(a, b), 1.0)

    def test_symmetric_difference_and_empty(self):
        self.assertEqual(distance(info({("left",): 2}), info({("right",): 2})), 1.0)
        self.assertEqual(distance(info({("left",): 2}), info({})), 1.0)
        self.assertEqual(distance(info({}), info({})), 0.0)

    def test_three_categories_in_one_comparison(self):
        a = info({("same",): 4, ("partial",): 10, ("left",): 2})
        b = info({("same",): 4, ("partial",): 11, ("right",): 3})
        partial = 1 / 21
        self.assertAlmostEqual(distance(a, b), (2 + partial) / 4)
        self.assertEqual(distance(a, b), distance(b, a))

    def test_count_and_stack_invariants(self):
        cases = [
            {"stacks": {("a",)}, "stack2repeated_count": {}},
            info({("a",): 0}), info({("a",): True}), info({(): 1}),
            {"stacks": [], "stack2repeated_count": {}},
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                distance(case, info({}))

    def test_bounds_and_symmetry(self):
        for counts_a in ({}, {("a",): 1}, {("a",): 100, ("b",): 5}):
            for counts_b in ({}, {("a",): 2}, {("b",): 5, ("c",): 10}):
                a, b = info(counts_a), info(counts_b)
                score = distance(a, b)
                self.assertGreaterEqual(score, 0.0)
                self.assertLessEqual(score, 1.0)
                self.assertEqual(score, distance(b, a))


class ActualCallwatchRunsTest(unittest.TestCase):
    def test_line_changes_and_repeated_count_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            script = directory / "app.py"
            before_path, after_path = directory / "before.json", directory / "after.json"
            env = {**os.environ, "PYTHONPATH": str(ROOT)}

            def run(source, output):
                script.write_text(source, encoding="utf-8")
                subprocess.run(
                    [sys.executable, "-m", "callwatch", "--filter=python",
                     "--allowed-dirs=" + str(directory), "-f", "json", "-o", str(output), str(script)],
                    cwd=directory, env=env, check=True, capture_output=True, text=True,
                )
                return convert(output)

            before = run("def leaf(): pass\nfor _ in range(10): leaf()\n", before_path)
            after = run("\n\ndef leaf(): pass\nfor _ in range(11): leaf()\n", after_path)
            self.assertEqual(before["stacks"], after["stacks"])
            expected = (1 / 21) / 2
            self.assertAlmostEqual(distance(before, after), expected)
            process = subprocess.run(
                [sys.executable, str(ROOT / "get_stacks_diff_by_func_name.py"),
                 str(before_path), str(after_path)],
                cwd=ROOT, check=True, capture_output=True, text=True,
            )
            self.assertAlmostEqual(float(process.stdout), expected)
            shifted = run("\n\n\ndef leaf(): pass\nfor _ in range(10): leaf()\n", after_path)
            self.assertEqual(distance(before, shifted), 0.0)

    def test_cli_usage_error(self):
        process = subprocess.run(
            [sys.executable, str(ROOT / "get_stacks_diff_by_func_name.py")],
            capture_output=True, text=True,
        )
        self.assertEqual(process.returncode, 2)


if __name__ == "__main__":
    unittest.main()
