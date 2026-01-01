"""Exercise the actual driver, check commands and Git integration with scripted workers."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

CLI = CANDIDATE = Path(__file__).resolve().parents[1] / "milestone"


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Pilot")
        self.git("config", "user.email", "pilot@example.invalid")
        self.log = home / "events"
        self.providers = []
        for role in ["coder", "reviewer"]:
            script = home / role
            script.write_text(f"""#!{sys.executable}
import json, re, sys
from pathlib import Path
prompt = sys.stdin.read()
if prompt.startswith('FOREMAN DESIGN REVIEW') and '{role}' == 'reviewer':
    with Path({str(home / "design-events")!r}).open('a') as events:
        print('design', file=events)
    reply = {{"verdict": "pass", "message": "Reviewed scripted design"}}
    sys.stdout.write(json.dumps(reply))
    sys.exit()
task = re.search(r'^Task ([a-z0-9-]+):', prompt, re.M)
name = task[1] if task else "audit"
with Path({str(self.log)!r}).open('a') as log:
    print('{role}', name, file=log)
if '{role}' == 'coder':
    if name.startswith('repair-'):
        name = 'repair-result'
    Path(name).write_text('fixed' if 'Use the corrected value' in prompt else 'initial')
    if name == 'tamper':
        Path('check.py').write_text('pass')
    verdict = 'done'
else:
    verdict = 'revise' if name == 'retry' and Path(name).read_text() == 'initial' else 'pass'
if name == 'audit' and Path('reject').exists() and not list(Path().glob("repair-*")):
    verdict='revise'
print(json.dumps(dict(verdict=verdict, message='Use the corrected value')))
""")
            script.chmod(0o700)
            self.providers += ["--" + role, str(script)]
        (self.root / "check.py").write_text(f"""
from pathlib import Path
import sys
name = sys.argv[1]
with Path({str(self.log)!r}).open('a') as log:
    print('check', name, file=log)
if name == 'accept':
    sys.exit(Path({str(home / "fail")!r}).exists())
if not Path(name).exists() or (Path('left').exists() and Path('right').exists()):
    sys.exit(1)
""")

    def script_reviewer(self, action):
        # Clear an injected failure without replacing the approved executable.
        script = Path(self.providers[3])
        flag = script.with_suffix(".enabled")
        flag.touch()
        marker = "print(json.dumps(dict(verdict=verdict"
        body = f"if Path({str(flag)!r}).exists():\n" + textwrap.indent(action, "    ")
        script.write_text(script.read_text().replace(marker, body + "\n" + marker))
        return flag.unlink

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def cli(self, *args, ok=True, draft=False):
        # Scripted JSON callers consume approval tokens (including the frozen
        # replay). Inspections opt out even when the proposal is complete.
        if (not draft and CLI.resolve() == CANDIDATE.resolve() and ok and "--json" in args
                and "--review-design" not in args and "--approve" not in args):
            if (args[0] == "preview" and "--reviewer" in args
                    and args[args.index("--reviewer") + 1] == self.providers[3]):
                self.cli(*args, "--review-design")
            if args[0] == "replan":
                draft = subprocess.check_output([CLI, *args], cwd=self.root, text=True, timeout=60)
                proposal = json.loads(draft)
                if (not proposal["missing_reasons"]
                        and proposal["new"]["options"]["reviewer"] == self.providers[3]):
                    self.cli(*args, "--review-design")
        p = subprocess.run(
            [CLI, *args], cwd=self.root, text=True, capture_output=True, timeout=60
        )
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout

    def prepare(self, *names, owns=None):
        folder = self.root / ".milestone"
        self.cli("init")
        (folder / "capabilities.toml").write_text('[areas]\nexample="Demo"')
        self.cli("approve", "map", self.cli("map").split()[-1])
        (folder / "roadmap.toml").write_text(
            '[[milestones]]\nid="pilot"\ngoal="Deliver"\nareas=["example"]'
        )
        self.cli("approve", "roadmap", self.cli("roadmap").split()[-1])
        self.cli("interview", "pilot")
        plan = [
            'id = "pilot"',
            'goal = "Deliver"',
            'acceptance = ["accept"]',
            'protected = ["check.py"]',
            "[checks]",
        ]
        for key in (*names, "accept"):
            plan.append(f"{key} = " + json.dumps([sys.executable, "check.py", key]))
        for key in names:
            plan += [
                "[[tasks]]",
                f'id = "{key}"',
                'goal = "Write the file"',
                f'checks = ["{key}"]',
            ]
            if CLI.resolve() == CANDIDATE.resolve():
                paths = [key, "repair-result"] if key == "reject" else [key]
                plan.append("owns = " + json.dumps((owns or {}).get(key, paths)))
        (folder / "plan.toml").write_text("\n".join(plan))
        self.git("add", ".")
        self.git("commit", "-qm", "Start")
        self.base = self.git("rev-parse", "HEAD")
        opts = [*self.providers, "--pairs", "2"]
        preview = json.loads(self.cli("preview", *opts, "--json"))
        return ["run", *opts, "--approve", preview["token"]]

    def status(self):
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        self.assertEqual(self.git("status", "--porcelain"), "")
        return json.loads(self.cli("status", "--json"))

    def test_revision_and_acceptance(self):
        self.cli(*self.prepare("retry"))
        state = self.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(self.git("show", state["ref"] + ":retry"), "fixed")
        events = self.log.read_text().splitlines()
        self.assertEqual(
            events[:6], ["coder retry", "check retry", "reviewer retry"] * 2
        )
        self.assertGreaterEqual(events.count("check retry"), 3)
        self.assertIn("check accept", events)
        self.assertIn("reviewer audit", events)

    def test_resume_rechecks_acceptance_without_repeating_integrated_work(self):
        fail = self.root.parent / "fail"
        fail.touch()
        self.cli(*self.prepare("one"), ok=False)
        self.assertNotEqual(self.status()["phase"], "ready")
        self.assertIn("check accept", self.log.read_text())
        fail.unlink()
        self.cli("resume")
        self.assertEqual(self.status()["phase"], "ready")
        self.assertEqual(self.log.read_text().count("coder one"), 1)

    def test_only_one_sibling_integrates(self):
        self.cli(*self.prepare("left", "right"), ok=False)
        state = self.status()
        self.assertNotEqual(state["phase"], "ready")
        self.assertEqual(self.log.read_text().count("reviewer "), 2)
        files = self.git("ls-tree", "--name-only", state["ref"]).splitlines()
        self.assertEqual(len({"left", "right"}.intersection(files)), 1)

    def test_cannot_rewrite_protected_expectations(self):
        self.cli(*self.prepare("tamper"), ok=False)
        self.assertEqual(self.git("rev-parse", self.status()["ref"]), self.base)
        self.assertNotIn("reviewer", self.log.read_text())

    def test_approval_is_bound_to_base(self):
        run = self.prepare("one")
        self.git("commit", "--allow-empty", "-qm", "New base")
        self.cli(*run, ok=False)
        self.assertFalse(self.log.exists())

    def test_rejection_needs_a_repair(self):
        self.cli(*self.prepare("reject"), ok=False)
        self.cli("resume", ok=False)
        self.cli("verify", ok=False)
        self.assertEqual(self.log.read_text().count("reviewer audit"), 1)
        self.cli("repair", "--owns", "repair-result")
        self.assertEqual(self.status()["phase"], "ready")

    def test_moved_candidate_invalidates_success(self):
        self.cli(*self.prepare("one"))
        ref = self.status()["ref"]
        self.git("update-ref", ref, self.base)
        self.assertEqual(self.status()["phase"], "stale")
        self.cli("resume", ok=False)

    def test_owner_boundaries(self):
        self.cli("init")
        folder = self.root / ".milestone"
        areas = folder / "capabilities.toml"
        road = folder / "roadmap.toml"
        areas.write_text('[areas]\na="First"')
        old = self.cli("map").split()[-1]
        areas.write_text('[areas]\na="Changed"')
        road.write_text('[[milestones]]\nid="pilot"\ngoal="Deliver"\nareas=["a"]')
        self.cli("approve", "map", old, ok=False)
        self.cli("roadmap", ok=False)
        self.cli("approve", "map", self.cli("map").split()[-1])
        self.cli("interview", "pilot", ok=False)
        token = self.cli("roadmap").split()[-1]
        self.cli("approve", "roadmap", token)
        self.cli("interview", "missing", ok=False)
        self.cli("interview", "pilot")
        self.assertFalse((folder / "plan.toml").exists())
        road.write_text(road.read_text() + "\n# change")
        self.cli("approve", "roadmap", token, ok=False)
        self.cli("interview", "pilot", ok=False)
        areas.write_text('[areas]\na="First"')
        self.cli("roadmap", ok=False)
        self.cli("approve", "map", old)
        self.cli("interview", "pilot", ok=False)

    def test_manual_plan_cannot_skip_interview(self):
        args = self.prepare("one")
        road = self.root / ".milestone/roadmap.toml"
        road.write_text(road.read_text().replace("pilot", "other"))
        self.git("commit", "-qam", "Change milestone")
        self.cli("preview", ok=False)
        self.cli("approve", "roadmap", self.cli("roadmap").split()[-1])
        self.cli("preview", ok=False)
        self.cli("interview", "other")
        self.cli("preview", ok=False)
        self.cli(*args, ok=False)
        self.assertFalse(self.log.exists())
