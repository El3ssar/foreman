"""Orchestration acceptance. Only disposable Git repos and scripted providers."""
from contextlib import chdir
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import test_pilot

# A separate process for each reader. Stop after registration and the last
# durable read so the coordinator can deliver an event before the kernel wait.
PRELUDE = """
import os, socket, sys
sys.path.insert(0, sys.argv.pop(1))
gate = socket.socket(fileno=int(sys.argv.pop(1)))
gate.settimeout(45)
from kit.cli import main
"""
WATCH = PRELUDE + """
import select, threading, time
from kit import waiting
original = waiting.block
entered = False
def block(*args, **kwargs):
    global entered
    if not entered:
        entered = True
        gate.sendall(b'B')
        assert gate.recv(1) == b'G'
    return original(*args, **kwargs)
waiting.block = block
def timer(*args, **kwargs):
    raise AssertionError("wait used a timer to poll")
time.sleep = timer
event_wait = threading.Event.wait
threading.Event.wait = lambda self, timeout=None: event_wait(self) if timeout is None else timer()
select_wait = select.select
select.select = lambda r,w,x,timeout=None: select_wait(r,w,x) if timeout is None else timer()
reads = 0
def check(event, args):
    global reads
    if event == 'open' and str(args[0]).endswith('/state.json'):
        reads += 1
        if reads > 32:
            raise AssertionError("repeated checkpoint reads without a new decision")
sys.addaudithook(check)
sys.exit(main())
"""
PENDING = PRELUDE + """
from kit import engine
save = engine.save
def persist(path, state):
    save(path, state)
    if path.name == "state.json" and "pending" in state:
        gate.sendall(b'P')
        gate.recv(1)
engine.save = persist
sys.exit(main())
"""


class Project(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.home = p.root.parent
        self.directory = p.root / ".git/milestone-kit"

    def start(self, *args, script=None):
        command, fds = [test_pilot.CLI, *args], ()
        if script:
            local, child = socket.socketpair()
            self.addCleanup(local.close)
            local.settimeout(30)
            fds = (child.fileno(),)
            command = [sys.executable, "-IB", "-c", script, ROOT, str(child.fileno()), *args]
        process = subprocess.Popen(command, cwd=self.p.root, pass_fds=fds,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.close, process)
        if script:
            child.close()
            if local.recv(1) != (b'B' if script == WATCH else b'P'):
                self.fail("Barrier was not reached: " + repr(process.communicate(timeout=10)))
            return process, local
        return process

    @staticmethod
    def close(process):
        if process.returncode is None:
            process.kill()
            process.communicate(timeout=10)

    def finish(self, process, expected=0):
        out, err = process.communicate(timeout=35)
        self.assertEqual(process.returncode, expected, out + err)
        return out

    def observe(self, *args):
        return json.loads(self.finish(self.start(*args, "--json")))

    def secret_free(self, value):
        raw = json.dumps(value)
        for secret in ("PRIVATE", "Use the corrected value", str(self.home),
                       json.loads((self.directory / "active.json").read_text())):
            self.assertNotIn(secret, raw)
        self.assertTrue(value["next_action"].strip())

    def outcome(self, expected, *, active=False, waiter=None):
        data = json.loads(self.finish(waiter)) if waiter else self.observe("wait")
        self.assertEqual(data["outcome"], expected)
        self.assertIs(data["driver_active"], active)
        self.assertIsInstance(data["questions"], list)
        self.assertIsInstance(data["failures"], list)
        self.assertIsInstance(data["pending_integration"], bool)
        self.secret_free(data)
        return data


class Waiting(Project):
    def gated(self, *tasks):
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.settimeout(30)
        # Relative path keeps AF_UNIX addresses short even under a long TMPDIR.
        coder = self.home / "coder"
        with chdir(self.home):
            listener.bind("gate")
        listener.listen(4)
        script = """
import socket, os
if not (Path(HOME)/'released').exists():
    os.chdir(HOME)
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(45)
        s.connect('gate')
        s.sendall(name.encode())
        mode = s.recv(1)
        if mode == b'Q':
            print(json.dumps(dict(verdict='blocked', message='PRIVATE owner decision')))
            sys.exit()
        if mode == b'F':
            sys.exit(7)
        assert mode == b'G'
""".replace("HOME", repr(str(self.home)))
        marker = "print(json.dumps(dict(verdict=verdict"
        coder.write_text(coder.read_text().replace(marker, script + marker))
        driver = self.start(*self.p.prepare(*tasks))
        peers = {}
        for _ in tasks:
            peer, _ = listener.accept()
            self.addCleanup(peer.close)
            peer.settimeout(30)
            peers[peer.recv(64).decode()] = peer
        self.assertCountEqual(peers.keys(), tasks)
        (self.home / "released").touch()
        return driver, peers

    def watch(self, *args, delayed=False):
        process, gate = self.start("wait", *args, "--json", script=WATCH)
        if not delayed:
            gate.sendall(b'G')
        return process, gate

    def test_owner_hold_during_work(self):
        driver, peers = self.gated("ask", "sibling")
        first, _ = self.watch()
        late, gate = self.watch(delayed=True)
        peers["ask"].sendall(b'Q')
        held = self.outcome("held", active=True, waiter=first)
        self.assertEqual(held["questions"], ["ask"])
        gate.sendall(b'G')
        self.assertEqual(self.outcome("held", active=True, waiter=late)["questions"], ["ask"])
        exiting, _ = self.watch("--exit")
        peers["sibling"].sendall(b'G')
        self.finish(driver, 2)
        self.outcome("held", waiter=exiting)
        p = self.p
        before = p.log.read_bytes()
        self.assertIn("ask", self.outcome("held")["next_action"])
        brief = self.observe("delegate", "troubleshooting")
        self.secret_free(brief)
        self.assertEqual(brief["outcome"], "held")
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_bytes(), before)
        self.assertEqual(p.status()["tip"], p.base)
        p.cli("resume", "--answer", "ask", "PRIVATE approved reply")
        self.outcome("pending owner review")
        self.assertEqual(p.status()["answers"], [["ask", "PRIVATE approved reply"]])
        self.assertEqual(p.log.read_text().splitlines().count("coder sibling"), 1)

    def test_failure_wakes_before_sibling_finishes(self):
        driver, peers = self.gated("broken", "sibling")
        waiter, _ = self.watch()
        peers["broken"].sendall(b'F')
        data = self.outcome("blocked", active=True, waiter=waiter)
        self.assertIn("broken", data["failures"])
        peers["sibling"].sendall(b'G')
        self.finish(driver, 2)
        self.assertIn("broken", self.outcome("blocked")["failures"])
        self.assertEqual(self.p.status()["tasks"]["sibling"]["status"], "integrated")
        self.p.cli("resume")
        self.outcome("pending owner review")
        self.assertEqual(self.p.log.read_text().splitlines().count("coder sibling"), 1)

    def test_driver_death_replay_and_landing(self):
        p = self.p
        driver, _ = self.start(*p.prepare("seed"), script=PENDING)
        pending = p.status()["pending"]
        waiter, _ = self.watch()
        driver.kill()
        self.finish(driver, -signal.SIGKILL)
        self.assertTrue(self.outcome("interrupted", waiter=waiter)["pending_integration"])
        self.assertTrue(self.outcome("interrupted")["pending_integration"])
        self.assertEqual(p.git("rev-parse", p.status()["ref"]), p.base)
        p.cli("resume")
        self.outcome("pending owner review")
        ready = p.status()
        self.assertEqual(ready["audit"]["head"], pending["tip"])
        self.assertEqual(p.log.read_text().splitlines().count("coder seed"), 1)
        self.assertEqual(p.log.read_text().splitlines().count("reviewer audit"), 1)
        p.git("merge", "--ff-only", ready["tip"])
        self.outcome("landed")

    def test_pause_completion_and_stale(self):
        self.assertEqual(self.observe("wait")["outcome"], "empty")
        driver, peers = self.gated("one")
        waiter, gate = self.watch(delayed=True)
        self.p.cli("pause")
        peers["one"].sendall(b'G')
        self.finish(driver, 2)
        gate.sendall(b'G')
        self.outcome("paused", waiter=waiter)
        self.p.cli("resume")
        self.outcome("pending owner review")
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 1)
        self.p.git("commit", "--allow-empty", "-qm", "Diverge")
        self.outcome("stale")

    def test_completion_and_cancelled_reader(self):
        driver, peers = self.gated("one")
        cancelled, _ = self.watch()
        cancelled.kill()
        self.finish(cancelled, -signal.SIGKILL)
        waiter, _ = self.watch()
        peers["one"].sendall(b'G')
        self.finish(driver)
        self.outcome("pending owner review", waiter=waiter)
        human = self.finish(self.start("wait"))
        self.assertEqual(human.count("Next:"), 1)
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 1)

    def test_invalid_checkpoint(self):
        p = self.p
        p.cli(*p.prepare("one"))
        before = p.log.read_bytes()
        checkpoint = self.directory / p.status()["token"] / "state.json"
        checkpoint.write_text('{"PRIVATE":')
        for args in (["wait"], ["delegate", "troubleshooting"]):
            result = subprocess.run([test_pilot.CLI, *args], cwd=p.root,
                                    text=True, capture_output=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("invalid choice", result.stderr)
            self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        self.assertEqual(checkpoint.read_text(), '{"PRIVATE":')
        self.assertEqual(p.log.read_bytes(), before)


class Delegation(Project):
    def test_briefs_do_not_dispatch_or_grant_approval(self):
        before = self.p.git("status", "--porcelain")
        check = self.p.root / "check.py"
        contents = check.read_bytes()
        briefs = set()
        for role in ("research", "planning", "coding", "testing", "troubleshooting"):
            data = self.observe("delegate", role)
            self.assertEqual(data["role"], role)
            self.assertEqual(data["outcome"], "empty")
            self.assertTrue(data["next_action"].strip())
            brief = data["brief"].lower()
            self.assertTrue(brief.strip())
            briefs.add(brief)
            if role in ("research", "troubleshooting"):
                self.assertRegex(brief, r"read.only|no (edits|writes)|do not (edit|write)")
            if role == "coding":
                self.assertRegex(brief, r"own|assign|scope")
            human = self.finish(self.start("delegate", role))
            self.assertEqual(human.count("Next:"), 1)
        self.assertEqual(len(briefs), 5)
        self.assertFalse((self.directory / "active.json").exists())
        self.assertFalse((self.directory / "approvals.json").exists())
        self.assertFalse(self.p.log.exists())
        self.assertEqual(self.p.git("status", "--porcelain"), before)
        self.assertEqual(check.read_bytes(), contents)

    def test_ownership_defect_handoff(self):
        p = self.p
        coder = self.home / "coder"
        coder.write_text(coder.read_text() + "\nPath('outside').write_text('PRIVATE')\n")
        args = p.prepare("canary-task")
        before = (self.directory / "approvals.json").read_bytes()
        # A draft and the existence of a delegated brief never authorize execution.
        self.observe("delegate", "coding")
        p.cli(*args[:-1], "0"*16, ok=False)
        self.assertFalse(p.log.exists())
        p.cli(*args, ok=False)
        state = p.status()
        path = self.directory / state["token"] / "state.json"
        checkpoint = path.read_bytes()
        self.assertEqual(state["tip"], p.base)
        self.assertIn("outside", state["tasks"]["canary-task"]["finding"])
        self.assertNotIn("reviewer", p.log.read_text())
        draft = Path(state["tasks"]["canary-task"]["draft"])
        self.assertIn(b"PRIVATE", draft.read_bytes())
        calls = p.log.read_bytes()
        data = self.observe("delegate", "troubleshooting")
        self.assertEqual(data["outcome"], "blocked")
        self.assertIn("canary-task", json.dumps(data))
        self.secret_free(data)
        human = self.finish(self.start("delegate", "troubleshooting"))
        self.assertNotIn("PRIVATE", human)
        self.assertNotIn(str(self.home), human)
        self.assertEqual(p.log.read_bytes(), calls)
        self.assertEqual(path.read_bytes(), checkpoint)
        self.assertEqual((self.directory / "approvals.json").read_bytes(), before)
        self.assertEqual(p.git("rev-parse", state["ref"]), p.base)
        self.assertIn(b"PRIVATE", draft.read_bytes())


class Guidance(unittest.TestCase):
    def test_context_and_limits(self):
        skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertCountEqual([p.parent.name for p in skills],
                              ["milestone-" + k for k in ("map", "roadmap", "plan", "replan", "run")])
        words = sum(len(p.read_text().split()) for p in skills)
        print(f"Combined skill words {words}")
        self.assertLessEqual(words, 377)
        brief = " ".join(p.read_text() for p in skills).lower()
        for command in ("milestone wait", "milestone delegate"):
            self.assertIn(command, brief)
        doc = (ROOT / "README.md").read_text().lower()
        self.assertRegex(doc, r"attached|foreground")
        self.assertRegex(doc, r"external|outside|chat")
        self.assertRegex(doc, r"cannot|can.t|unable to|no guarantee")
        self.assertIn("wait --exit", doc)
        self.assertIn("delegate", doc)


if __name__ == "__main__":
    unittest.main()
