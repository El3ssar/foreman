"""Use the raw CLI so draft inspections never acquire review implicitly."""
import json
import unittest

from kit import design, engine, plan, replan
from tests import test_outcome_links, test_pilot, test_review_contract


class DesignReview(unittest.TestCase):
    def setUp(self):
        p = self.p = test_review_contract.ReviewContract()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.directory = engine.common(p.root)

    def draft(self):
        return json.loads(self.p.cli("preview", *self.p.opts, "--json"))

    def test_reviewed_prerequisite_revision_keeps_answers_and_work(self):
        project = test_outcome_links.OutcomeLinks()
        self.addCleanup(project.doCleanups)
        project.setUp()
        p = project.p
        release = p.script_reviewer("if name == 'one': verdict = 'blocked'")
        p.cli(*project.launch(), ok=False)
        self.assertIn("one", p.status()["questions"])
        release()
        reply = "Keep the existing layout"
        p.cli("resume", "--answer", "one", reply)
        before = p.status()
        self.assertEqual(before["phase"], "ready")
        directory = engine.common(p.root)
        fresh = json.loads(p.cli("preview", *p.providers, "--rounds", "1", "--json", draft=True))
        self.assertEqual(fresh["token"], before["token"])
        self.assertEqual(fresh["design_review"]["verdict"], "pass")
        original = {f: f.read_bytes() for f in (directory / "design").glob("*.json")}
        p.git("switch", "-qc", "codex/extend-evidence")
        (p.root / "prior.txt").write_text("Prepared example")
        project.plan.write_text(project.source.replace(
            'protected = ["check.py"]', 'protected = ["check.py", "prior.txt"]'
        ).replace('first=["check.py"]', 'first=["check.py","prior.txt"]'))
        p.git("add", ".")
        p.git("commit", "-qm", "Extend prerequisite evidence")
        proposal = json.loads(p.cli("replan", "--json"))
        self.assertEqual(proposal["impact"], {"one": "recheck"})
        self.assertEqual(proposal["previous_answers"], [["one", reply]])
        self.assertEqual(proposal["discarded_answers"], [])
        self.assertEqual(proposal["design_review"]["verdict"], "pass")
        p.cli("replan", "--approve", proposal["token"])
        p.cli("resume")
        ready = p.status()
        self.assertEqual(ready["phase"], "ready")
        self.assertEqual(ready["answers"], [["one", reply]])
        self.assertEqual(ready["edits"], before["edits"])
        self.assertEqual(p.git("show", ready["tip"] + ":one"), "initial")
        self.assertEqual(p.git("rev-parse", before["ref"]), before["tip"])
        self.assertEqual(p.log.read_text().splitlines().count("coder one"), 1)
        self.assertEqual(p.log.read_text().splitlines().count("reviewer audit"), 2)
        revision = ready["revision"]
        self.assertEqual(design.evidence(directory, design.binding(revision), revision),
                         proposal["design_review"])
        self.assertEqual({f: f.read_bytes() for f in original}, original)

    def test_scripted_draft_inspection(self):
        pilot = test_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        run = pilot.prepare("one")
        log = pilot.root.parent / "design-events"
        self.assertEqual(log.read_text().splitlines(), ["design"])
        draft = json.loads(pilot.cli("preview", *pilot.providers, "--json", draft=True))
        self.assertNotIn("token", draft)
        pilot.cli(*run)
        pilot.git("switch", "-qc", "planning")
        plan_file = pilot.root / ".milestone/plan.toml"
        plan_file.write_text(plan_file.read_text().replace("Write the file", "Write one"))
        pilot.git("commit", "-qam", "Clarify task")
        draft = json.loads(pilot.cli("replan", "--json", draft=True))
        self.assertFalse(draft["missing_reasons"])
        self.assertNotIn("token", draft)
        self.assertEqual(log.read_text().splitlines(), ["design"])
        self.assertTrue(json.loads(pilot.cli("replan", "--json"))["token"])
        self.assertEqual(log.read_text().splitlines(), ["design", "design"])

    def test_direct_bypass(self):
        p = self.p
        data = self.draft()
        self.assertNotIn("token", data)
        self.assertIn("--review-design", data["next_action"])
        spec = plan.load(p.root)
        token, _ = engine.approved(p.root, spec, data["options"])
        with engine.lock(p.root) as directory, self.assertRaises(engine.Stop):
            engine.start(p.root, directory, spec, data["options"], token)
        p.cli("run", *p.opts, "--approve", token, ok=False)
        self.assertFalse(p.calls())
        run = p.approved()
        self.assertEqual(run[-1], token)
        next((self.directory / "design").glob("*.json")).unlink()
        p.cli(*run, ok=False)
        self.assertNotIn("token", self.draft())
        self.assertEqual(p.calls(), ["reviewer"])

    def test_retry_revalidates_reviewer_and_evidence(self):
        p = self.p
        p.cli(*p.approved())
        before = p.calls()
        reviewer = p.home / "reviewer"
        original = reviewer.read_text()
        reviewer.write_text(original + "\n# Different executable\n")
        p.cli("verify", ok=False)
        reviewer.write_text(original)
        receipt = next((self.directory / "design").glob("*.json"))
        receipt.unlink()
        p.cli("resume", ok=False)
        self.assertEqual(before, p.calls())
        p.review()
        p.cli("verify")
        self.assertEqual(p.calls().count("coder"), 1)
        self.assertEqual(p.calls()[-1], "reviewer")

    def test_missing_context_cannot_downgrade_owned_plan(self):
        p = self.p
        p.cli(*p.approved())
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        state.pop("design_context")
        engine.save(path, state)
        before = p.calls()
        for args in (["resume"], ["verify"], ["repair", "--owns", "answer"]):
            p.cli(*args, ok=False)
        p.git("switch", "-qc", "planning")
        p.cli("replan", "--review-design", ok=False)
        self.assertEqual(p.calls(), before)
        self.assertEqual(p.git("rev-parse", state["ref"]), state["tip"])
        self.assertEqual(json.loads(path.read_text()), state)

    def test_unrelated_approvals(self):
        p = self.p
        p.cli(*p.approved())
        capabilities = p.plan.with_name("capabilities.toml")
        original = capabilities.read_text()
        capabilities.write_text(original + '\nextra="Other work"\n')
        p.cli("approve", "map", p.cli("map").split()[-1])
        p.cli("approve", "roadmap", p.cli("roadmap").split()[-1])
        capabilities.write_text(original)
        p.cli("preview", *p.opts, ok=False)
        p.cli("verify")
        self.assertEqual(p.calls().count("coder"), 1)
        path = self.directory / "approvals.json"
        records = json.loads(path.read_text())
        records.pop("previous")
        path.write_text(json.dumps(records))
        before = p.calls()
        p.cli("verify", ok=False)
        self.assertEqual(before, p.calls())

    def test_review_unchanged_plan_after_update(self):
        p = self.p
        for label in ("prior-plan", "prior-candidate"):
            (p.root / label).write_text("repository file")
        p.commit()
        p.cli(*p.approved())
        reviewer = p.home / "reviewer"
        reviewer.write_text(reviewer.read_text().replace("sys.stdin.read()", """
prompt = sys.stdin.read()
if prompt.startswith('FOREMAN DESIGN REVIEW'):
    assert Path('prior-plan').read_text() == Path('prior-candidate').read_text() == 'repository file'
    assert Path('../prior-plan/.milestone/plan.toml').is_file()
    assert Path('../prior-candidate/answer').read_text() == '42'
"""))
        p.cli("verify", ok=False)
        p.git("switch", "-qc", "refresh-review")
        draft = json.loads(p.cli("replan", "--json"))
        self.assertNotIn("token", draft)
        reviewed = json.loads(p.cli("replan", "--review-design", "--json"))
        self.assertEqual(reviewed["changes"]["files"], [])
        self.assertEqual(reviewed["impact"], {"compute": "keep"})
        p.cli("resume", ok=False)
        p.cli("replan", "--approve", reviewed["token"])
        p.cli("resume")
        self.assertEqual(json.loads(p.cli("status", "--json"))["phase"], "ready")
        self.assertEqual(p.calls().count("coder"), 1)

    def revise(self):
        p = self.p
        p.cli(*p.approved())
        p.git("switch", "-qc", "planning")
        p.plan.write_text(p.plan.read_text().replace("Return forty-two", "Return exactly 42"))
        p.commit()
        return ["replan", "--reason", "goal", "Clarify exact value"]

    def test_revision(self):
        p = self.p
        args = self.revise()
        (p.home / "reject").touch()
        p.cli(*args, "--review-design", ok=False)
        self.assertNotIn("token", json.loads(p.cli(*args, "--json")))
        (p.home / "reject").unlink()
        p.plan.write_text(p.plan.read_text().replace("Write the answer", "Write 42 without a newline"))
        p.commit()
        data = json.loads(p.cli(*args, "--review-design", "--json"))
        self.assertIn("answer", data["retained_files"])
        p.cli(*args, "--approve", data["token"], "--review-design", ok=False)
        p.cli(*args, "--approve", data["token"])
        reviewer = p.home / "reviewer"
        original = reviewer.read_text()
        reviewer.write_text(original + "\n# Changed after approval\n")
        before = p.calls()
        p.cli("resume", ok=False)
        self.assertEqual(before, p.calls())
        reviewer.write_text(original)
        p.cli("resume")
        self.assertEqual(json.loads(p.cli("status", "--json"))["phase"], "ready")

    def test_changed_reasons(self):
        p = self.p
        args = self.revise()
        token = json.loads(p.cli(*args, "--review-design", "--json"))["token"]
        args[-1] = "New interpretation"
        p.cli(*args, "--approve", token, ok=False)
        self.assertNotIn("token", json.loads(p.cli(*args, "--json")))
        from types import SimpleNamespace
        with engine.lock(p.root) as directory:
            data = replan.proposal(p.root, directory, SimpleNamespace(
                reason=[("goal", args[-1])], recheck=[], check_file=[]))
            with self.assertRaises(engine.Stop):
                replan.apply(p.root, directory, data, design.digest(data)[:16])
        new = json.loads(p.cli(*args, "--review-design", "--json"))["token"]
        self.assertNotEqual(token, new)
        p.cli(*args, "--approve", new)

    def test_malformed(self):
        p = self.p
        reviewer = p.home / "reviewer"
        original = reviewer.read_text()
        for reply in ('{"verdict":"blocked","message":"Missing example"}',
                      '{"verdict":"revise","verdict":"pass","message":"ambiguous"}',
                      '{"verdict":"pass","message":""}', 'pass'):
            reviewer.write_text(original.split("print(json.dumps")[0] + f"print({reply!r})\n")
            p.review(ok=False)
            self.assertNotIn("token", self.draft())
        reviewer.write_text(original)
        run = p.approved()
        receipt = next((self.directory / "design").glob("*.json"))
        receipt.write_text(receipt.read_text().replace("Check the answer", "Altered"))
        self.assertNotIn("token", self.draft())
        p.cli(*run, ok=False)
        receipt.write_text("{")
        p.cli(*run, ok=False)
        self.assertNotIn("coder", p.calls())

    def test_review_race(self):
        p = self.p
        reviewer = p.home / "reviewer"
        reviewer.write_text(reviewer.read_text() +
                            f"Path({str(p.plan)!r}).open('a').write('\\n# changed')\n")
        original = p.plan.read_text()
        p.review(ok=False)
        p.plan.write_text(original)
        self.assertNotIn("token", self.draft())
        self.assertEqual(p.calls(), ["reviewer"])
        reviewer.write_text(reviewer.read_text() + f"""
import subprocess
subprocess.run(['git', 'commit', '-qam', 'Change proposal during review'],
               cwd={str(p.root)!r}, check=True)
""")
        p.review(ok=False)
        self.assertNotEqual(p.git("rev-parse", "HEAD"), p.base)
        self.assertEqual(p.git("status", "--porcelain"), "")
        self.assertNotIn("token", self.draft())
        self.assertEqual(p.calls(), ["reviewer", "reviewer"])

    def test_lead_handoff(self):
        p = self.p
        reviewer = p.home / "reviewer"
        prompt = p.home / "design-prompt"
        reviewer.write_text(reviewer.read_text().replace(
            "sys.stdin.read()", "(home / 'design-prompt').write_text(sys.stdin.read())"))
        (p.home / "reject").touch()
        p.review(ok=False)
        status = json.loads(p.cli("status", "--json"))
        self.assertIn("Check the answer", status["message"])
        self.assertIn("--review-design", status["next_action"])
        self.assertIn("Check the answer", self.draft()["design_review"]["message"])
        self.assertEqual(p.calls(), ["reviewer"])
        (p.home / "reject").unlink()
        p.plan.write_text(p.plan.read_text().replace("Write the answer", "Write exactly 42"))
        p.commit()
        self.assertEqual(json.loads(p.review())["design_review"]["verdict"], "pass")
        self.assertIn('Prior finding to verify: "Check the answer, not just existence"', prompt.read_text())
        p.review()
        self.assertIn('Prior finding to verify: ""', prompt.read_text())
        self.assertEqual(p.calls(), ["reviewer"] * 3)
