"""Revision previews use disposable repositories and never invoke revised checks."""

import json
import unittest

from tests import test_revision_contract


class Preview(unittest.TestCase):
    def setUp(self):
        fixture = test_revision_contract.Revision()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.p, self.plan, self.old = fixture.p, fixture.plan, fixture.old
        self.original = self.p.git("show", self.old["base"] + ":.milestone/plan.toml")
        self.directory = self.p.root / ".git/milestone-kit"
        self.state = self.directory / self.old["token"] / "state.json"

    def commit(self, text):
        self.plan.write_text(text)
        self.p.git("add", ".")
        self.p.git("commit", "-qm", "Revise planning inputs")

    def preview(self, *args, review=False):
        return json.loads(self.p.cli("replan", "--json", *args, draft=not review))

    def test_additions_are_monotone_and_bound(self):
        snapshot = self.state.read_bytes()
        first = self.preview(review=True)
        extra = ("--recheck", "parser", "investigate", "--recheck", "install", "shared input")
        data = self.preview(*extra, review=True)
        self.assertEqual(data["impact"], dict(parser="reopen", report="recheck", install="recheck"))
        self.assertNotEqual(first["token"], data["token"])
        self.assertEqual(data, self.preview(*extra))
        self.assertFalse(first["missing_reasons"])
        self.assertIn("parser  reopen", self.p.cli("replan"))
        for args in [
            ("--recheck", "missing", "unknown"),
            ("--recheck", "parser", " "),
            ("--reason", "unknown", "invalid"),
            ("--recheck", "parser", "one", "--recheck", "parser", "two"),
            ("--pairs", "2"),
        ]:
            self.p.cli("replan", *args, ok=False)
        self.assertEqual(snapshot, self.state.read_bytes())
        self.assertEqual(self.p.log.read_text(), "")

    def test_restructure_and_disposition(self):
        text = self.original.split('[[tasks]]')[0]
        self.commit(text + """
[[tasks]]
owns = ["report"]
id = "report"
goal = "Write the file"
checks = ["report"]
[[tasks]]
owns = ["install"]
id = "install"
goal = "Write the file"
checks = ["install"]
[[tasks]]
owns = ["other"]
id = "other"
goal = "New parser"
checks = ["parser"]
after = ["install"]
""")
        data = self.preview()
        self.assertEqual(data["impact"], dict(parser="remove", report="reopen",
                                              install="keep", other="schedule"))
        self.assertIn("task:parser", data["missing_reasons"])
        self.assertIn("--reason task:parser", self.p.cli("replan"))
        for bad in ["ignore", "retain needed", "cleanup parser obsolete | verify test"]:
            self.p.cli("replan", "--reason", "task:parser", bad, ok=False)
        args = ("--reason", "task:report", "Independent now", "--reason", "task:parser")
        clean = self.preview(*args, "cleanup install obsolete | verify install checks", review=True)
        self.assertEqual(clean["impact"]["install"], "reopen")
        self.assertFalse(clean["missing_reasons"])
        keep = self.preview(*args, "retain still needed | verify parser checks", review=True)
        self.assertEqual(keep["impact"]["install"], "keep")
        self.assertNotEqual(clean["token"], keep["token"])

    def test_changed_guarantees_and_no_execution(self):
        (self.p.root / "check.py").write_text("raise SystemExit(99)")
        self.commit(self.original.replace('acceptance = ["accept"]', 'acceptance = ["report"]')
                    .replace('"check.py", "parser"', '"check.py", "surprise"'))
        result = self.preview()
        self.assertEqual(set(result["impact"].values()), {"recheck"})
        self.assertEqual(set(result["missing_reasons"]),
                         {"acceptance", "protected:check.py", "check:parser"})
        self.assertIn("parser", result["changes"]["commands"])
        self.assertEqual(self.p.log.read_text(), "")
        self.assertEqual(self.p.git("rev-parse", self.old["ref"]), self.old["tip"])

    def test_file_boundaries(self):
        (self.p.root / "guide").write_text("revised guidance")
        self.commit(self.original.replace('id = "parser"', 'id = "parser"\ncontext = ["guide"]'))
        self.assertEqual(self.preview()["impact"],
                         dict(parser="recheck", report="recheck", install="keep"))
        (self.p.root / "extra_test.py").write_text("pass")
        self.commit(self.plan.read_text())
        self.p.cli("replan", ok=False)
        self.p.cli("replan", "--check-file", "unmodified", ok=False)
        data = self.preview("--check-file", "extra_test.py")
        self.assertEqual(set(data["impact"].values()), {"recheck"})
        (self.p.root / "application.py").write_text("pass")
        self.p.cli("replan", "--check-file", "extra_test.py", ok=False)
        self.commit(self.plan.read_text())
        self.p.cli("replan", "--check-file", "extra_test.py", ok=False)

    def test_stale_checkpoint(self):
        state = json.loads(self.state.read_text())
        state["options"]["pairs"] += 1
        self.state.write_text(json.dumps(state))
        self.p.cli("replan", ok=False)
        state["options"]["pairs"] -= 1
        self.state.write_text(json.dumps(state))
        self.p.git("update-ref", state["ref"], state["base"])
        self.p.cli("replan", ok=False)

    def test_incomplete_and_transitive_work(self):
        state = json.loads(self.state.read_text())
        state["phase"] = "paused"
        state["tasks"].pop("report")
        self.state.write_text(json.dumps(state))
        self.commit(self.original.replace('id = "install"', 'id = "install"\nafter = ["report"]'))
        data = self.preview("--recheck", "report", "check again")
        self.assertEqual(data["impact"], dict(parser="keep", report="schedule", install="reopen"))
