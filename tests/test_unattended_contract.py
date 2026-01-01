"""Independent owner acceptance scenarios using disposable repositories."""
import json
from pathlib import Path
import unittest

from tests import test_pilot


class Unattended(unittest.TestCase):
    def scenario(self, action, reviewer=False, timeout=30):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.prepare("one")
        opts = [*p.providers, "--timeout", str(timeout)]
        worker = p.root.parent / ("reviewer" if reviewer else "coder")
        trigger = p.root.parent / "once"
        injection = f"""
flag = Path({str(trigger)!r})
if not flag.exists():
    flag.write_text(str(Path.cwd()))
    {action}
"""
        marker = "print(json.dumps(dict(verdict=verdict"
        worker.write_text(worker.read_text().replace(marker, injection + marker))
        token = json.loads(p.cli("preview", *opts, "--json"))["token"]
        return p, ["run", *opts, "--approve", token]

    def test_owner_hold(self):
        p, args = self.scenario(
            "print(json.dumps(dict(verdict='blocked', message='Owner must decide output format')));sys.exit()"
        )
        p.cli(*args, ok=False)
        before = p.log.read_text()
        self.assertIn("Owner must decide output format", p.cli("status"))
        for command in ("resume", "verify", "repair"):
            scope = ["--owns", "one"] if command == "repair" else []
            p.cli(command, *scope, ok=False)
            self.assertEqual(p.log.read_text(), before)
            self.assertEqual(p.status()["tip"], p.base)
        p.cli("resume", "--answer", "one", "Use the corrected value")
        state = p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(p.git("show", state["tip"] + ":one"), "fixed")
        self.assertIn("reviewer audit", p.log.read_text())

    def test_draft_survives_explicit_timeout(self):
        p, args = self.scenario("import time; time.sleep(4)", timeout=1)
        p.cli(*args, ok=False)
        state = p.status()
        self.assertEqual(state["tip"], p.base)
        self.assertNotEqual(state["phase"], "ready")
        self.assertNotIn("reviewer", p.log.read_text())
        folder = Path(state["tasks"]["one"]["folder"])
        self.assertTrue(any(f.is_file() and not f.is_symlink() and
                            (f.name == "one" or f.suffix == ".patch") and
                            b"initial" in f.read_bytes() for f in folder.rglob("*")),
                        "The task folder must retain the draft or its patch")

    def test_malformed_review_retries_only_review(self):
        p, args = self.scenario("print('unreadable');sys.exit()", reviewer=True)
        p.cli(*args)
        self.assertEqual(p.status()["phase"], "ready")
        events = p.log.read_text().splitlines()
        self.assertEqual(events.count("coder one"), 1)
        self.assertEqual(events.count("reviewer one"), 2)
        self.assertEqual(events.count("reviewer audit"), 1)

    def test_concise_skills(self):
        skills = list((Path(__file__).resolve().parents[1] / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(skills), 5)
        self.assertLessEqual(sum(len(s.read_text().split()) for s in skills), 600)
