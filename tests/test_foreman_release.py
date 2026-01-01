"""Owner-facing release contracts using only local scripted providers."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

from tests import test_pilot


class Project(unittest.TestCase):
    def setUp(self):
        p = self.p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.prepare("one")
        self.folder = p.root / ".milestone"
        self.plan = self.folder / "plan.toml"

    def commit(self):
        self.p.git("add", ".")
        self.p.git("commit", "-qm", "Declare inputs")
        self.p.base = self.p.git("rev-parse", "HEAD")

    def launch(self):
        opts = [*self.p.providers, "--rounds", "1"]
        data = json.loads(self.p.cli("preview", *opts, "--json"))
        return ["run", *opts, "--approve", data["token"]]


class Goals(Project):
    def configure(self, prerequisite=False):
        road = self.folder / "roadmap.toml"
        prior = ('[[milestones]]\nid="first"\ngoal="Prepare"\nareas=["example"]\n'
                 if prerequisite else "")
        road.write_text(prior + road.read_text() + '\ncommitments={value="Write one"}\n'
                        + ('after=["first"]\n' if prerequisite else ''))
        self.p.cli("approve", "roadmap", self.p.cli("roadmap").split()[-1])
        self.p.cli("interview", "pilot")
        self.plan.write_text(self.plan.read_text() +
                             '\n[coverage.value]\ntasks=["one"]\nacceptance=["accept"]\n')
        self.commit()

    def test_valid_and_dropped_on_revision(self):
        self.configure()
        self.p.cli(*self.launch())
        self.assertEqual(self.p.status()["phase"], "ready")
        self.p.git("switch", "-qc", "codex/revise")
        self.plan.write_text(self.plan.read_text() + "\n# unchanged commitments\n")
        self.commit()
        self.assertTrue(json.loads(self.p.cli("replan", "--json"))["token"])
        self.plan.write_text(self.plan.read_text().split("[coverage.value]")[0])
        self.commit()
        self.p.cli("replan", "--json", ok=False)

    def test_unassigned_task(self):
        self.configure()
        self.launch()
        self.plan.write_text(self.plan.read_text() +
                             '\n[[tasks]]\nid="extra"\nowns=["extra"]\ngoal="Publish"\nchecks=["one"]\n')
        self.commit()
        self.p.cli("preview", ok=False)

    def test_missing_prerequisite(self):
        self.configure(prerequisite=True)
        self.p.cli("preview", ok=False)


class Setup(Project):
    def setUp(self):
        super().setUp()
        self.configure_setup()

    def configure_setup(self):
        p = self.p
        self.fail = p.root.parent / "offline"
        self.calls = p.root.parent / "setup-calls"
        (p.root / ".gitignore").write_text(".ready\n")
        (p.root / "prepare.py").write_text(f"""
from pathlib import Path
import sys
if sys.argv[1] == "probe":
    sys.exit(not Path(".ready").is_file())
with Path({str(self.calls)!r}).open("a") as log:
    print("setup", file=log)
if not Path({str(self.fail)!r}).exists():
    Path(".ready").touch()
""")
        check = p.root / "check.py"
        check.write_text("from pathlib import Path\nassert Path('.ready').is_file()\n"
                         + check.read_text())
        coder = Path(p.providers[1])
        coder.write_text(coder.read_text().replace("prompt = sys.stdin.read()",
                         "assert Path('.ready').is_file()\nprompt = sys.stdin.read()"))
        command = [sys.executable, "prepare.py"]
        self.plan.write_text(self.plan.read_text() + '\n[readiness]\n'
                             + 'probe=' + json.dumps(command + ["probe"]) + '\n'
                             + 'setup=' + json.dumps(command + ["install"]) + '\n'
                             + 'inputs=["prepare.py"]\nremedy="Restore access"\n')
        self.commit()

    def test_setup_in_actual_environments(self):
        run = self.launch()
        self.assertFalse(self.calls.exists())
        self.p.cli(*run)
        self.assertEqual(self.p.status()["phase"], "ready")
        self.assertIn("reviewer audit", self.p.log.read_text())
        self.assertFalse((self.p.root / ".ready").exists())

    def test_no_paid_call_until_ready(self):
        self.fail.touch()
        self.p.cli(*self.launch(), ok=False)
        self.assertEqual(self.calls.read_text().splitlines(), ["setup"])
        self.assertFalse(self.p.log.exists() and self.p.log.read_text())
        self.fail.unlink()
        self.p.cli("resume")
        self.assertEqual(self.p.status()["phase"], "ready")

    def test_check_setup_failure_keeps_code(self):
        coder = Path(self.p.providers[1])
        coder.write_text(coder.read_text() + f"\nPath({str(self.fail)!r}).touch()\n")
        self.p.cli(*self.launch(), ok=False)
        self.assertTrue(self.fail.exists())
        self.fail.unlink()
        self.p.cli("resume")
        self.assertEqual(self.p.status()["phase"], "ready")
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 1)

    def test_changed_input_invalidates_approval(self):
        run = self.launch()
        marker = self.p.root.parent / "unapproved"
        (self.p.root / "prepare.py").write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()")
        self.commit()
        self.p.cli(*run, ok=False)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.p.log.exists())
        self.assertFalse(marker.exists())


class Integrated(Project):
    def test_goal_with_setup(self):
        Setup.configure_setup(self)
        Goals.configure(self)
        self.p.cli(*self.launch())
        self.assertEqual(self.p.status()["phase"], "ready")
        self.assertEqual(self.p.log.read_text().splitlines().count("reviewer audit"), 1)


class Conversation(unittest.TestCase):
    def test_compatibility_and_budget(self):
        root = test_pilot.CLI.parent
        skills = list((root / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(skills), 5)
        self.assertLessEqual(sum(len(s.read_text().split()) for s in skills), 404)
        help_text = subprocess.check_output([test_pilot.CLI, "--help"], text=True)
        self.assertIn("Foreman", help_text)
        self.assertIn("milestone", help_text)
