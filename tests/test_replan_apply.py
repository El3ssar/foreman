"""Approval and continuation in disposable repositories with scripted providers."""

import json
import unittest

from tests import test_pilot, test_revision_contract


class ContextRevision(unittest.TestCase):
    def test_integrated_edit_to_unchanged_context_survives_approval(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.prepare("parser")
        (p.root / "parser").write_text("original")
        plan = p.root / ".milestone/plan.toml"
        plan.write_text(plan.read_text() + '\ncontext = ["parser"]\n')
        p.git("add", ".")
        p.git("commit", "-qm", "Include editable parser source as task context")
        p.base = p.git("rev-parse", "HEAD")
        token = json.loads(p.cli("preview", *p.providers, "--json"))["token"]
        p.cli("run", *p.providers, "--approve", token)
        prior = p.status()
        self.assertEqual(p.git("show", prior["tip"] + ":parser"), "initial")

        p.git("switch", "-qc", "codex/revise")
        plan.write_text(plan.read_text().replace("Write the file", "Use the corrected value"))
        p.git("commit", "-qam", "Revise parser goal only")
        proposal = json.loads(p.cli("replan", "--json"))
        self.assertEqual(proposal["changes"]["files"], [".milestone/plan.toml"])
        p.cli("replan", "--approve", proposal["token"])
        prepared = p.status()
        self.assertEqual(p.git("show", prepared["tip"] + ":parser"), "initial")
        self.assertEqual(p.git("rev-parse", prior["ref"]), prior["tip"])
        p.cli("resume")
        self.assertEqual(p.git("show", p.status()["tip"] + ":parser"), "fixed")


class Apply(unittest.TestCase):
    def setUp(self):
        fixture = test_revision_contract.Revision()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.p, self.plan, self.old = fixture.p, fixture.plan, fixture.old
        self.directory = self.p.root / ".git/milestone-kit"
        self.path = self.directory / self.old["token"] / "state.json"

    def preview(self, *args):
        draft = json.loads(self.p.cli("replan", "--json", *args))
        if draft["missing_reasons"]:
            self.assertNotIn("token", draft)
            return ""
        return draft["token"]

    def approve(self, token, *args, ok=True):
        self.p.cli("replan", "--approve", token, *args, ok=ok)

    def commit(self, text):
        self.plan.write_text(text)
        self.p.git("add", ".")
        self.p.git("commit", "-qm", "Revise plan")

    def assert_original(self):
        self.assertEqual(json.loads((self.directory / "active.json").read_text()), self.old["token"])
        self.assertEqual(self.p.git("rev-parse", self.old["ref"]), self.old["tip"])
        self.assertEqual(self.p.log.read_text(), "")

    def test_stale_options_progress_and_candidate(self):
        opts = ("--recheck", "install", "shared assumption")
        token = self.preview(*opts)
        self.approve(token, ok=False)
        self.approve(token, *opts[:-1], "different", ok=False)
        self.old["events"].append([123, "changed"])
        self.path.write_text(json.dumps(self.old))
        self.approve(token, *opts, ok=False)
        token = self.preview(*opts)
        self.p.git("update-ref", self.old["ref"], self.old["base"])
        self.approve(token, *opts, ok=False)
        self.p.git("update-ref", self.old["ref"], self.old["tip"])
        self.assert_original()

    def test_missing_reasons_and_overlapping_code(self):
        (self.p.root / "check.py").write_text("raise SystemExit(1)")
        self.commit(self.plan.read_text())
        self.approve(self.preview(), ok=False)
        (self.p.root / "parser").write_text("conflict")
        self.commit(self.plan.read_text().replace('id = "parser"', 'id = "parser"\ncontext = ["parser"]'))
        args = ("--reason", "protected:check.py", "stronger checks")
        self.approve(self.preview(*args), *args, ok=False)
        self.assert_original()

    def test_blocked_checkpoint_and_replay(self):
        self.old.update(phase="blocked", finding="previous failure")
        self.old["answers"] = [["install", "Keep the existing layout"]]
        self.old["tasks"]["install"] = dict(status="blocked", finding="needs help")
        self.path.write_text(json.dumps(self.old))
        patch = self.path.parent / "latest.patch"
        patch.write_text("unintegrated")
        token = self.preview()
        self.approve(token)
        self.approve(token, ok=False)
        self.p.cli("resume", "--token", self.old["token"], ok=False)
        state = self.p.status()
        self.assertEqual(state["phase"], "paused")
        self.assertNotIn("audit", state)
        self.assertNotIn("finding", state)
        self.assertNotIn("install", state["tasks"])
        self.assertEqual(state["answers"], self.old["answers"])
        self.assertEqual(self.p.log.read_text(), "")
        self.assertEqual(json.loads(self.path.read_text()), self.old)
        self.assertEqual(patch.read_text(), "unintegrated")
        self.p.git("merge-base", "--is-ancestor", self.old["tip"], state["tip"])
        self.p.git("merge-base", "--is-ancestor", "HEAD", state["tip"])

    def test_failed_recheck_then_reviewed_correction(self):
        check = self.p.root / "check.py"
        check.write_text(check.read_text() + """
if name == 'report' and Path('parser').read_text() == 'fixed' and Path('report').read_text() != 'fixed':
    sys.exit('Use the corrected value')
""")
        self.commit(self.plan.read_text())
        args = ("--reason", "protected:check.py", "verify parser and report agree")
        self.approve(self.preview(*args), *args)
        self.p.cli("resume", ok=False)
        blocked = self.p.status()
        self.assertEqual(blocked["phase"], "blocked")
        self.assertIn("Use the corrected value", blocked["tasks"]["report"]["finding"])
        events = self.p.log.read_text()
        self.assertLess(events.index("reviewer parser"), events.index("check report"))
        self.assertNotIn("coder report", events)
        self.assertNotIn("reviewer audit", events)
        self.p.cli("resume")
        result = self.p.status()
        self.assertEqual(result["phase"], "ready")
        self.assertEqual(self.p.git("show", result["ref"] + ":report"), "fixed")
        self.assertIn("reviewer report", self.p.log.read_text())
        self.assertIn("reviewer audit", self.p.log.read_text())

    def test_repeated_revision_existing_code_and_audit_recovery(self):
        self.approve(self.preview())
        self.p.cli("resume")
        first = self.p.status()
        self.p.log.write_text("")
        self.commit(self.plan.read_text().replace("Use the corrected value", "Use the corrected value again"))
        self.approve(self.preview())
        prepared = self.p.status()
        self.assertNotEqual(first["ref"], prepared["ref"])
        fail = self.p.root.parent / "fail"
        fail.touch()
        self.p.cli("resume", ok=False)
        self.assertEqual(self.p.status()["phase"], "blocked")
        fail.unlink()
        self.p.cli("resume")
        result = self.p.status()
        self.assertEqual(result["phase"], "ready")
        self.assertEqual(result["tip"], prepared["tip"])
        self.assertEqual(self.p.git("rev-parse", first["ref"]), first["tip"])
        events = self.p.log.read_text()
        self.assertEqual(events.count("reviewer parser"), 1)
        self.assertNotIn("coder report", events)
        self.assertNotIn("coder install", events)
        self.assertEqual(events.count("reviewer audit"), 1)

    def test_interrupted_publication_retries_only_identical_preparation(self):
        token = self.preview()
        obstacle = self.directory / "active.tmp"
        obstacle.mkdir()
        self.approve(token, ok=False)
        self.assert_original()
        prepared = json.loads((self.directory / token / "state.json").read_text())
        obstacle.rmdir()
        self.approve(token)
        self.assertEqual(self.p.status(), prepared)

    def test_revision_before_resume_preserves_pending_work(self):
        self.approve(self.preview())
        self.commit(self.plan.read_text() + "\n# further clarification\n")
        data = json.loads(self.p.cli("replan", "--json"))
        self.assertEqual(data["impact"], dict(parser="reopen", report="recheck", install="keep"))
        self.approve(data["token"])
        self.assertEqual(self.p.log.read_text(), "")
        self.commit(self.plan.read_text().split('[[tasks]]')[0] + """
[[tasks]]
owns = ["install"]
id = "install"
goal = "Write the file"
checks = ["install"]
""")
        data = json.loads(self.p.cli("replan", "--json"))
        for key in ("task:parser", "task:report"):
            self.assertIn("retain", data["required_reasons"][key])
        self.assertNotIn("token", data)
        self.approve("", ok=False)
