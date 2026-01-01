"""Owner summaries and private coordinator receipts in a disposable project."""
import json
import subprocess

from tests import test_foreman_release as release, test_pilot


class Conversation(release.Project):
    def setUp(self):
        super().setUp()
        release.Setup.configure_setup(self)
        release.Goals.configure(self, prerequisite=True)
        self.plan.write_text(self.plan.read_text() + '\n[prerequisites]\nfirst=["check.py"]\n')
        self.commit()

    def review(self, *args):
        data = json.loads(self.p.cli(*args, "--json"))
        plain = self.p.cli(*args)
        self.assertNotIn(data["token"], plain)
        self.assertEqual(plain.count("Next:"), 1)
        for phrase in ("Approved goal: Deliver", "Commitment value: Write one",
                       "Prerequisite first: check.py", "Task one: Write the file",
                       "Acceptance accept:", "prepare.py probe", "prepare.py install",
                       "Bound inputs: prepare.py", "Restore access", "network"):
            self.assertIn(phrase, plain)
        return data

    def test_missing_dependency_recovery(self):
        opts = [*self.p.providers, "--rounds", "1"]
        data = self.review("preview", *opts)
        self.assertFalse(self.calls.exists())
        self.fail.touch()
        self.p.cli("run", *opts, "--approve", data["token"], ok=False)
        status = self.p.cli("status")
        self.assertIn("Coverage: Linked, meaning unverified", status)
        self.assertIn("Restore access", status)
        self.assertIn("milestone resume", status)
        self.assertEqual(status.count("Next:"), 1)
        self.assertFalse(self.p.log.exists())
        self.fail.unlink()
        self.p.cli("resume")
        self.assertEqual(self.p.status()["phase"], "ready")
        self.assertEqual(self.p.log.read_text().splitlines().count("reviewer audit"), 1)

    def test_revision_drift_stops_before_setup(self):
        self.p.cli(*self.launch())
        calls = self.calls.read_text()
        self.p.git("switch", "-qc", "codex/revise")
        source = self.plan.read_text()
        self.plan.write_text(source.replace("Restore access", "Restore access to mirror"))
        self.commit()
        self.review("replan")
        self.plan.write_text(source.split("[coverage.value]")[0] +
                             '\n[[tasks]]\nid="extra"\nowns=["extra"]\ngoal="Publish"\nchecks=["one"]\n')
        self.commit()
        for command in ("preview", "replan"):
            result = subprocess.run([test_pilot.CLI, command], cwd=self.p.root,
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            for problem in ("Missing prerequisite evidence: first", "Uncovered commitments: value",
                            "Unassigned tasks: extra"):
                self.assertIn(problem, result.stderr)
        self.assertEqual(self.calls.read_text(), calls)
