import json
import os
import site
import subprocess
import sys
import sysconfig
import tempfile
import unittest

from callwatch.matcher import DirectoryMatcher, UserCodeMatcher
from callwatch.recorder import Recorder

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALLWATCH = [sys.executable, "-m", "callwatch"]
DEMO = os.path.join(ROOT, "demo")
DEMO_PKG = os.path.join(ROOT, "demo_pkg")
TESTS = os.path.join(ROOT, "tests")


def run(args, cwd=ROOT, env=None):
    return subprocess.run(
        CALLWATCH + list(args),
        cwd=cwd,
        text=True,
        capture_output=True,
        env={**os.environ, "PYTHONPATH": ROOT, **(env or {})},
    )


def run_json(args, cwd=ROOT):
    proc = run(["-f", "json", "-q"] + list(args), cwd=cwd)
    if proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\n{proc.stderr}")
    return json.loads(proc.stdout)


try:
    from callwatch import _callwatch as _native
    CAPS = _native.capabilities()
except Exception:
    CAPS = None


def load_json_schema():
    path = os.path.join(ROOT, "callwatch-1.schema.json")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


SCHEMA = load_json_schema()


def make_user_frame_fixture(test):
    """Deep non-user recursion calling two user frames inside the allowed dir."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = tmp.name
    allowed = os.path.join(root, "allowed")
    os.makedirs(allowed)
    with open(os.path.join(allowed, "mod.py"), "w", encoding="utf-8") as handle:
        handle.write(
            "def inner():\n"
            "    return 1\n"
            "\n"
            "def outer():\n"
            "    return inner()\n"
        )
    with open(os.path.join(root, "main.py"), "w", encoding="utf-8") as handle:
        handle.write(
            "import sys\n"
            "sys.path.insert(0, 'allowed')\n"
            "import mod\n"
            "\n"
            "def descend(n):\n"
            "    if n:\n"
            "        return descend(n - 1)\n"
            "    return mod.outer()\n"
            "\n"
            "descend(40)\n"
        )
    return root, allowed


def make_deep_fixture(test):
    """A script whose recursive stack is deeper than the default limit."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = tmp.name
    with open(os.path.join(root, "main.py"), "w", encoding="utf-8") as handle:
        handle.write(
            "def recurse(n):\n"
            "    if n:\n"
            "        return recurse(n - 1)\n"
            "    return 0\n"
            "\n"
            "recurse(40)\n"
        )
    return root


def make_watched_fixture(test):
    """A script outside the allowed directory calls a function inside it.

    The function's code object is compiled with a file name under ``allowed/``
    and exec'd from the script.  ``helper`` is called five times from two
    source lines, so it produces two stacks.
    """
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = tmp.name
    allowed = os.path.join(root, "allowed")
    os.makedirs(allowed)
    with open(os.path.join(allowed, "mod.py"), "w", encoding="utf-8") as handle:
        handle.write("def helper(value):\n    return value\n")
    with open(os.path.join(root, "main.py"), "w", encoding="utf-8") as handle:
        handle.write(
            "namespace = {'__name__': 'mod'}\n"
            "with open('allowed/mod.py', encoding='utf-8') as handle:\n"
            "    source = handle.read()\n"
            "exec(compile(source, 'allowed/mod.py', 'exec'), namespace)\n"
            "helper = namespace['helper']\n"
            "\n"
            "def first():\n"
            "    return helper(1)\n"
            "\n"
            "def second():\n"
            "    return helper(2)\n"
            "\n"
            "for _ in range(3):\n"
            "    first()\n"
            "for _ in range(2):\n"
            "    second()\n"
        )
    return root, allowed


class ScopeMatcherTest(unittest.TestCase):
    def test_user_code_excludes_stdlib_and_site_packages(self):
        matcher = UserCodeMatcher(os.path.join(ROOT, "callwatch"))
        paths = sysconfig.get_paths()
        stdlib = compile("pass", os.path.join(paths["stdlib"], "x.py"), "exec")
        site_code = compile("pass", os.path.join(paths["purelib"], "x.py"), "exec")
        local = compile("pass", os.path.join(ROOT, "demo", "x.py"), "exec")
        user_site = compile(
            "pass",
            os.path.join(site.getusersitepackages(), "x.py"),
            "exec",
        )
        self.assertFalse(matcher.match(stdlib))
        self.assertFalse(matcher.match(site_code))
        self.assertFalse(matcher.match(user_site))
        self.assertTrue(matcher.match(local))


class RecorderTest(unittest.TestCase):
    def test_python_filter_restores_profile_and_finalizes_counts(self):
        previous = sys.getprofile()

        def observer(frame, event, arg):
            pass

        def leaf():
            pass

        recorder = Recorder(DirectoryMatcher([TESTS]), fmt="json")
        try:
            sys.setprofile(observer)
            recorder.start()
            try:
                for _ in range(3):
                    leaf()
            finally:
                recorder.stop()
            self.assertIs(sys.getprofile(), observer)
            leaf()
            self.assertEqual(recorder.total_hits, 3)
            self.assertEqual([hit.count for hit in recorder.hits], [3])
        finally:
            sys.setprofile(previous)


class FullModeTest(unittest.TestCase):
    def assert_full_run(self, backend):
        data = run_json(["--all", "--filter=" + backend, "demo/app.py"])
        self.assertEqual(data["filter"], backend)
        self.assertEqual(data["scope"], "all")
        self.assertEqual(data["allowed_dirs"], [])
        self.assertGreater(data["stats"]["hits"], 0)
        self.assertLessEqual(sum(hit["count"] for hit in data["hits"]), data["stats"]["hits"])

    def test_all_python(self):
        self.assert_full_run("python")

    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_all_portable(self):
        self.assert_full_run("c_portable")

    @unittest.skipUnless(CAPS and CAPS.get("c_native"), "c_native filter not available")
    def test_all_fast(self):
        self.assert_full_run("c_native")

    @unittest.skipUnless(CAPS and CAPS.get("c_native"), "c_native filter not available")
    def test_native_filter_supports_allowed_dirs(self):
        data = run_json(["--allowed-dirs=" + DEMO, "--filter=c_native", "demo/app.py"])
        self.assertEqual(data["filter"], "c_native")
        self.assertEqual(data["scope"], "allowed-dirs")

    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_portable_filter_supports_allowed_dirs(self):
        data = run_json(["--allowed-dirs=" + DEMO, "--filter=c_portable", "demo/app.py"])
        self.assertEqual(data["filter"], "c_portable")
        self.assertEqual(data["scope"], "allowed-dirs")

    def test_python_filter_supports_allowed_dirs(self):
        data = run_json(["--allowed-dirs=" + DEMO, "--filter=python", "demo/app.py"])
        self.assertEqual(data["filter"], "python")
        self.assertEqual(data["scope"], "allowed-dirs")
        self.assertGreater(data["stats"]["hits"], 0)

    def test_python_filter_user_code(self):
        data = run_json(["--filter=python", "demo/app.py"])
        self.assertEqual(data["scope"], "user-code")
        for hit in data["hits"]:
            module = hit["target"].split(":", 1)[0]
            self.assertNotIn(module, ("threading", "posixpath", "tempfile", "_distutils_hack"))

    def test_all_conflicts_with_allowed_dirs(self):
        proc = run(["--all", "--allowed-dirs=" + DEMO, "demo/app.py"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("cannot be combined", proc.stderr)

    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_portable_profile_hook_path(self):
        # Force the pre-3.12 PyEval_SetProfile implementation.
        proc = run(
            ["--all", "--filter=c_portable", "-q", "-f", "json", "demo/app.py"],
            env={"CALLWATCH_PROFILE": "1"},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertGreater(data["stats"]["hits"], 0)

    @unittest.skipUnless(CAPS and CAPS.get("c_native"), "c_native filter not available")
    def test_all_text_output(self):
        proc = run(["--all", "--filter=c_native", "demo/app.py"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("filter=c_native", proc.stdout)
        self.assertIn("File ", proc.stdout)
        self.assertIn("unique stack", proc.stdout)


class TextOutputTest(unittest.TestCase):
    def test_prints_traceback_style_stack(self):
        proc = run(["--allowed-dirs=" + DEMO, "demo/app.py"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('File "demo/util.py", line 1, in helper', proc.stdout)
        self.assertIn("unique stack(s)", proc.stdout)

    def test_banner_names_allowed_dir(self):
        proc = run(["--allowed-dirs=" + DEMO, "demo/app.py"])
        expected = "callwatch: filter=%s, watching calls under %s in demo/app.py" % (
            proc.stdout.split(",")[0].split("=")[-1],
            os.path.realpath(DEMO),
        )
        self.assertTrue(proc.stdout.startswith(expected), proc.stdout[:200])

    def test_quiet_prints_only_stacks(self):
        proc = run(["--allowed-dirs=" + DEMO, "-q", "demo/app.py"])
        self.assertNotIn("callwatch: watching", proc.stdout)
        self.assertNotIn("unique stack(s)", proc.stdout)
        self.assertIn('File "demo/util.py", line 1, in helper', proc.stdout)

    def test_source_option(self):
        proc = run(["--allowed-dirs=" + DEMO, "-q", "-s", "demo/app.py"])
        self.assertIn("return helper(value)", proc.stdout)

    def test_oneline_format(self):
        proc = run(["--allowed-dirs=" + DEMO, "-f", "oneline", "demo/app.py"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        line = next(
            line
            for line in proc.stdout.splitlines()
            if line.startswith("[") and "util:helper" in line
        )
        self.assertRegex(line, r"^\[\d+\] util:helper\s+demo/app\.py:\d+ <module> -> ")

    def test_method_name_is_qualified(self):
        proc = run(["--allowed-dirs=" + DEMO, "-q", "demo/app.py"])
        self.assertIn("in Service.handle", proc.stdout)
        self.assertIn("in Service.validate", proc.stdout)


class OutputFileTest(unittest.TestCase):
    def test_json_output_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.json")
            proc = run(
                [
                    "-f",
                    "json",
                    "--output=" + path,
                    "--allowed-dirs=" + DEMO,
                    "demo/argv.py",
                    "a",
                    "b",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("'a', 'b'", proc.stdout)
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual(data["format"], "callwatch/1")
            self.assertEqual(data["scope"], "allowed-dirs")

    def test_text_output_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.txt")
            proc = run(
                [
                    "-o",
                    path,
                    "--allowed-dirs=" + DEMO,
                    "demo/argv.py",
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("demo/argv.py", proc.stdout)
            with open(path, encoding="utf-8") as handle:
                report = handle.read()
            self.assertIn("callwatch: filter=", report)
            self.assertIn("watching calls under", report)

    def test_cannot_open_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "missing", "report.txt")
            proc = run(["-o", path, "demo/app.py"])
            self.assertEqual(proc.returncode, 2)
            self.assertIn("cannot open output file", proc.stderr)


class JsonOutputTest(unittest.TestCase):
    def test_allowed_dirs_and_hits(self):
        data = run_json(["--allowed-dirs=" + DEMO, "demo/app.py"])
        self.assertEqual(data["allowed_dirs"], [os.path.realpath(DEMO)])
        self.assertGreater(data["stats"]["hits"], 0)
        self.assertLessEqual(sum(hit["count"] for hit in data["hits"]), data["stats"]["hits"])
        targets = {hit["target"] for hit in data["hits"]}
        self.assertIn("util:helper", targets)
        self.assertIn("service:Service.handle", targets)

    def test_frames_are_outermost_first(self):
        data = run_json(["--allowed-dirs=" + DEMO_PKG, "-m", "demo_pkg.app"])
        hit = next(hit for hit in data["hits"] if hit["target"].endswith(":helper"))
        self.assertEqual(hit["frames"][0]["function"], "<module>")
        self.assertEqual(hit["frames"][-1]["function"], "helper")
        self.assertEqual(hit["frames"][-1]["file"], "demo_pkg/util.py")
        self.assertTrue(os.path.isabs(hit["frames"][-1]["path"]))

    def test_distinct_call_sites_keep_sources_and_counts(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "main.py"), "w", encoding="utf-8") as handle:
                handle.write(
                    "def leaf(): pass\n"
                    "def middle():\n"
                    "    leaf()\n"
                    "    leaf()\n"
                    "for _ in range(4): middle()\n"
                )
            for backend in ("python", "auto"):
                with self.subTest(backend=backend):
                    data = run_json(["--source", "--filter", backend, "main.py"], cwd=root)
                    leaves = [h for h in data["hits"] if h["target"] == "__main__:leaf"]
                    self.assertEqual([hit["count"] for hit in leaves], [4, 4])
                    callers = [hit["frames"][-2] for hit in leaves]
                    self.assertEqual([frame["line"] for frame in callers], [3, 4])
                    for frame in callers:
                        self.assertEqual(frame["function"], "middle")
                        self.assertEqual(frame["source"], "leaf()")

    def test_module_mode_runs_package(self):
        data = run_json(["--allowed-dirs=" + DEMO_PKG, "-m", "demo_pkg.app"])
        self.assertGreater(data["stats"]["hits"], 0)
        for hit in data["hits"]:
            self.assertTrue(hit["frames"][-1]["file"].startswith("demo_pkg/"))

    def test_stdlib_frames_are_shortened(self):
        data = run_json(["--allowed-dirs=" + DEMO, "demo/app.py"])
        thread_hit = next(
            hit for hit in data["hits"] if any("Thread.run" == f["function"] for f in hit["frames"])
        )
        self.assertTrue(thread_hit["frames"][0]["file"].startswith("<stdlib>/threading.py"))


class AllowedDirsTest(unittest.TestCase):
    def test_matches_definition_dir_only(self):
        root, allowed = make_watched_fixture(self)
        data = run_json(["--allowed-dirs=" + allowed, "main.py"], cwd=root)
        self.assertEqual(data["allowed_dirs"], [os.path.realpath(allowed)])
        self.assertEqual({hit["target"] for hit in data["hits"]}, {"mod:<module>", "mod:helper"})
        self.assertEqual(data["stats"]["hits"], 6)
        self.assertEqual(data["stats"]["unique"], 2)
        for hit in data["hits"]:
            self.assertEqual(hit["frames"][-1]["file"], "allowed/mod.py")

    def test_directory_boundary(self):
        root, allowed = make_watched_fixture(self)
        data = run_json(["--allowed-dirs=" + allowed + "x", "main.py"], cwd=root)
        self.assertEqual(data["hits"], [])

    def test_multiple_dirs_and_trailing_slash(self):
        root, allowed = make_watched_fixture(self)
        other = os.path.join(root, "other")
        data = run_json(
            ["--allowed-dirs=" + allowed + os.sep + ":" + other, "main.py"],
            cwd=root,
        )
        self.assertEqual(
            data["allowed_dirs"],
            [os.path.realpath(allowed), os.path.realpath(other)],
        )
        self.assertEqual(data["stats"]["hits"], 6)

    def test_repeated_flag_accumulates(self):
        root, allowed = make_watched_fixture(self)
        other = os.path.join(root, "other")
        data = run_json(
            ["--allowed-dirs=" + allowed, "--allowed-dirs=" + other, "main.py"],
            cwd=root,
        )
        self.assertEqual(len(data["allowed_dirs"]), 2)
        self.assertEqual(data["stats"]["hits"], 6)

    def test_requires_absolute_path(self):
        proc = run(["--allowed-dirs=relative", "demo/app.py"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("absolute paths", proc.stderr)

    def test_empty_allowed_dirs(self):
        proc = run(["--allowed-dirs=", "demo/app.py"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("separated by ':'", proc.stderr)


class StackLengthTest(unittest.TestCase):
    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_default_skips_deep_stacks(self):
        root = make_deep_fixture(self)
        limited = run_json(["--filter=c_portable", "main.py"], cwd=root)
        unlimited = run_json(
            ["--filter=c_portable", "--max-user-code-stack-length", "-1", "main.py"],
            cwd=root,
        )
        self.assertLess(len(limited["hits"]), len(unlimited["hits"]))
        self.assertTrue(all(len(hit["frames"]) <= 32 for hit in limited["hits"]))
        self.assertGreater(unlimited["stats"]["hits"], limited["stats"]["hits"])

    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_explicit_length(self):
        root = make_deep_fixture(self)
        ten = run_json(
            ["--filter=c_portable", "--max-user-code-stack-length", "10", "main.py"],
            cwd=root,
        )
        self.assertTrue(all(len(hit["frames"]) <= 10 for hit in ten["hits"]))

    def test_zero_is_rejected(self):
        proc = run(["--max-user-code-stack-length", "0", "demo/app.py"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("-1 (unlimited) or a positive integer", proc.stderr)

    def test_python_filter_applies_length(self):
        root = make_deep_fixture(self)
        data = run_json(
            ["--filter=python", "--max-user-code-stack-length", "10", "main.py"],
            cwd=root,
        )
        self.assertTrue(all(len(hit["frames"]) <= 10 for hit in data["hits"]))

    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_non_user_frames_do_not_count(self):
        root, allowed = make_user_frame_fixture(self)
        two = run_json(
            [
                "--allowed-dirs=" + allowed,
                "--filter=c_portable",
                "--max-user-code-stack-length",
                "2",
                "main.py",
            ],
            cwd=root,
        )
        targets = {hit["target"] for hit in two["hits"]}
        self.assertIn("mod:inner", targets)
        one = run_json(
            [
                "--allowed-dirs=" + allowed,
                "--filter=c_portable",
                "--max-user-code-stack-length",
                "1",
                "main.py",
            ],
            cwd=root,
        )
        self.assertNotIn("mod:inner", {hit["target"] for hit in one["hits"]})


class JsonSchemaTest(unittest.TestCase):
    """Check the callwatch/1 schema in callwatch-1.schema.json and docs/report-format.md."""

    @staticmethod
    def matches_type(value, name):
        if name == "object":
            return isinstance(value, dict)
        if name == "array":
            return isinstance(value, list)
        if name == "string":
            return isinstance(value, str)
        if name == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if name == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if name == "boolean":
            return isinstance(value, bool)
        if name == "null":
            return value is None
        raise AssertionError(f"unsupported schema type {name!r}")

    def resolve_ref(self, ref):
        self.assertTrue(ref.startswith("#/"), f"unsupported $ref {ref!r}")
        target = SCHEMA
        for part in ref[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        return target

    def assert_matches_schema(self, value, schema=None, path="$"):
        schema = SCHEMA if schema is None else schema
        if "$ref" in schema:
            self.assert_matches_schema(value, self.resolve_ref(schema["$ref"]), path)
            return
        if "const" in schema:
            self.assertEqual(value, schema["const"], path)
        if "enum" in schema:
            self.assertIn(value, schema["enum"], path)
        if "type" in schema:
            names = schema["type"]
            names = [names] if isinstance(names, str) else names
            self.assertTrue(
                any(self.matches_type(value, name) for name in names),
                f"{path}: {value!r} is not one of {names!r}",
            )
        if isinstance(value, dict):
            for key in schema.get("required", ()):
                self.assertIn(key, value, f"{path}: missing {key!r}")
            properties = schema.get("properties", {})
            for key, item in value.items():
                if key in properties:
                    self.assert_matches_schema(item, properties[key], f"{path}.{key}")
                elif schema.get("additionalProperties") is False:
                    self.fail(f"{path}: unexpected key {key!r}")
        elif isinstance(value, list):
            if "minItems" in schema:
                self.assertGreaterEqual(len(value), schema["minItems"], path)
            if "items" in schema:
                for index, item in enumerate(value):
                    self.assert_matches_schema(item, schema["items"], f"{path}[{index}]")
        if schema.get("type") == "integer" and "minimum" in schema:
            self.assertGreaterEqual(value, schema["minimum"], path)
        if isinstance(value, str) and "maxLength" in schema:
            self.assertLessEqual(len(value), schema["maxLength"], path)

    def assert_frame(self, frame):
        self.assertEqual(
            set(frame),
            {"file", "path", "line", "function", "qualname", "module", "source"},
        )
        for key in ("file", "path", "function", "qualname", "module"):
            self.assertIsInstance(frame[key], str)
        self.assertIs(type(frame["line"]), int)
        self.assertGreaterEqual(frame["line"], 0)
        self.assertTrue(frame["source"] is None or isinstance(frame["source"], str))
        if frame["source"] is not None:
            self.assertLessEqual(len(frame["source"]), 200)
        if not frame["path"].startswith("<"):
            self.assertTrue(os.path.isabs(frame["path"]))

    def assert_hit(self, hit):
        self.assertEqual(set(hit), {"index", "target", "count", "pid", "tid", "frames"})
        for key in ("pid", "tid"):
            self.assertIs(type(hit[key]), int)
            self.assertGreater(hit[key], 0)
        self.assertIs(type(hit["index"]), int)
        self.assertGreaterEqual(hit["index"], 1)
        self.assertIsInstance(hit["target"], str)
        self.assertIs(type(hit["count"]), int)
        self.assertGreaterEqual(hit["count"], 1)
        self.assertIsInstance(hit["frames"], list)
        self.assertTrue(hit["frames"])
        for frame in hit["frames"]:
            self.assert_frame(frame)
        last = hit["frames"][-1]
        target = f'{last["module"]}:{last["qualname"]}' if last["module"] else last["qualname"]
        self.assertEqual(hit["target"], target)

    def assert_schema(self, data):
        self.assert_matches_schema(data)
        self.assertEqual(
            set(data),
            {"format", "filter", "scope", "allowed_dirs", "stats", "hits"},
        )
        self.assertEqual(data["format"], "callwatch/1")
        self.assertIn(data["filter"], ("python", "c_portable", "c_native"))
        self.assertIn(data["scope"], ("all", "user-code", "allowed-dirs"))
        self.assertIsInstance(data["allowed_dirs"], list)
        for directory in data["allowed_dirs"]:
            self.assertIsInstance(directory, str)
        stats = data["stats"]
        self.assertEqual(set(stats), {"calls", "hits", "unique", "suppressed"})
        for value in stats.values():
            self.assertIs(type(value), int)
            self.assertGreaterEqual(value, 0)
        self.assertIsInstance(data["hits"], list)
        self.assertEqual(stats["unique"], len(data["hits"]))
        self.assertEqual(
            [hit["index"] for hit in data["hits"]],
            list(range(1, len(data["hits"]) + 1)),
        )
        for hit in data["hits"]:
            self.assert_hit(hit)

    def test_allowed_dirs_mode(self):
        data = run_json(["--allowed-dirs=" + DEMO, "demo/app.py"])
        self.assert_schema(data)
        self.assertEqual(data["scope"], "allowed-dirs")
        self.assertEqual(data["allowed_dirs"], [os.path.realpath(DEMO)])
        self.assertGreater(data["stats"]["calls"], data["stats"]["hits"])

    def test_user_code_mode(self):
        data = run_json(["demo/app.py"])
        self.assert_schema(data)
        self.assertEqual(data["scope"], "user-code")
        self.assertEqual(data["allowed_dirs"], [])
        for hit in data["hits"]:
            module = hit["target"].split(":", 1)[0]
            self.assertNotIn(module, ("threading", "posixpath", "tempfile", "_distutils_hack"))

    def test_full_mode(self):
        data = run_json(["--all", "demo/app.py"])
        self.assert_schema(data)
        self.assertEqual(data["scope"], "all")
        self.assertEqual(data["allowed_dirs"], [])
        targets = {hit["target"] for hit in data["hits"]}
        self.assertTrue(any(target.startswith("posixpath:") for target in targets))

    def test_no_hits(self):
        data = run_json(["--allowed-dirs=" + TESTS, "demo/app.py"])
        self.assert_schema(data)
        self.assertEqual(data["scope"], "allowed-dirs")
        self.assertEqual(data["hits"], [])

    def test_source(self):
        data = run_json(["--allowed-dirs=" + DEMO, "-s", "demo/app.py"])
        self.assert_schema(data)
        self.assertEqual(data["scope"], "allowed-dirs")
        sources = [frame["source"] for hit in data["hits"] for frame in hit["frames"]]
        self.assertTrue(sources)
        self.assertTrue(any(source is not None for source in sources))

    @unittest.skipUnless(CAPS and CAPS.get("c_portable"), "native extension not built")
    def test_portable_filter(self):
        data = run_json(["--all", "--filter=c_portable", "demo/app.py"])
        self.assert_schema(data)
        self.assertEqual(data["filter"], "c_portable")
        self.assertEqual(data["scope"], "all")

    def test_schema_requires_process_and_thread_ids(self):
        for field in ("pid", "tid"):
            with self.subTest(field=field):
                data = run_json(["--allowed-dirs=" + DEMO, "demo/app.py"])
                del data["hits"][0][field]
                with self.assertRaises(AssertionError):
                    self.assert_matches_schema(data)

    def test_schema_file_rejects_invalid_output(self):
        data = run_json(["--allowed-dirs=" + DEMO, "demo/app.py"])
        data["hits"][0]["count"] = 0
        with self.assertRaises(AssertionError):
            self.assert_matches_schema(data)


class DisplayOptionsTest(unittest.TestCase):
    def test_no_dedupe_keeps_every_hit(self):
        root, allowed = make_watched_fixture(self)
        data = run_json(["--allowed-dirs=" + allowed, "--no-dedupe", "main.py"], cwd=root)
        helper_hits = [hit for hit in data["hits"] if hit["target"] == "mod:helper"]
        self.assertEqual(len(helper_hits), 5)
        self.assertEqual({hit["count"] for hit in helper_hits}, {1})

    def test_max_hits(self):
        root, allowed = make_watched_fixture(self)
        data = run_json(
            ["--allowed-dirs=" + allowed, "--max-hits", "2", "main.py"],
            cwd=root,
        )
        self.assertEqual(len(data["hits"]), 2)
        self.assertEqual(data["stats"]["hits"], 6)
        self.assertEqual(data["stats"]["suppressed"], 0)


class ProgramBehaviourTest(unittest.TestCase):
    def test_module_exception_traceback_has_no_bootstrap_frames(self):
        proc = run(["--allowed-dirs=" + DEMO_PKG, "-q", "-m", "demo_pkg.crashmod"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("ZeroDivisionError", proc.stderr)
        self.assertNotIn("<frozen runpy>", proc.stderr)
        self.assertIn("demo_pkg/crashmod.py", proc.stderr)

    def test_version(self):
        proc = run(["--version"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("callwatch 0.1.0", proc.stdout)

    def test_argv_passthrough(self):
        proc = run(["--allowed-dirs=" + TESTS, "-q", "demo/argv.py", "a", "b", "--", "c"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("'a', 'b', '--', 'c'", proc.stdout)
        self.assertIn("demo/argv.py", proc.stdout)

    def test_script_exit_code(self):
        proc = run(["--allowed-dirs=" + TESTS, "-q", "demo/exit2.py"])
        self.assertEqual(proc.returncode, 2)

    def test_exception_traceback_has_no_tool_frames(self):
        proc = run(["--allowed-dirs=" + TESTS, "-q", "demo/crash.py"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("RuntimeError: boom", proc.stderr)
        self.assertIn('File "' + os.path.join(ROOT, "demo/crash.py") + '"', proc.stderr)
        self.assertNotIn("callwatch/cli.py", proc.stderr)
        self.assertNotIn("<frozen runpy>", proc.stderr)

    def test_missing_script(self):
        proc = run(["demo/nope.py"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("script not found", proc.stderr)

    def test_strict_exit_code(self):
        proc = run(["--allowed-dirs=" + TESTS, "-q", "--strict", "demo/argv.py"])
        self.assertEqual(proc.returncode, 3)
        self.assertIn("no call matched", proc.stderr)

    def test_help(self):
        proc = run(["--help"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("usage: python -m callwatch", proc.stdout)
        self.assertIn("--allowed-dirs", proc.stdout)

    def test_default_scope_is_user_code(self):
        proc = run(["demo/app.py"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertRegex(
            proc.stdout,
            r"^callwatch: filter=(c_native|c_portable|python), "
            r"watching user code in demo/app\.py",
        )
        self.assertIn("unique stack(s)", proc.stdout)

    def test_default_scope_is_user_code_json(self):
        data = run_json(["demo/app.py"])
        self.assertEqual(data["scope"], "user-code")
        self.assertEqual(data["allowed_dirs"], [])
        self.assertGreater(data["stats"]["hits"], 0)

    def test_all_records_stdlib_too(self):
        data = run_json(["--all", "demo/app.py"])
        self.assertEqual(data["scope"], "all")
        self.assertTrue(
            any(hit["target"].startswith("posixpath:") for hit in data["hits"])
        )

    def test_bad_format(self):
        proc = run(["--allowed-dirs=" + DEMO, "-f", "yaml", "demo/app.py"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown --format", proc.stderr)


class PipeTest(unittest.TestCase):
    def test_closed_pipe_does_not_exit_120(self):
        proc = subprocess.Popen(
            CALLWATCH + ["--allowed-dirs=" + DEMO, "demo/app.py"],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": ROOT},
        )
        self.addCleanup(proc.stderr.close)
        for _ in range(2):
            proc.stdout.readline()
        proc.stdout.close()
        proc.wait(timeout=30)
        self.assertNotEqual(proc.returncode, 120)


if __name__ == "__main__":
    unittest.main()
