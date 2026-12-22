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

        stacks = read("stacks.json")
        self.assertEqual(stacks["format"], "callwatch/1")
        subtotal = next(
            hit for hit in stacks["hits"] if hit["target"] == "__main__:subtotal"
        )
        self.assertEqual(
            [frame["function"] for frame in subtotal["frames"][-3:]],
            ["checkout", "validate_order", "subtotal"],
        )
        self.assertNotIn("io", subtotal)
        sampled = next(
            hit["io"]
            for hit in read("io.json")["hits"]
            if hit["target"] == "__main__:subtotal"
        )
        self.assertEqual(sampled["inputs"]["prices"]["length"], 3)
        self.assertEqual(sampled["output"], {"type": "int"})

        shared = read("shared.json")
        helpers = [hit for hit in shared["hits"] if hit["target"] == "util:helper"]
        self.assertGreater(len(helpers), 1)
        self.assertIn("io", helpers[0])
        for helper in helpers[1:]:
            self.assertNotIn("io", helper)
            self.assertEqual(helper["io_ref"], helpers[0]["index"])

        directory = read("directory.json")
        self.assertEqual(directory["scope"], "allowed-dirs")
        self.assertEqual(directory["allowed_dirs"], [str(workspace / "examples")])
        self.assertTrue(directory["hits"])
        self.assertTrue(all(hit["count"] == 1 for hit in directory["hits"]))

        batch = read("batch.json")
        self.assertEqual(batch["format"], "callwatch/1")
        for name, count in (("summarize", 1), ("count_errors", 2)):
            hits = [hit for hit in batch["hits"] if hit["target"] == "__main__:" + name]
            self.assertEqual([hit["count"] for hit in hits], [count])
