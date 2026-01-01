"""Approved links and independent review in a disposable pilot."""
import json
from pathlib import Path
import subprocess


from kit import engine, plan
from tests import test_foreman_release, test_pilot


class LegacyCheckpoint(test_foreman_release.Project):
    def start_legacy(self):
        # A saved document only. Never authorize or run this plan.
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.cli("init")
        folder = p.root / ".milestone"
        (folder / "capabilities.toml").write_text('[areas]\nexample="Demo"\n')
        p.cli("approve", "map", p.cli("map").split()[-1])
        (folder / "roadmap.toml").write_text(
            '[[milestones]]\nid="first"\ngoal="Prepare"\nareas=["example"]\n'
            '[[milestones]]\nid="pilot"\ngoal="Deliver"\nareas=["example"]\nafter=["first"]\n')
        p.cli("approve", "roadmap", p.cli("roadmap").split()[-1])
        p.cli("interview", "pilot")
        (folder / "plan.toml").write_text(
            'id="pilot"\ngoal="Deliver"\nacceptance=["accept"]\nprotected=["check.py"]\n'
            '[checks]\none=["python3","check.py","one"]\naccept=["python3","check.py","accept"]\n'
            '[[tasks]]\nid="one"\ngoal="Write the file"\nchecks=["one"]\n')
        p.git("add", ".")
        p.git("commit", "-qm", "Legacy input without file assignments or prerequisite evidence")
        p.base = p.git("rev-parse", "HEAD")
        directory = engine.common(p.root)
        token = "1" * 16
        state = dict(id="pilot", phase="initializing", token=token, base=p.base, tip=p.base,
                     ref="refs/heads/codex/milestone-pilot-" + token, plan=engine.fingerprint(p.root),
                     tasks={}, events=[], options=dict(coder=p.providers[1], reviewer=p.providers[3],
                                                      pairs=1, rounds=1, timeout=None, check_timeout=900))
        (directory / token).mkdir()
        engine.save(directory / token / "state.json", state)
        engine.save(directory / "active.json", token)

        def evidence():
            return {f: f.read_bytes() for f in directory.rglob("*") if f.is_file()}

        before = evidence()
        refs = p.git("show-ref")
        for command, reason in (("preview", "missing owns"), ("resume", "original approved driver")):
            refusal = subprocess.run([test_pilot.CLI, command], cwd=p.root,
                                     capture_output=True, text=True, timeout=60)
            self.assertNotEqual(refusal.returncode, 0)
            self.assertIn(reason, refusal.stderr)
            self.assertEqual(p.git("show-ref"), refs)
            self.assertEqual(evidence(), before)
        status = p.status()
        self.assertEqual(status["tip"], state["tip"])
        self.assertIn("fresh reviewed plan", status["next_action"])
        self.assertIn("Coverage and readiness unverified", p.cli("status"))
        self.assertEqual(p.git("show-ref"), refs)
        self.assertFalse(p.log.exists())
        self.assertFalse((p.root.parent / "design-events").exists())
        self.assertEqual(evidence(), before)

    def reviewed_project(self):
        test_foreman_release.Goals.configure(self, prerequisite=True)
        # Missing links can be described for inspection, never approved for execution.
        row = json.loads(self.p.cli("interview", "pilot"))
        coverage = plan.outcome(plan.load(self.p.root), row, strict=False)["coverage"]
        self.assertIn("Unverified", coverage)
        self.assertIn("Missing prerequisite evidence: first", coverage)
        refusal = subprocess.run([test_pilot.CLI, "preview"], cwd=self.p.root,
                                 capture_output=True, text=True, timeout=60)
        self.assertNotEqual(refusal.returncode, 0)
        self.assertIn("Missing prerequisite evidence: first", refusal.stderr)
        (self.p.root / "proof").write_text("Preparation complete")
        self.plan.write_text(self.plan.read_text().replace(
            'protected = ["check.py"]', 'protected = ["check.py", "proof"]')
            + '\n[prerequisites]\nfirst=["check.py"]\n')
        self.commit()
        restore = self.p.script_reviewer("if name == 'one': verdict = 'blocked'")
        self.p.cli(*self.launch(), ok=False)
        self.assertEqual(list(self.p.status()["questions"]), ["one"])
        restore()
        self.p.cli("resume", "--answer", "one", "Keep the existing layout")
        self.assertEqual(self.p.status()["phase"], "ready")

    def test_resume_dependent_milestone_without_evidence(self):
        self.start_legacy()
        reviewer = Path(self.p.providers[3])
        reviewer.write_text(reviewer.read_text().replace("task = re.search", """
assert '"first": ["check.py"]' in prompt and 'Missing prerequisite evidence' not in prompt
task = re.search"""))
        self.reviewed_project()
        self.p.cli("verify")
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 1)

    def test_adding_prerequisite_evidence_keeps_work_and_answers(self):
        self.start_legacy()
        self.reviewed_project()
        answers = [["one", "Keep the existing layout"]]
        self.assertEqual(self.p.status()["answers"], answers)
        self.p.git("switch", "-qc", "codex/add-evidence")
        self.plan.write_text(self.plan.read_text().replace(
            'first=["check.py"]', 'first=["check.py", "proof"]'))
        self.p.git("commit", "-qam", "Link additional prerequisite evidence")
        proposal = json.loads(self.p.cli("replan", "--json"))
        self.assertEqual(proposal["impact"], {"one": "recheck"})
        self.assertEqual(proposal["discarded_answers"], [])
        self.p.cli("replan", "--approve", proposal["token"])
        self.assertEqual(self.p.status()["answers"], answers)
        self.p.cli("resume")
        state = self.p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(self.p.git("show", state["tip"] + ":one"), "initial")
        events = self.p.log.read_text().splitlines()
        self.assertEqual(events.count("coder one"), 1)
        self.assertEqual(events.count("reviewer audit"), 2)

class OutcomeLinks(test_foreman_release.Project):
    def setUp(self):
        super().setUp()
        test_foreman_release.Goals.configure(self, prerequisite=True)
        self.source = self.plan.read_text() + '\n[prerequisites]\nfirst=["check.py"]\n'
        self.plan.write_text(self.source)
        self.commit()

    def test_bad_links(self):
        for original, replacement in (
            ('acceptance=["accept"]', 'acceptance=["one"]'),
            ('tasks=["one"]', 'tasks=["absent"]'),
            ('tasks=["one"]', 'tasks=["one","one"]'),
            ('first=["check.py"]', 'first=[]'),
            ('first=["check.py"]', 'first=[".milestone/roadmap.toml"]'),
        ):
            with self.subTest(replacement):
                self.plan.write_text(self.source.replace(original, replacement))
                with self.assertRaises(ValueError):
                    plan.load(self.p.root)

    def test_wrong_keys_and_legacy_label(self):
        spec = plan.load(self.p.root)
        row = dict(id="pilot", goal="Deliver", after=["other"], commitments={"new": "New"})
        with self.assertRaisesRegex(ValueError, "other.*first.*new.*value"):
            plan.outcome(spec, row)
        del spec["coverage"]
        del row["commitments"]
        row["after"] = ["first"]
        self.assertIn("unverified", plan.outcome(spec, row)["coverage"].lower())

    def test_review_and_audit_receive_approved_wording_and_evidence(self):
        reviewer = Path(self.p.providers[3])
        reviewer.write_text(reviewer.read_text().replace("task = re.search", """
assert 'Write one' in prompt and 'plausible omissions' in prompt
assert '"first": ["check.py"]' in prompt and '"approved_goal": "Deliver"' in prompt
task = re.search"""))
        preview = json.loads(self.p.cli("preview", "--json"))["milestone"]["outcome"]
        self.assertEqual(preview["commitments"]["value"]["tasks"], {"one": "Write the file"})
        self.p.cli(*self.launch())
        self.assertIn("reviewer one", self.p.log.read_text())
        self.assertIn("reviewer audit", self.p.log.read_text())

    def test_valid_links_cannot_override_audit_finding(self):
        self.plan.write_text(self.source.replace("Write the file", "Only create an empty file"))
        self.commit()
        reviewer = Path(self.p.providers[3])
        reviewer.write_text(reviewer.read_text().replace("print(json.dumps", """
if name == 'audit' and 'Write one' in prompt and 'Only create an empty file' in prompt:
    print(json.dumps(dict(verdict='revise', message='Missing promised content')))
    sys.exit()
print(json.dumps"""))
        self.p.cli(*self.launch(), ok=False)
        state = self.p.status()
        self.assertEqual(state["rejected"], state["tip"])
        self.assertIn("Missing promised content", state["finding"])

    def test_revision_shows_reassignment_and_rejects_missing_evidence(self):
        self.p.cli(*self.launch())
        self.p.git("switch", "-qc", "codex/links")
        self.plan.write_text(self.source.replace('acceptance = ["accept"]',
                                                 'acceptance = ["accept", "one"]')
                             .replace('acceptance=["accept"]', 'acceptance=["one"]'))
        self.commit()
        proposal = json.loads(self.p.cli("replan", "--json"))
        change = proposal["changes"]["coverage"]["value"]
        self.assertEqual(change["old"]["acceptance"], ["accept"])
        self.assertEqual(change["new"]["acceptance"], ["one"])
        self.assertEqual(proposal["impact"]["one"], "recheck")
        self.assertEqual(proposal["superseded"], [])
        self.plan.write_text(self.plan.read_text().split("[prerequisites]")[0])
        self.commit()
        self.p.cli("replan", "--json", ok=False)
        # Invalid proposals cannot issue a token. Check which gate rejects approval.
        result = subprocess.run([test_pilot.CLI, "replan", "--approve", proposal["token"]],
                                cwd=self.p.root, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing prerequisite evidence: first", result.stderr)

    def test_revision_cannot_use_candidate_changes_as_prior_evidence(self):
        (self.p.root / "one").write_text("planning version")
        self.commit()
        self.p.cli(*self.launch())
        self.p.git("switch", "-qc", "codex/evidence")
        self.plan.write_text(self.source.replace('protected = ["check.py"]',
                                                 'protected = ["check.py", "one"]')
                             .replace('first=["check.py"]', 'first=["one"]'))
        self.commit()
        self.p.cli("replan", "--json", ok=False)
