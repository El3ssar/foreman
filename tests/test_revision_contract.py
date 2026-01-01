"""Public acceptance examples. Scripted workers only, in a disposable repository."""
import json
import unittest

from tests import test_pilot


class Revision(unittest.TestCase):
    def setUp(self):
        p = self.p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.prepare("parser", "report", "install")
        self.plan = p.root / ".milestone/plan.toml"
        self.plan.write_text(self.plan.read_text().replace(
            'id = "report"', 'id = "report"\nafter = ["parser"]'
        ))
        p.git("commit", "-qam", "Report consumes parser")
        p.base = p.git("rev-parse", "HEAD")
        token = json.loads(p.cli("preview", *p.providers, "--json"))["token"]
        p.cli("run", *p.providers, "--approve", token)
        self.old = p.status()
        self.assertEqual(self.old["phase"], "ready")
        p.git("switch", "-qc", "codex/revise")
        self.plan.write_text(self.plan.read_text().replace(
            "Write the file", "Use the corrected value", 1
        ))
        p.git("commit", "-qam", "Apply the owner answer to parser only")
        p.log.write_text("")

    def test_preview(self):
        p = self.p
        proposal = json.loads(p.cli("replan", "--json"))
        self.assertEqual(proposal["impact"], {
            "parser": "reopen", "report": "recheck", "install": "keep"
        })
        self.assertTrue(proposal["token"])
        self.assertEqual(p.log.read_text(), "")
        self.assertEqual(p.git("rev-parse", self.old["ref"]), self.old["tip"])

    def test_revision(self):
        p = self.p
        token = json.loads(p.cli("replan", "--json"))["token"]
        p.git("commit", "--allow-empty", "-qm", "Different base")
        p.cli("replan", "--approve", token, ok=False)
        token = json.loads(p.cli("replan", "--json"))["token"]
        p.cli("replan", "--approve", token)
        self.assertEqual(p.log.read_text(), "")
        p.cli("resume")
        result = p.status()
        self.assertEqual(result["phase"], "ready")
        self.assertNotEqual(result["ref"], self.old["ref"])
        self.assertEqual(p.git("rev-parse", self.old["ref"]), self.old["tip"])
        self.assertEqual(p.git("show", result["ref"] + ":parser"), "fixed")
        self.assertEqual(p.git("show", result["ref"] + ":install"), "initial")
        events = p.log.read_text().splitlines()
        self.assertIn("check report", events)
        self.assertIn("reviewer audit", events)
        self.assertNotIn("coder install", events)
        self.assertNotIn("coder report", events)
