"""Owner decisions across separate coordinator processes and scripted providers."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import unittest

from tests import test_pilot


class OwnerHold(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.home = p.root.parent

    def inject(self, role, action):
        worker = self.home / role
        original = worker.read_text()
        marker = "print(json.dumps(dict(verdict=verdict"
        body = f"""
import time
home = Path({str(self.home)!r})
def wait_for(predicate):
    for _ in range(1000):
        if predicate():
            return
        time.sleep(.01)
    raise RuntimeError("synchronization failed")
{action}
"""
        if role == "reviewer":
            return self.p.script_reviewer(body)
        worker.write_text(original.replace(marker, body + marker))
        return lambda: worker.write_text(original)

    def test_cross_session_handoff(self):
        p = self.p
        args = p.prepare("one", "two", "three")
        restore = self.inject("coder", """
(home / name).touch()
wait_for(lambda: (home / 'one').exists() and (home / 'two').exists())
print(json.dumps(dict(verdict='blocked', message='Which value for ' + name)))
sys.exit()
""")
        p.cli(*args, ok=False)
        restore()
        state = p.status()
        self.assertEqual(set(state["questions"]), {"one", "two"})
        self.assertEqual(state["tip"], p.base)
        before = p.log.read_text()
        self.assertCountEqual(before.splitlines(), ["coder one", "coder two"])
        for task in state["tasks"].values():
            self.assertIn(b"initial", Path(task["draft"]).read_bytes())
        other = json.loads(p.cli("preview", *p.providers, "--json"))
        p.cli("run", *p.providers, "--approve", other["token"], ok=False)
        for key, text in [("three", "wrong"), ("one", " "), ("one", "Use the corrected value"),
                          ("one", "superseded")]:
            p.cli("resume", "--answer", key, text, ok=False)
        self.assertIn("resume --answer two", p.cli("status"))
        for command in ("resume", "verify", "repair"):
            scope = ["--owns", "one"] if command == "repair" else []
            p.cli(command, *scope, "--token", state["token"], ok=False)
        self.assertEqual(p.log.read_text(), before)
        self.assertEqual(p.git("rev-parse", state["ref"]), p.base)
        self.assertEqual(p.status()["answers"], [["one", "Use the corrected value"]])
        p.cli("resume", "--answer", "two", "Keep initial")
        ready = p.status()
        self.assertEqual(ready["phase"], "ready")
        self.assertEqual(p.git("show", ready["tip"] + ":one"), "fixed")
        self.assertEqual(p.git("show", ready["tip"] + ":two"), "initial")
        self.assertIn("reviewer audit", p.log.read_text())

    def test_active_review_is_saved_before_handoff(self):
        p = self.p
        restore = self.inject("reviewer", """
if name == 'one':
    wait_for(lambda: (home / 'reviewing').exists())
    verdict = 'blocked'
elif name == 'two':
    (home / 'reviewing').touch()
    directory = home / 'repo/.git/milestone-kit'
    state = directory / json.loads((directory / 'active.json').read_text()) / 'state.json'
    wait_for(lambda: json.loads(state.read_text()).get('questions'))
""")
        p.cli(*p.prepare("one", "two"), ok=False)
        restore()
        held = p.status()
        self.assertEqual(held["tasks"]["two"]["status"], "reviewed")
        self.assertEqual(p.git("rev-parse", held["ref"]), p.base)
        self.assertEqual(p.log.read_text().count("check "), 2)
        p.cli("resume", "--answer", "one", "Accept either value")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("reviewer two"), 1)
        self.assertEqual(p.log.read_text().count("coder "), 2)

    def test_active_check_finishes_without_launching_review(self):
        p = self.p
        check = p.root / "check.py"
        check.write_text(check.read_text() + f"""
if name == 'two':
    import json, time
    home = Path({str(self.home)!r})
    if not (home / 'started').exists():
        (home / 'started').touch()
        directory = home / 'repo/.git/milestone-kit'
        state = directory / json.loads((directory / 'active.json').read_text()) / 'state.json'
        for _ in range(1000):
            if json.loads(state.read_text()).get('questions'):
                (home / 'finished').touch()
                break
            time.sleep(.01)
""")
        restore = self.inject("coder", """
if name == 'one':
    wait_for(lambda: (home / 'started').exists())
    verdict = 'blocked'
""")
        p.cli(*p.prepare("one", "two"), ok=False)
        restore()
        self.assertTrue((self.home / "finished").exists())
        self.assertNotIn("reviewer", p.log.read_text())
        self.assertEqual(p.status()["tip"], p.base)
        deferred = p.status()["tasks"]["two"]
        self.assertEqual(deferred["failure_kind"], "held")
        self.assertEqual(deferred["finding"], "")
        self.assertNotIn("infrastructure", p.cli("status"))
        p.cli("resume", "--answer", "one", "Use the corrected value")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("coder two"), 1)

    def test_deferred_correction_keeps_review_feedback(self):
        p = self.p
        restore = self.inject("reviewer", """
if name == 'one':
    wait_for(lambda: (home / 'reviewing').exists())
    verdict = 'blocked'
elif name == 'retry':
    (home / 'reviewing').touch()
    directory = home / 'repo/.git/milestone-kit'
    state = directory / json.loads((directory / 'active.json').read_text()) / 'state.json'
    wait_for(lambda: json.loads(state.read_text()).get('questions'))
""")
        p.cli(*p.prepare("one", "retry"), ok=False)
        restore()
        task = p.status()["tasks"]["retry"]
        self.assertEqual(task["failure_kind"], "held")
        self.assertEqual(task["finding"], "Use the corrected value")
        self.assertEqual(p.log.read_text().count("coder retry"), 1)
        self.inject("coder", "assert 'Launch deferred' not in prompt")
        p.cli("resume", "--answer", "one", "Keep initial")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("coder retry"), 2)

    def test_detached_grandchild_cannot_keep_lock(self):
        p = self.p
        args = p.prepare("one")
        restore = self.inject("coder", """
import subprocess
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                          start_new_session=True, close_fds=False,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, cwd=home)
(home / "helper").write_text(str(helper.pid))
verdict = "blocked"
""")
        p.cli(*args, ok=False)
        restore()
        pid = int((self.home / "helper").read_text())
        try:
            os.kill(pid, 0)
            p.cli("resume", "--answer", "one", "Keep initial")
            self.assertEqual(p.status()["phase"], "ready")
            os.kill(pid, 0)
        finally:
            os.kill(pid, signal.SIGKILL)

    def test_interrupted_driver_waits_for_direct_child(self):
        p = self.p
        args = p.prepare("one")
        # Leave exactly the marker that a hard interruption would leave.
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                              start_new_session=True) as child:
            try:
                marker = p.root / ".git/milestone-kit" / f"child-{child.pid}"
                marker.touch()
                p.cli(*args, ok=False)
                self.assertFalse(p.log.exists())
                self.assertTrue(marker.exists())
            finally:
                child.kill()
        p.cli(*args)
        self.assertFalse(marker.exists())
        self.assertEqual(p.status()["phase"], "ready")

    def test_driver_killed_before_collecting_reviewer_question(self):
        p = self.p
        self.inject("reviewer", """
if name == 'one' and 'Preserve the draft' not in prompt:
    verdict = 'blocked'
""")
        args = p.prepare("one")
        # Kill immediately after durable question capture, independent of pool API.
        script = """
import os, signal, sys
sys.path.insert(0, sys.argv.pop(1))
from kit import engine
from kit.cli import main
original = engine.save
def interrupt(path, data):
    original(path, data)
    if path.name == "state.json" and "one" in data.get("questions", {}):
        os.kill(os.getpid(), signal.SIGKILL)
engine.save = interrupt
sys.exit(main())
"""
        run = subprocess.run([sys.executable, "-IB", "-c", script, test_pilot.CLI.parent, *args],
                             cwd=p.root, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, -signal.SIGKILL, run.stderr)
        state = p.status()
        task = state["tasks"]["one"]
        self.assertEqual(task["status"], "running")
        self.assertNotIn("step", task)
        self.assertIn("one", state["questions"])
        checkpoint = Path(task["folder"]) / "step.json"
        original = checkpoint.read_bytes()
        self.assertEqual(json.loads(original)["stage"], "review")
        before = p.log.read_text()
        checkpoint.write_bytes(original + b" ")
        p.cli("resume", "--answer", "one", "Ignore stale evidence", ok=False)
        self.assertIn("one", p.status()["questions"])
        self.assertEqual(p.log.read_text(), before)
        checkpoint.write_bytes(original)
        p.cli("resume", "--answer", "one", "Preserve the draft")
        ready = p.status()
        self.assertEqual(ready["phase"], "ready")
        self.assertEqual(ready["tasks"]["one"]["head"], json.loads(original)["head"])
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertEqual(p.log.read_text().count("reviewer one"), 2)

    def test_reviewer_and_audit_are_questions(self):
        p = self.p
        self.inject("reviewer", """
if name == 'one' and 'review answer' not in prompt:
    verdict = 'blocked'
if name == 'audit' and 'audit answer' not in prompt:
    verdict = 'blocked'
""")
        p.cli(*p.prepare("one"), ok=False)
        self.assertEqual(p.status()["questions"]["one"]["role"], "reviewer")
        p.cli("resume", ok=False)
        self.assertEqual(p.status()["tip"], p.base)
        p.cli("resume", "--answer", "one", "review answer", ok=False)
        held = p.status()
        self.assertIn("audit", held["questions"])
        self.assertNotIn("rejected", held)
        before = p.log.read_text()
        for command in ("verify", "repair", "resume"):
            scope = ["--owns", "one"] if command == "repair" else []
            p.cli(command, *scope, ok=False)
        self.assertEqual(p.log.read_text(), before)
        p.cli("resume", "--answer", "audit", "audit answer")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("coder one"), 1)

    def test_revision_requires_resolution_and_discards_stale_reply(self):
        p = self.p
        restore = self.inject("coder", "verdict = 'blocked'")
        p.cli(*p.prepare("one"), ok=False)
        p.cli("resume", "--answer", "one", "obsolete guidance", ok=False)
        restore()
        old = p.status()
        before = p.log.read_text()
        p.git("switch", "-qc", "codex/revise")
        plan = p.root / ".milestone/plan.toml"
        plan.write_text(plan.read_text().replace("Write the file", "Use the corrected value"))
        p.git("commit", "-qam", "Revise task")
        proposal = json.loads(p.cli("replan", "--json"))
        self.assertEqual(proposal["discarded_answers"], ["one"])
        self.assertIn("question:one", proposal["missing_reasons"])
        self.assertNotIn("token", proposal)
        p.cli("replan", "--approve", "", ok=False)
        opts = ["--reason", "question:one", "Use revised goal"]
        token = json.loads(p.cli("replan", *opts, "--json"))["token"]
        p.cli("replan", *opts, "--approve", token)
        p.cli("resume", "--token", old["token"], "--answer", "one", "late", ok=False)
        p.cli("resume", "--answer", "one", "late", ok=False)
        self.assertEqual(p.log.read_text(), before)
        self.inject("coder", "assert 'obsolete guidance' not in prompt")
        p.cli("resume")
        state = json.loads(p.cli("status", "--json"))
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(p.git("show", state["tip"] + ":one"), "fixed")

    def test_revision_recheck_retains_clarification(self):
        p = self.p
        restore = self.inject("coder", "verdict = 'blocked'")
        p.cli(*p.prepare("one"), ok=False)
        restore()
        p.cli("resume", "--answer", "one", "Keep the original output")
        p.git("switch", "-qc", "codex/revise")
        check = p.root / "check.py"
        check.write_text(check.read_text() + "\n# Revised fixture\n")
        p.git("commit", "-qam", "Update check")
        opts = ["--check-file", "check.py", "--reason", "protected:check.py", "Update fixture"]
        self.inject("reviewer", "assert 'Keep the original output' in prompt")
        proposal = json.loads(p.cli("replan", *opts, "--json"))
        self.assertEqual(proposal["impact"]["one"], "recheck")
        self.assertEqual(proposal["discarded_answers"], [])
        p.cli("replan", *opts, "--approve", proposal["token"])
        p.cli("resume")
        ready = p.status()
        self.assertEqual(ready["answers"], [["one", "Keep the original output"]])
        self.assertEqual(ready["phase"], "ready")

    def test_infrastructure_and_rejection_are_not_questions(self):
        p = self.p
        restore = self.inject("coder", "sys.exit(8)")
        p.cli(*p.prepare("reject"), ok=False)
        restore()
        self.assertFalse(p.status().get("questions"))
        p.cli("resume", "--answer", "reject", "ignore failure", ok=False)
        p.cli("resume", ok=False)
        self.assertFalse(p.status().get("questions"))
        self.assertIn("milestone repair", p.cli("status"))
        p.cli("resume", "--answer", "audit", "ignore rejection", ok=False)
        p.cli("repair", "--owns", "repair-result")
        self.assertEqual(p.status()["phase"], "ready")
