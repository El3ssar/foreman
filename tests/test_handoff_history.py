"""Exercise handoff through independent CLI invocations in disposable projects."""
import json
import unittest

from tests import test_pilot


class History(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.run_args = p.prepare("one")
        self.directory = p.root / ".git/milestone-kit"
        self.plan = p.root / ".milestone/plan.toml"
        self.roadmap = self.plan.with_name("roadmap.toml")

    def ready(self):
        self.p.cli(*self.run_args)
        self.state = self.p.status()
        self.path = self.directory / self.state["token"] / "state.json"
        return self.state["tip"]

    def status(self):
        return json.loads(self.p.cli("status", "--json"))

    def test_merge_legacy_and_later_plan(self):
        p = self.p
        tip = self.ready()
        self.state.pop("outcome")
        self.path.write_text(json.dumps(self.state))
        p.git("merge", "--no-ff", "-qm", "Deliver pilot", tip)
        p.git("branch", "-d", self.state["ref"].removeprefix("refs/heads/"))
        self.plan.write_text(self.plan.read_text().replace("pilot", "other").replace("Deliver", "New goal"))
        p.git("commit", "-qam", "Draft next plan")
        snapshot = self.path.read_bytes()
        plain = p.cli("status")
        self.assertIn("Deliver", plain)
        self.assertIn("Different plan on disk: other", plain)
        self.assertIn("New goal", plain)
        self.assertIn("audit passed", plain)
        self.assertNotIn(self.state["token"], plain)
        self.assertEqual(self.status()["phase"], "landed")
        self.assertEqual(self.path.read_bytes(), snapshot)

    def test_contradictions_and_unfinished_work(self):
        p = self.p
        tip = self.ready()
        p.git("merge", "--ff-only", tip)
        original = self.path.read_bytes()
        for delta in (dict(phase="paused"), dict(audit=None), dict(phase="blocked"),
                      dict(audit=dict(self.state["audit"], head=p.base)),
                      dict(audit=dict(self.state["audit"], verdict="revise")),
                      dict(audit=dict(self.state["audit"], checks=[])),
                      dict(questions={"one": {"role": "coder", "message": "Decide"}})):
            with self.subTest(delta=delta):
                self.path.write_text(json.dumps(dict(self.state, **delta)))
                self.assertEqual(self.status()["phase"], "stale")
        self.path.write_bytes(original)
        p.git("update-ref", self.state["ref"], p.base)
        self.assertEqual(self.status()["phase"], "stale")

    def test_equal_tree_and_detached_tip(self):
        p = self.p
        tip = self.ready()
        p.git("merge", "--squash", tip)
        p.git("commit", "-qm", "Same tree")
        self.assertEqual(self.status()["phase"], "stale")
        p.git("switch", "--detach", tip)
        self.assertEqual(self.status()["phase"], "stale")

    def test_planning_choices_active_hold_and_second_delivery(self):
        p = self.p
        before = p.cli("status")
        self.assertIn("Deliver", before)
        self.assertIn("milestone preview", before)
        self.assertFalse(p.log.exists())
        p.git("merge", "--ff-only", self.ready())
        with self.roadmap.open("a") as stream:
            for name, deps in (("local", ["pilot"]), ("research", ["pilot"]),
                               ("assessment", ["local", "research"])):
                stream.write(f'\n[[milestones]]\nid="{name}"\ngoal="Perform {name}"\n'
                             f'areas=["example"]\nafter={json.dumps(deps)}\n')
        self.assertIn("Review milestone roadmap", p.cli("status"))
        p.cli("approve", "roadmap", p.cli("roadmap").split()[-1])
        choices = p.cli("status")
        self.assertIn("local, research", choices)
        self.assertNotIn("assessment", choices)
        self.assertIn("Ask the owner", choices)
        p.cli("interview", "local")
        self.plan.write_text(self.plan.read_text().replace("pilot", "local")
                             .replace("Deliver", "Perform local").replace("one", "two")
                             + '\n[prerequisites]\npilot=["check.py"]\n')
        p.git("commit", "-qam", "Plan local")
        self.assertIn("milestone preview", p.cli("status"))
        coder = p.root.parent / "coder"
        original = coder.read_text()
        coder.write_text(original.replace("verdict = 'done'", "verdict = 'blocked'"))
        token = json.loads(p.cli("preview", *p.providers, "--json"))["token"]
        p.cli("run", *p.providers, "--approve", token, ok=False)
        held = p.cli("status")
        self.assertIn("Landed pilot", held)
        self.assertIn("Owner question two", held)
        self.assertIn("resume --answer two", held)
        self.assertEqual(held.count("Next:"), 1)
        self.assertNotIn("milestone preview", held)
        coder.write_text(original)
        p.cli("resume", "--answer", "two", "Keep this value")
        p.git("merge", "--ff-only", self.status()["tip"])
        self.assertEqual({i["id"] for i in self.status()["landed"]}, {"pilot", "local"})
        plain = p.cli("status")
        self.assertIn("Keep this value", plain)
        self.assertIn("milestone interview research", plain)
        self.assertNotIn("assessment", plain)
