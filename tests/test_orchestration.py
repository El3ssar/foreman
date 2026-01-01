"""Cross-session regressions using the disposable, socket-gated pilot."""
import fcntl
import json
import signal
import subprocess

from tools import orchestration_contract as contract
from tests import test_pilot


class Orchestration(contract.Project):
    gated = contract.Waiting.gated
    watch = contract.Waiting.watch

    def test_shared_coordination_guidance(self):
        skill = contract.ROOT / "skills/milestone-run/SKILL.md"
        coordination = skill.read_text().split("## Coordination")[1].split("## Execution")[0]
        guidance = " ".join(coordination.lower().split())
        for requirement in (
            "changes, evidence, uncertainty and one next action",
            "escalate material decisions",
            "one question with options, tradeoffs and recommendation",
            "await reply",
            "access, unknown costs, risks and limits before approval",
            "review, silence and start requests never authorize execution",
        ):
            self.assertIn(requirement, guidance)

    def reject(self, *args):
        result = subprocess.run([test_pilot.CLI, *args], cwd=self.p.root, timeout=15,
                                text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("PRIVATE", result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn(str(self.home), result.stdout + result.stderr)

    def test_hold_and_failure_across_readers(self):
        driver, peers = self.gated("ask", "broken")
        first, _ = self.watch()
        delayed, gate = self.watch(delayed=True)
        peers["broken"].sendall(b"F")
        self.assertEqual(self.outcome("blocked", active=True, waiter=first)["failures"], ["broken"])
        draining, _ = self.watch("--exit")
        peers["ask"].sendall(b"Q")
        self.finish(driver, 2)
        gate.sendall(b"G")
        for waiter in (delayed, draining):
            data = self.outcome("held", waiter=waiter)
            self.assertEqual(data["questions"], ["ask"])
            self.assertEqual(data["failures"], ["broken"])
        calls = self.p.log.read_bytes()
        for _ in range(2):
            brief = self.observe("delegate", "troubleshooting")
            self.secret_free(brief)
            self.assertEqual(brief["questions"], ["ask"])
            self.assertEqual(brief["failure_details"]["broken"]["stage"], "coding")
            self.assertIn("resume --answer ask", brief["next_action"])
        held = self.outcome("held")
        self.p.cli("resume", ok=False)
        for observed in (self.outcome("held"), self.observe("delegate", "troubleshooting")):
            self.assertIs(observed["uncertain"], False)
            self.assertEqual(observed["next_action"], held["next_action"])
        self.assertEqual(self.p.log.read_bytes(), calls)
        self.p.cli("resume", "--answer", "ask", "PRIVATE reply")
        self.outcome("pending owner review")

    def test_registration_spans_replacement_attempt(self):
        driver, peers = self.gated("one")
        waiter, gate = self.watch("--exit", delayed=True)
        self.assertEqual(self.observe("delegate", "coding")["outcome"], "active")
        self.p.cli("pause")
        peers["one"].sendall(b"G")
        self.finish(driver, 2)
        self.outcome("paused")
        self.p.cli("resume")
        gate.sendall(b"G")
        self.assertTrue(self.outcome("changed", waiter=waiter)["uncertain"])
        self.outcome("pending owner review")
        self.assertEqual(self.p.log.read_text().splitlines().count("coder one"), 1)

    def test_interrupted_publication_has_no_reader_lock(self):
        driver, _ = self.start(*self.p.prepare("seed"), script=contract.PENDING)
        early, _ = self.watch()
        late, gate = self.watch("--exit", delayed=True)
        driver.kill()
        self.finish(driver, -signal.SIGKILL)
        self.assertTrue(self.outcome("interrupted", waiter=early)["pending_integration"])
        self.p.cli("resume")
        gate.sendall(b"G")
        self.outcome("changed", waiter=late)
        self.outcome("pending owner review")
        self.assertEqual(self.p.log.read_text().splitlines().count("coder seed"), 1)

    def test_recovery_does_not_spend_alert_on_previous_failure(self):
        coder = self.home / "coder"
        marker = "print(json.dumps(dict(verdict=verdict"
        retry = self.home / "retry"
        behavior = f"""
if name == 'broken':
    if not Path({str(retry)!r}).exists():
        sys.exit(7)
    verdict = 'blocked'
"""
        coder.write_text(coder.read_text().replace(marker, behavior + marker))
        # Hold the integration worker until the coordinator saves the failure.
        crash = contract.PRELUDE + """
import threading
from kit import engine, scheduler
failed = threading.Event()
prepare, save = scheduler.prepare, engine.save
def ordered(*args):
    assert failed.wait(30)
    return prepare(*args)
def persist(path, state):
    save(path, state)
    if path.name == 'state.json':
        if state['tasks'].get('broken', {}).get('status') == 'blocked':
            failed.set()
        if 'pending' in state:
            gate.sendall(b'P')
            gate.recv(1)
scheduler.prepare, engine.save = ordered, persist
sys.exit(main())
"""
        driver, _ = self.start(*self.p.prepare("broken", "seed"), script=crash)
        driver.kill()
        self.finish(driver, -signal.SIGKILL)
        self.assertTrue(self.outcome("blocked")["pending_integration"])
        retry.touch()
        # Register during the first recovery save, then keep the driver
        # alive after the new question so exit cannot mask a lost alert.
        resume = contract.PRELUDE + """
from kit import engine
save = engine.save
def persist(path, state):
    save(path, state)
    if path.name == 'state.json' and ('pending' in state or state.get('questions')):
        if state.get('questions'):
            engine.save = save
        gate.sendall(b'P')
        assert gate.recv(1) == b'G'
engine.save = persist
sys.exit(main())
"""
        driver, gate = self.start("resume", script=resume)
        token = json.loads((self.directory / "active.json").read_text())
        with (self.directory / token / "alert").open("rb") as alert:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(alert, fcntl.LOCK_SH | fcntl.LOCK_NB)
        waiter, _ = self.watch()
        gate.sendall(b"G")
        self.assertEqual(gate.recv(1), b"P")
        held = self.outcome("held", active=True, waiter=waiter)
        self.assertEqual(held["questions"], ["broken"])
        self.assertEqual(held["failures"], [])
        self.assertFalse(held["pending_integration"])
        gate.sendall(b"G")
        self.finish(driver, 2)
        self.assertEqual(self.p.log.read_text().splitlines().count("coder seed"), 1)

    def test_reader_between_notification_replacements(self):
        self.p.cli(*self.p.prepare("one"))
        script = contract.PRELUDE + """
from pathlib import Path
replace = os.replace
def publish(src, dst, **kwargs):
    replace(src, dst, **kwargs)
    if Path(dst).name == 'alert':
        gate.sendall(b'P')
        assert gate.recv(1) == b'G'
os.replace = publish
sys.exit(main())
"""
        driver, gate = self.start("verify", script=script)
        self.assertTrue(self.outcome("changed", active=True)["uncertain"])
        self.assertEqual(self.observe("delegate", "coding")["outcome"], "changed")
        gate.sendall(b"G")
        self.finish(driver)
        self.outcome("pending owner review")

    def test_legacy_hold_preserves_reply_instructions(self):
        driver, peers = self.gated("ask")
        peers["ask"].sendall(b"Q")
        self.finish(driver, 2)
        path = self.directory / self.p.status()["token"] / "state.json"
        state = json.loads(path.read_text())
        del state["design_context"]
        path.write_text(json.dumps(state))
        for data in (self.outcome("held"), self.observe("delegate", "troubleshooting")):
            self.assertTrue(data["uncertain"])
            self.assertIn("original approved driver", data["next_action"])
            self.assertIn("resume --answer ask", data["next_action"])

    def test_rejection_and_abandonment(self):
        p = self.p
        p.cli(*p.prepare("reject"), ok=False)
        data = self.outcome("blocked")
        self.assertIn("final audit", data["failures"])
        self.assertIn("repair", data["next_action"])
        p.cli("resume", ok=False)
        self.assertEqual(self.outcome("blocked"), data)
        p.cli("abandon", "--token", p.status()["token"])
        self.assertIs(self.outcome("abandoned")["uncertain"], False)
        self.assertEqual(self.observe("delegate", "coding")["outcome"], "abandoned")

    def test_revision_retains_superseded_work(self):
        p = self.p
        p.cli(*p.prepare("one"))
        old = p.status()
        path = self.directory / old["token"] / "state.json"
        before = path.read_bytes()
        p.git("switch", "-qc", "codex/revise")
        plan = p.root / ".milestone/plan.toml"
        plan.write_text(plan.read_text().replace("Write the file", "Use the corrected value"))
        p.git("commit", "-qam", "Revise goal")
        proposal = json.loads(p.cli("replan", "--json"))
        p.cli("replan", "--approve", proposal["token"])
        self.assertIn("superseded", self.outcome("paused")["prior_runs"])
        self.assertEqual(before, path.read_bytes())
        p.cli("resume", "--token", old["token"], ok=False)

    def test_unsafe_inputs_and_legacy_liveness(self):
        self.reject("delegate", "PRIVATE")
        self.reject("wait", "--PRIVATE")
        self.p.cli(*self.p.prepare("one"))
        folder = self.directory / self.p.status()["token"]
        for name in ("driver", "alert"):
            (folder / name).rename(folder / (name + ".old"))
        self.assertTrue(self.outcome("pending owner review")["uncertain"])
        path = folder / "state.json"
        data = json.loads(path.read_text())
        data["questions"] = {"PRIVATE": {"role": "coder", "message": "PRIVATE"}}
        path.write_text(json.dumps(data))
        self.reject("delegate", "testing")
        del data["questions"]
        path.write_text(json.dumps(data))
        (folder / "driver").symlink_to(path)
        before = path.read_bytes()
        self.reject("wait")
        self.reject("delegate", "research")
        self.reject("verify")
        self.assertEqual(path.read_bytes(), before)
