"""Discover the kit, but execute the coverage command only on disposable suites."""

from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tools import verification_coverage as coverage


class Coverage(unittest.TestCase):
    def test_real_plan(self):
        cases = coverage.discover()
        groups = coverage.partition(cases)
        coverage.validate(cases, groups)
        oracle = unittest.TestLoader().discover(str(coverage.ROOT))
        ids = [case.id() for case in coverage.leaves(oracle)]
        self.assertCountEqual(ids, [name for group in groups.values() for name in group])
        self.assertIn(self.id(), groups["quick"])
        regression = ("tests.test_replan_apply.ContextRevision."
                      "test_integrated_edit_to_unchanged_context_survives_approval")
        self.assertIn([regression], groups.values())
        for name in ("test_quiet_failure_among_parallel_checks", "test_unknown_check"):
            self.assertIn(["tests.test_verification_contract.Verification." + name],
                          groups.values())

    def test_invalid_plans(self):
        cases = coverage.discover()
        names = list(cases)
        for groups in ({"one": names[1:]}, {"one": names, "two": names[:1]},
                       {"one": names, "empty": []}, {"one": names[:-1] + names[:1]}):
            with self.subTest(sizes=list(map(len, groups.values()))):
                with self.assertRaises(ValueError):
                    coverage.validate(cases, groups)


class Controls(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "tools").mkdir()
        self.command = shutil.copy(coverage.__file__, self.root / "tools")
        self.tests = self.root / "tests"
        self.tests.mkdir()
        (self.tests / "__init__.py").touch()
        (self.tests / "test_pilot.py").write_text("""
import unittest

class Scenario(unittest.TestCase):
    def test_sibling(self):
        pass

    def test_second(self):
        pass
""")
        self.new = self.tests / "test_added.py"

    def run_tool(self, success=False, *args):
        process = subprocess.run([sys.executable, "-B", self.command, "-j", "2", *args],
                                 cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0 if success else 1, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report["status"], ("planned" if args else "passed")
                         if success else "failed")
        return report

    def seed(self, body):
        self.new.write_text("import unittest, os\nclass Added(unittest.TestCase):\n"
                            "    def test_value(self):\n        " + body + "\n")

    def test_new_file_and_seeded_quiet_failure(self):
        check = """import subprocess, sys
        command = [sys.executable, "-c", "raise SystemExit(EXIT)"]
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.stdout + result.stderr, b"")
        self.assertEqual(result.returncode, 0)"""
        self.seed(check.replace("EXIT", "0"))
        plan = self.run_tool(True, "--list")
        self.assertNotIn("results", plan)
        report = self.run_tool(True)
        self.assertEqual(report["groups"], plan["groups"])
        self.assertEqual(len(report["results"]), 3)
        expected = ["tests.test_added.Added.test_value",
                    "tests.test_pilot.Scenario.test_sibling",
                    "tests.test_pilot.Scenario.test_second"]
        for field in ("started", "passed"):
            self.assertEqual(Counter(expected), Counter(
                name for result in report["results"] for name in result[field]))
        self.seed(check.replace("EXIT", "7"))
        failed, *siblings = self.run_tool()["results"]
        self.assertTrue(all(r["ok"] for r in siblings))
        self.assertEqual(failed["started"], expected[:1])
        self.assertEqual(failed["passed"], [])
        self.assertIn("AssertionError: 7 != 0", failed["log"])

    def test_silent_worker_exit(self):
        for code in (1, 0):
            with self.subTest(code=code):
                self.seed(f"os._exit({code})")
                results = self.run_tool()["results"]
                self.assertEqual(results[0]["exit_code"], code)
                self.assertIn("no evidence", results[0]["error"])
                self.assertTrue(all(r["ok"] for r in results[1:]))

    def test_omitted_and_repeated_execution(self):
        for action in ("return result", "super().run(result); return super().run(result)"):
            with self.subTest(action=action):
                self.seed("pass")
                with self.new.open("a") as source:
                    source.write(f"    def run(self, result):\n        {action}\n")
                result = self.run_tool()["results"][0]
                self.assertEqual(result["exit_code"], 0)
                self.assertIn("coverage mismatch", result["error"])

    def test_skip(self):
        self.seed("self.skipTest('seeded skip')")
        result = self.run_tool()["results"][0]
        self.assertIn("seeded skip", result["log"])
        self.assertFalse(result["ok"])

    def test_broken_discovery(self):
        self.new.write_text("raise ImportError('seeded import error')\n")
        self.assertIn("seeded import error", self.run_tool()["error"])

    def test_duplicate_discovery(self):
        self.seed("pass")
        with self.new.open("a") as source:
            source.write("Alias = Added\n")
        self.assertIn("duplicate discovery ID", self.run_tool()["error"])
