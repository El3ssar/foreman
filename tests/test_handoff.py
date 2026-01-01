"""Fresh coordinator processes must distinguish landed work from drift."""
import json
import unittest

from tests import test_pilot


class Handoff(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.cli(*p.prepare("one"))
        self.ready = p.status()
        self.assertEqual(self.ready["phase"], "ready")
        self.calls = p.log.read_bytes()

    def test_landed_release(self):
        p = self.p
        p.git("merge", "--ff-only", self.ready["tip"])
        before = next((p.root / ".git/milestone-kit").glob("*/state.json"))
        original = before.read_bytes()
        plain = p.cli("status")
        state = json.loads(p.cli("status", "--json"))
        self.assertEqual(state["phase"], "landed")
        self.assertIn("landed", plain.lower())
        self.assertIn("Deliver", plain)
        self.assertIn("Next:", plain)
        self.assertNotIn(self.ready["token"], plain)
        self.assertEqual(state["audit"], self.ready["audit"])
        self.assertEqual(before.read_bytes(), original)
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_bytes(), self.calls)

    def test_unrelated_commit(self):
        p = self.p
        p.git("commit", "--allow-empty", "-qm", "Other work")
        self.assertEqual(json.loads(p.cli("status", "--json"))["phase"], "stale")
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_bytes(), self.calls)

    def test_candidate_checkout_is_not_integration(self):
        p = self.p
        p.git("switch", self.ready["ref"].removeprefix("refs/heads/"))
        self.assertNotEqual(json.loads(p.cli("status", "--json"))["phase"], "landed")

    def test_later_planning_work(self):
        p = self.p
        p.git("merge", "--ff-only", self.ready["tip"])
        plan = p.root / ".milestone/plan.toml"
        plan.write_text(plan.read_text() + "\n# Next planning session\n")
        p.git("commit", "-qam", "Planning notes")
        for i in range(2):
            p.git("commit", "--allow-empty", "-qm", f"Later work {i}")
        state = json.loads(p.cli("status", "--json"))
        self.assertEqual(state["phase"], "landed")
        self.assertEqual(state["tip"], self.ready["tip"])
        plain = p.cli("status")
        self.assertIn("Next:", plain)
        self.assertNotIn("restore", plain.lower())
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_bytes(), self.calls)
