"""Public acceptance for design authorization and actual candidate edits."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ReviewContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = self.home = Path(tmp.name).resolve()
        self.root = home / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.cli("init")
        folder = self.root / ".milestone"
        (folder / "capabilities.toml").write_text('[areas]\nvalue="Value"')
        self.cli("approve", "map", self.cli("map").split()[-1])
        (folder / "roadmap.toml").write_text(
            '[[milestones]]\nid="build"\ngoal="Return forty-two"\nareas=["value"]')
        self.cli("approve", "roadmap", self.cli("roadmap").split()[-1])
        self.cli("interview", "build")
        self.plan = folder / "plan.toml"
        self.plan.write_text(f'''id="build"
goal="Return forty-two"
protected=["check.py"]
acceptance=["answer"]
[checks]
answer={json.dumps([sys.executable, "check.py"])}
[[tasks]]
id="compute"
goal="Write the answer"
owns=["answer"]
checks=["answer"]
''')
        self.events = home / "events"
        record = f"""from pathlib import Path
def log(event):
    with Path({str(self.events)!r}).open('a') as f:
        print(event, file=f)
"""
        self.check = self.root / "check.py"
        self.good = record + "log('check')\nassert Path('answer').read_text() == '42'\n"
        self.check.write_text(self.good)
        (self.root / "neighbor").write_text("unchanged")
        self.commit()
        self.opts = []
        for role in ["coder", "reviewer"]:
            script = home / role
            script.write_text(f"""#!{sys.executable}
{record}
import sys,json
home = Path({str(home)!r})
sys.stdin.read()
log('{role}')
if '{role}' == 'coder':
    Path('answer').write_text('42')
    if (home/'attack').exists():
        exec((home/'attack').read_text())
    verdict = 'done'
else:
    assert Path.cwd().resolve() != Path({str(self.root)!r})
    verdict = 'revise' if "exists()" in Path('check.py').read_text() or (home/'reject').exists() else 'pass'
print(json.dumps(dict(verdict=verdict,message='Check the answer, not just existence')))
""")
            script.chmod(0o700)
            self.opts.extend(["--" + role, str(script)])
        self.opts.extend(["--rounds", "1"])

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def cli(self, *args, ok=True):
        p = subprocess.run([ROOT / "milestone", *args], cwd=self.root,
                           text=True, capture_output=True, timeout=60)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Prepare design")
        self.base = self.git("rev-parse", "HEAD")

    def calls(self):
        return self.events.read_text().splitlines() if self.events.exists() else []

    def review(self, ok=True):
        return self.cli("preview", *self.opts, "--review-design", "--json", ok=ok)

    def approved(self):
        self.review()
        data = json.loads(self.cli("preview", *self.opts, "--json"))
        return ["run", *self.opts, "--approve", data["token"]]

    def test_bad_design_then_corrected(self):
        self.check.write_text("from pathlib import Path\nassert Path('answer').exists()\n")
        self.commit()
        self.review(ok=False)
        self.assertEqual(self.calls(), ["reviewer"])
        self.assertFalse(json.loads(self.cli("preview", *self.opts, "--json")).get("token"))
        self.check.write_text(self.good)
        self.commit()
        run = self.approved()
        self.assertEqual(self.calls(), ["reviewer", "reviewer"])
        self.cli(*run)
        self.assertEqual(json.loads(self.cli("status", "--json"))["phase"], "ready")
        self.assertEqual(self.calls().count("reviewer"), 4)
        self.assertEqual(self.calls().count("coder"), 1)

    def test_superseded_pass(self):
        run = self.approved()
        (self.home / "reject").touch()
        self.review(ok=False)
        self.cli(*run, ok=False)
        self.assertEqual(self.calls(), ["reviewer", "reviewer"])

    def test_changed_configuration_requires_review(self):
        self.approved()
        data = json.loads(self.cli("preview", *self.opts, "--pairs", "2", "--json"))
        self.assertFalse(data.get("token"))
        self.assertEqual(self.calls(), ["reviewer"])

    def test_missing_and_conflicting_rights(self):
        original = self.plan.read_text()
        variants = [original.replace('owns=["answer"]', ''), original + """
[[tasks]]
id="other"
goal="Also write answer"
owns=["answer"]
checks=["answer"]
"""]
        variants += [original.replace('owns=["answer"]', 'owns=' + json.dumps([bad]))
                     for bad in ["../outside", "check.py", ".milestone/plan.toml", "*"]]
        for text in variants:
            self.plan.write_text(text)
            self.commit()
            self.review(ok=False)
        self.assertEqual(self.calls(), [])

    def assert_rejected(self, attack):
        (self.home / "attack").write_text(attack)
        run = self.approved()
        self.cli(*run, ok=False)
        state = json.loads(self.cli("status", "--json"))
        self.assertEqual(state["tip"], self.base)
        self.assertEqual(self.git("rev-parse", state["ref"]), self.base)
        self.assertEqual(self.calls(), ["reviewer", "coder"])
        self.assertIn("neighbor", json.dumps(state["tasks"]))

    def test_unreported_extra_file(self):
        self.assert_rejected("Path('neighbor-new').write_text('42')")

    def test_unreported_delete(self):
        self.assert_rejected("Path('neighbor').unlink()")

    def test_unreported_move(self):
        self.assert_rejected("Path('neighbor').replace('answer'); Path('answer').write_text('42')")

    def test_unreported_mode_change(self):
        self.assert_rejected("Path('neighbor').chmod(0o755)")

    def test_skill_budget(self):
        paths = list((ROOT / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(paths), 5)
        self.assertLessEqual(sum(len(p.read_text().split()) for p in paths), 403)
