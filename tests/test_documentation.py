"""Execute the published examples from a clean directory against this checkout."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]


def code_blocks(path, language):
    markdown = path.read_text(encoding="utf-8")
    return re.findall(
        r"^```" + language + r"\n(.*?)^```$", markdown, re.MULTILINE | re.DOTALL
    )


def example_commands():
    """Yield runnable commands, skipping virtual environment setup and installs."""
    for page in GUIDES:
        for block in code_blocks(page, "bash"):
            for line in block.splitlines():
                args = shlex.split(line, comments=True)
                if (
                    not args
                    or args[0] == "source"
                    or args[1:3] in (["-m", "pip"], ["-m", "venv"])
                ):
                    continue
                yield page, args


class DocumentationTests(unittest.TestCase):
    def test_relative_links(self):
        pages = GUIDES + [
            ROOT / "CHANGELOG.md",
            ROOT / "CONTRIBUTING.md",
            ROOT / "tests/performance/README.md",
        ]
        for page in pages:
            for target in re.findall(
                r"\]\(([^)]+)\)", page.read_text(encoding="utf-8")
            ):
                if "://" not in target:
                    path = page.parent / target.split("#", 1)[0]
                    self.assertTrue(path.exists(), f"{page.name}: {target}")

    def test_python_snippets(self):
        for page in GUIDES:
            for snippet in code_blocks(page, "python"):
                compile(snippet, str(page), "exec")

    def test_cli_reference(self):
        from callwatch.cli import HELP

        reference = (ROOT / "docs/cli-reference.md").read_text(encoding="utf-8")
        options = set(re.findall(r"--[a-z][a-z-]*", HELP.partition("Examples:")[0]))
        documented = set(re.findall(r"--[a-z][a-z-]*", reference))
        self.assertEqual(documented, options)

    def run_example(self, workspace, args):
        self.assertEqual(args[0], "python")
        command = [
            sys.executable,
            *(arg.replace("$PWD", str(workspace)) for arg in args[1:]),
        ]
        process = subprocess.run(
            command,
            cwd=workspace,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        if args[-1] == "examples/process_orders.py":
            self.assertEqual(process.stdout.strip(), "30")
        if args[-1] == "examples/custom_plugin.py":
            plugin = json.loads(process.stdout)
            self.assertEqual(plugin["features"], ["batch_size"])
            self.assertEqual(plugin["events"][0]["batch_size"], 3)

    def test_guide_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            for name in ("demo", "demo_pkg", "examples"):
                shutil.copytree(
                    ROOT / name,
                    workspace / name,
                    ignore=shutil.ignore_patterns("__pycache__"),
                )
            scripts = set()
            for page, args in example_commands():
                with self.subTest(page=page.name, command=" ".join(args)):
                    self.run_example(workspace, args)
                    scripts.update(arg for arg in args if arg.startswith("examples/"))
            self.assertEqual(
                scripts,
                {f"examples/{path.name}" for path in (ROOT / "examples").glob("*.py")},
            )
            self.check_reports(workspace)

    def check_reports(self, workspace):
        def read(name):
            return json.loads((workspace / name).read_text(encoding="utf-8"))

        self.assertEqual(read("stacks.json")["format"], "callwatch/1")
        flow = read("flow.json")
        self.assertEqual(flow["format"], "callwatch/events-1")
        self.assertEqual(flow["features"], ["flow"])
        self.assertEqual(
            [event["target"] for event in flow["events"]],
            ["__main__:checkout", "__main__:subtotal", "__main__:apply_discount"],
        )
        self.assertEqual([event["parent_id"] for event in flow["events"]], [None, 1, 1])
        self.assertEqual([event["ordinal"] for event in flow["events"]], [1, 2, 3])
        subtotal = next(
            hit
            for hit in flow["stacks"]["hits"]
            if hit["target"] == "__main__:subtotal"
        )
        self.assertEqual(subtotal["frames"][-2]["function"], "validate_order")
        self.assertIn("__main__:validate_order", read("directory.json")["summary"])
        self.assertEqual(
            read("types.json")["events"][1]["inputs"]["prices"]["length"], 3
        )
        self.assertEqual(read("times.json")["features"], ["duration"])
        self.assertEqual(len(read("events.trace.json")["traceEvents"]), 3)
        for name in ("batch.json", "combined.json"):
            report = read(name)
            self.assertEqual(report["features"], ["flow", "duration", "metadata"])
            self.assertEqual(report["stacks"]["format"], "callwatch/1")
            self.assertEqual(report["stats"]["events"], 3)
            self.assertEqual(report["stats"]["errors"], {})
            self.assertEqual(report["stats"]["incomplete"], 0)
