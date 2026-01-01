"""Recovery boundaries for coordinator diagnostics and rejected drafts."""
import json
from pathlib import Path
import shutil
from unittest.mock import patch

from kit import engine
from tests import test_foreman_release


class Recovery(test_foreman_release.Project):
    def setUp(self):
        super().setUp()
        test_foreman_release.Setup.configure_setup(self)
        self.coder = Path(self.p.providers[1])

    def test_first_prompt_after_setup_failure(self):
        capture = self.p.root.parent / "prompt"
        self.coder.write_text(self.coder.read_text() + f"\nPath({str(capture)!r}).write_text(prompt)\n")
        self.fail.touch()
        self.p.cli(*self.launch(), ok=False)
        finding = self.p.status()["tasks"]["one"]["finding"]
        self.assertIn("Restore access", finding)
        self.assertFalse(capture.exists())
        self.fail.unlink()
        self.p.cli("resume")
        prompt = capture.read_text()
        for private in ("Readiness", "Required probe", "Restore access", "Log:", finding.split("Log: ")[-1]):
            self.assertNotIn(private, prompt)
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 1)

    def test_setup_retry_preserves_prior_defect(self):
        original = self.coder.read_text()
        self.coder.write_text(original + "\nPath('prepare.py').write_text('pass')\n")
        self.p.cli(*self.launch(), ok=False)
        defect = self.p.status()["tasks"]["one"]["finding"]
        self.assertIn("Changed approved inputs: prepare.py", defect)
        self.coder.write_text(original + f"\nassert {defect!r} in prompt and 'Restore access' not in prompt\n")
        self.fail.touch()
        self.p.cli("resume", ok=False)
        self.assertEqual(self.p.status()["tasks"]["one"]["failure_kind"], "readiness")
        self.fail.unlink()
        self.p.cli("resume")
        self.assertEqual(self.p.status()["phase"], "ready")

    def test_resumed_bundle_restores_input_before_correction(self):
        p = self.p
        self.coder.write_text(self.coder.read_text() + """
if 'Changed approved inputs: prepare.py' in prompt:
    assert 'sys.argv' in Path('prepare.py').read_text()
else:
    Path('prepare.py').write_text('raise RuntimeError')
    Path('.ready').unlink()
""")
        preview = json.loads(p.cli("preview", *p.providers, "--rounds", "2", "--json"))
        spec, options = preview["milestone"], preview["options"]
        with engine.lock(p.root) as directory:
            path = engine.start(p.root, directory, spec, options, preview["token"])
            with patch.object(engine, "guard", side_effect=engine.Stop("interrupted")) as guard:
                self.assertEqual(engine.drive(p.root, path, spec), 2)
            work = guard.call_args.args[0]
            self.addCleanup(shutil.rmtree, work.parent, ignore_errors=True)
        self.assertEqual(p.status()["tasks"]["one"]["step"], "bundle")

        # A genuine outage during correction must leave the bundle resumable.
        self.fail.touch()
        p.cli("resume", ok=False)
        task = p.status()["tasks"]["one"]
        self.assertEqual(task["step"], "bundle")
        self.assertIn("Restore access", task["finding"])
        self.assertEqual(self.calls.read_text().splitlines(), ["setup", "setup"])
        self.fail.unlink()
        p.cli("resume")
        state = p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["tasks"]["one"]["rounds"], 2)
        self.assertEqual(p.log.read_text().splitlines().count("coder one"), 2)


class Coverage(test_foreman_release.Project):
    def test_added_task_without_commitments_is_unverified(self):
        self.plan.write_text(self.plan.read_text() +
                             '\n[[tasks]]\nid="extra"\nowns=["extra"]\ngoal="Publish"\nchecks=["one"]\n')
        self.commit()
        preview = self.p.cli("preview", *self.p.providers)
        self.assertIn("extra  Publish", preview)
        self.assertIn("Coverage: Unverified (no approved commitments)", preview)
