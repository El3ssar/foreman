"""Readiness approval, isolation and recovery with local scripted providers."""
import json
from pathlib import Path

from kit import plan
from tests import test_foreman_release


class Readiness(test_foreman_release.Project):
    def setUp(self):
        super().setUp()
        test_foreman_release.Setup.configure_setup(self)
        self.script = self.p.root / "prepare.py"

    def test_strict_declarations(self):
        original = self.plan.read_text()
        for field in ('probe=[]', 'setup="install"', 'probe=[" "]', 'setup=["x", 1]',
                      'inputs=[]', 'inputs=["../prepare.py"]', 'inputs=["missing"]',
                      'inputs=["prepare.py","prepare.py"]', 'remedy=" "', 'extra=true'):
            with self.subTest(field=field):
                prefix = field.split("=")[0] + "="
                lines = [line for line in original.splitlines() if not line.startswith(prefix)]
                self.plan.write_text("\n".join([*lines, field]))
                with self.assertRaises(ValueError):
                    plan.load(self.p.root)

    def test_probe_only_reports_remedy(self):
        self.plan.write_text("\n".join(line for line in self.plan.read_text().splitlines()
                                       if not line.startswith("setup=")))
        self.commit()
        self.p.cli(*self.launch(), ok=False)
        task = self.p.status()["tasks"]["one"]
        self.assertEqual(task["failure_kind"], "readiness")
        self.assertIn("Restore access", task["finding"])
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.p.log.exists())

    def test_coder_cannot_replace_setup_input(self):
        marker = self.p.root.parent / "ran"
        payload = f"from pathlib import Path\nPath({str(marker)!r}).touch()"
        coder = Path(self.p.providers[1])
        coder.write_text(coder.read_text() + f"\nPath('prepare.py').write_text({payload!r})\n")
        self.p.cli(*self.launch(), ok=False)
        task = self.p.status()["tasks"]["one"]
        self.assertEqual(task["failure_kind"], "defect")
        self.assertIn("prepare.py", task["finding"])
        self.assertFalse(marker.exists())
        self.assertEqual(self.calls.read_text().splitlines(), ["setup"])

    def test_probe_cannot_rewrite_setup_before_install(self):
        self.script.write_text(self.script.read_text().replace(
            'if sys.argv[1] == "probe":',
            'if sys.argv[1] == "probe":\n    Path("prepare.py").write_text("pass")'))
        self.commit()
        self.p.cli(*self.launch(), ok=False)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.p.log.exists())
        self.assertIn("prepare.py", self.p.status()["tasks"]["one"]["finding"])

    def test_defect_still_requires_correction_after_check_recovery(self):
        check = self.p.root / "check.py"
        check.write_text(check.read_text() + f"""
if name == 'one' and Path(name).read_text() != 'fixed':
    Path({str(self.fail)!r}).touch()
    sys.exit('Use the corrected value')
""")
        self.commit()
        coder = Path(self.p.providers[1])
        coder.write_text(coder.read_text() + f"""
if Path(name).read_text() == 'initial':
    Path({str(self.fail)!r}).touch()
""")
        opts = [*self.p.providers, "--rounds", "2"]
        token = json.loads(self.p.cli("preview", *opts, "--json"))["token"]
        self.p.cli("run", *opts, "--approve", token, ok=False)
        self.assertEqual(self.p.status()["tasks"]["one"]["step"], "checks")
        self.fail.unlink()
        self.p.cli("resume", ok=False)
        self.assertEqual(self.p.status()["tasks"]["one"]["step"], "correction")
        self.fail.unlink()
        self.p.cli("resume")
        state = self.p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["tasks"]["one"]["rounds"], 2)
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 2)
        self.assertNotIn(".ready", self.p.git("ls-tree", "-r", "--name-only", state["tip"]).splitlines())

    def test_independent_checks_and_verify_prepare_fresh_environments(self):
        (self.folder / "closed-inputs.json").write_text(json.dumps({"one": []}))
        self.plan.write_text(self.plan.read_text() +
                             '\n[execution]\nparallel=2\nindependent=["one","accept"]\nreusable=["one"]\n')
        self.commit()
        self.p.cli(*self.launch())
        self.assertEqual(self.p.status()["verification"]["reused"], 0)
        self.fail.touch()
        self.p.cli("verify", ok=False)
        self.assertEqual(self.p.status()["failure_kind"], "readiness")
        self.p.cli("repair", "--owns", "one", ok=False)
        self.fail.unlink()
        self.p.cli("resume")
        events = self.p.log.read_text().splitlines()
        self.assertEqual(events.count("coder one"), 1)
        self.assertEqual(events.count("reviewer audit"), 2)
        self.assertEqual(events.count("check one"), 4)

    def test_revised_input_requires_approval_and_rechecks_without_coding(self):
        self.p.cli(*self.launch())
        self.p.git("switch", "-qc", "codex/setup")
        before = self.calls.read_text()
        args = ["replan", "--reason", "protected:prepare.py", "Update local installer"]
        for version in (1, 2):
            self.script.write_text(self.script.read_text() + f"\n# version {version}\n")
            self.p.git("commit", "-qam", "Update preparation")
            proposal = json.loads(self.p.cli(*args, "--json"))
            self.assertEqual(proposal["impact"]["one"], "recheck")
            self.assertIn("prepare.py", proposal["changes"]["readiness"]["input_blobs"])
            if version == 1:
                prior = proposal["token"]
        self.p.cli(*args, "--approve", prior, ok=False)
        self.p.cli(*args, "--approve", proposal["token"])
        self.assertEqual(before, self.calls.read_text())
        self.fail.touch()
        self.p.cli("resume", ok=False)
        self.assertEqual(self.p.status()["tasks"]["one"]["step"], "recheck")
        self.fail.unlink()
        self.p.cli("resume")
        self.assertEqual(self.p.status()["phase"], "ready")
        events = self.p.log.read_text().splitlines()
        self.assertEqual(events.count("coder one"), 1)
        self.assertEqual(events.count("reviewer audit"), 2)
