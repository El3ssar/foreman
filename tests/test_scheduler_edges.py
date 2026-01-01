"""Signal-driven edge cases using only disposable projects and local providers."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

from tests import test_pilot, test_scheduler_contract


KILL_PENDING = """
import os, signal, sys
sys.path.insert(0,sys.argv.pop(1))
from kit import engine
from kit.cli import main
original = engine.save
def save(path, data):
    original(path, data)
    if path.name == "state.json" and "pending" in data:
        os.kill(os.getpid(), signal.SIGKILL)
engine.save = save
sys.exit(main())
"""


KILL_INTEGRATION = """
import os, signal, sys
sys.path.insert(0,sys.argv.pop(1))
from kit import engine
from kit.cli import main
original = engine.integrate
def interrupt(*args):
    original(*args)
    # The checks returned, but the integration operation has not returned.
    os.kill(os.getpid(), signal.SIGKILL)
engine.integrate = interrupt
sys.exit(main())
"""


class SchedulerEdges(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = test_scheduler_contract.Scheduler()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.home, self.p = fixture.home, fixture.p

    def wait(self, predicate):
        deadline = time.monotonic() + 25
        while not predicate():
            self.assertLess(time.monotonic(), deadline, "barrier not reached")
            time.sleep(.025)

    def crash(self, *args, script=KILL_PENDING):
        process = subprocess.run([sys.executable, "-IB", "-c", script,
                                  test_pilot.CLI.parent, *args], cwd=self.p.root,
                                 capture_output=True, timeout=60, env=dict(os.environ, TMPDIR=str(self.home)))
        self.assertEqual(process.returncode, -signal.SIGKILL, process.stderr)

    def test_limits(self):
        graph = dict.fromkeys(["a", "b", "c", "d", "e", "f"], [])
        args = self.fixture.prepare(graph, pairs=3, coder="""
if name in 'abc':
    (home / ('coder-' + name)).touch()
    wait(lambda: all((home / ('coder-' + k)).exists() for k in 'abc'))
if name == 'c':
    wait(lambda: (home / 'overlap').exists())
""", check="""
import fcntl, os
def log(action):
    with (home/'activity').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        print(action, name, os.getpid(), file=stream, flush=True)
log('enter')
if name in ('a', 'b'):
    (home / ('check-' + name)).touch()
    wait(lambda: all((home / ('check-' + k)).exists() for k in 'ab'))
    (home/'overlap').touch()
log('leave')
""", readiness='[execution]\nparallel=2\nindependent=["a","b"]')
        self.p.cli(*args)
        state = self.fixture.ready(graph)
        live, peak = {}, 0
        for line in (self.home / "activity").read_text().splitlines():
            action, key, pid = line.split()
            if action == "enter":
                live[pid] = key
                peak = max(peak, len(live))
                self.assertLessEqual(len([v for v in live.values() if v not in ("a", "b")]), 1)
            else:
                self.assertEqual(live.pop(pid), key)
        self.assertFalse(live)
        self.assertEqual(peak, 2)
        starts, pairs = [], set()
        for row in state["scheduler_events"]:
            if row["event"] == "started":
                starts.append(row["task"])
                pairs.add(row["task"])
                self.assertLessEqual(len(pairs), 3)
            if row["event"] == "integration_wait":
                pairs.remove(row["task"])
        self.assertEqual(starts, list(graph))
        self.assertFalse(pairs)

    def test_pending_crash_with_sibling(self):
        graph = {"slow": [], "fast": [], "child": ["fast"]}
        args = self.fixture.prepare(graph, check="""
import os
if name == 'slow' and not (home/'release').exists():
    (home/'live').write_text(str(os.getpid()))
    wait(lambda: (home/'release').exists())
    (home/'drained').touch()
if name == 'fast':
    wait(lambda: (home/'live').exists())
""", readiness='[execution]\nparallel=2\nindependent=["slow","fast","child"]')
        p = self.p
        try:
            self.crash(*args)
            pending = p.status()
            self.assertEqual(pending["pending"]["task"], "fast")
            before = p.log.read_bytes()
            p.cli("resume", ok=False)
            self.assertEqual(p.log.read_bytes(), before)
            self.assertEqual(p.git("rev-parse", pending["ref"]), p.base)
        finally:
            (self.home / "release").touch()
        self.wait(lambda: (self.home / "drained").exists())
        pid = (self.home / "live").read_text()
        self.wait(lambda: subprocess.run(["ps", "-p", pid, "-o", "stat="],
                  text=True, capture_output=True, timeout=5).stdout.strip()[:1] in ("", "Z"))
        # A refused recovery is a clean stop, distinct from the original kill.
        manifest = Path(pending["tasks"]["fast"]["folder"]) / "step.json"
        original = manifest.read_bytes()
        try:
            manifest.write_bytes(original + b" ")
            p.cli("resume", ok=False)
            stopped = p.status()
            self.assertEqual(stopped["pending"], pending["pending"])
            self.assertEqual(stopped["scheduler_events"][-1]["event"], "finish")
            self.assertEqual(p.git("rev-parse", pending["ref"]), p.base)
        finally:
            manifest.write_bytes(original)
        p.cli("resume")
        state = self.fixture.ready(graph)
        gaps = [r["interrupted"] for r in state["scheduler_events"] if r["event"] == "recovery"]
        self.assertEqual(gaps, [True, False])
        self.assertEqual(state["tasks"]["fast"]["integrated"], pending["pending"]["tip"])
        self.assertEqual(p.log.read_text().count("coder "), 3)
        self.assertEqual(p.log.read_text().count("reviewer fast"), 1)

    def test_hold_and_failure(self):
        graph = {"ask": [], "broken": [], "scope": [], "later": ["broken"]}
        args = self.fixture.prepare(graph, pairs=3, coder="""
if name == 'scope':
    if not (home/'fixed').exists():
        Path('neighbor').write_text('outside scope')
    else:
        assert 'Restore ' + repr('neighbor') in prompt
        Path('neighbor').unlink()
if name == 'ask' and not (home/'fixed').exists():
    wait(lambda: (home/'breaking').exists() and (home/'rejected').exists())
    verdict = 'blocked'
elif name == 'broken' and not (home/'fixed').exists():
    (home/'breaking').touch()
    wait(lambda: 'ask' in state().get('questions',{}))
    sys.exit(7)
""")
        p = self.p
        # Hold the gap after the actual scope rejection until the sibling
        # question has been captured. The next coding admission must defer.
        script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
from kit import engine
from kit.cli import main
""" + self.fixture.common + """
original = engine.guard
def guard(*args):
    try:
        original(*args)
    except engine.CandidateFailure:
        (home/'rejected').touch()
        wait(lambda: 'ask' in state().get('questions', {}))
        raise
engine.guard = guard
sys.exit(main())
"""
        run = subprocess.run([sys.executable, "-IB", "-c", script, test_pilot.CLI.parent, *args],
                             cwd=p.root, capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 2, run.stderr)
        held = p.status()
        self.assertIn("ask", held["questions"])
        scope = held["tasks"]["scope"]
        self.assertEqual(scope["failure_kind"], "held")
        self.assertIn("Restore 'neighbor'", scope["finding"])
        self.assertEqual(p.log.read_text().count("coder scope"), 1)
        self.assertIn("coder exited 7", held["tasks"]["broken"]["finding"])
        self.assertIn("broken blocked", p.cli("status"))
        draft = Path(held["tasks"]["broken"]["draft"])
        before = p.log.read_bytes()
        p.cli("abandon", "--token", held["token"], ok=False)
        p.cli("resume", ok=False)
        self.assertEqual(before, p.log.read_bytes())
        self.assertNotIn(b"later", before)
        (self.home / "fixed").touch()
        p.cli("resume", "--answer", "ask", "Keep current value")
        state = self.fixture.ready(graph)
        self.assertEqual(state["tasks"]["scope"]["rounds"], 2)
        self.assertEqual(p.log.read_text().count("coder scope"), 2)
        self.assertEqual(state["answers"], [["ask", "Keep current value"]])
        self.assertEqual(state["tasks"]["broken"]["draft"], str(draft))
        self.assertIn("initial", draft.read_text())
        self.assertTrue(any("coder exited 7" in msg for _, msg in state["events"]))

    def pause(self):
        args = self.fixture.prepare({"base": [], "one": ["base"], "two": ["base"],
                                     "backlog": ["base"]}, coder="""
if name in ('one','two'):
    (home/name).touch()
    wait(lambda: (home/'release').exists())
""", check=f"""
flag = home/'pause-integration'
if name == 'base' and flag.exists() and any(
        r['event'] == 'integrating' for r in state()['scheduler_events']):
    import subprocess
    flag.unlink()
    subprocess.run([{str(test_pilot.CLI)!r}, 'pause'], cwd=home/'repo', check=True, timeout=10)
""")
        p = self.p
        with subprocess.Popen([test_pilot.CLI, *args], cwd=p.root, stdout=subprocess.DEVNULL) as driver:
            try:
                self.wait(lambda: all((self.home / key).exists() for key in ("one", "two")))
                p.cli("pause")
                p.cli("abandon", "--token", p.status()["token"], ok=False)
                (self.home / "release").touch()
                self.assertEqual(driver.wait(45), 2)
            finally:
                (self.home / "release").touch()
                if driver.poll() is None:
                    driver.kill()
        paused = p.status()
        self.assertEqual(paused["phase"], "paused")
        self.assertEqual(paused["tasks"]["base"]["status"], "integrated")
        self.assertNotIn("backlog", paused["tasks"])
        return paused

    def test_revision(self):
        old = self.pause()
        p = self.p
        p.git("switch", "-qc", "codex/revise")
        plan = p.root / ".milestone/plan.toml"
        plan.write_text(plan.read_text().replace('id = "one"\nafter = ["base"]\ngoal = "Write the file"',
                                                'id = "one"\nafter = ["base"]\ngoal = "Write the file carefully"'))
        p.git("commit", "-qam", "Revise plan")
        options = ["--recheck", "base", "Verify retained work"]
        draft = json.loads(p.cli("replan", *options, "--json", draft=True))
        self.assertNotIn("token", draft)
        proposal = json.loads(p.cli("replan", *options, "--review-design", "--json"))
        self.assertEqual(proposal["design_review"]["verdict"], "pass")
        self.assertEqual(proposal["impact"]["base"], "recheck")
        self.assertEqual(proposal["impact"]["one"], "reopen")
        p.cli("replan", *options, "--approve", proposal["token"])
        prior = json.loads(p.cli("status", "--token", old["token"], "--json"))
        self.assertEqual(prior["disposition"], "superseded")
        self.assertEqual(prior["scheduler_events"], old["scheduler_events"])
        p.cli("resume", "--token", old["token"], ok=False)
        p.cli("resume")
        ready = p.status()
        self.assertEqual(ready["phase"], "ready")
        self.assertEqual(ready["scheduler_events"][0]["previous_run"], old["token"])
        self.assertEqual(p.git("rev-parse", old["ref"]), old["tip"])
        self.assertEqual(p.log.read_text().count("coder base"), 1)
        self.assertTrue(Path(ready["tasks"]["base"]["evidence"]).is_dir())
        self.assertEqual(ready["audit"]["head"], ready["tip"])

    def test_pause_and_abandon(self):
        old = self.pause()
        p = self.p
        self.assertEqual(old["disposition"], "pending work")
        p.git("commit", "--allow-empty", "-qm", "Unrelated work")
        stale = json.loads(p.cli("status", "--json"))
        self.assertEqual(stale["phase"], "stale")
        self.assertEqual(stale["disposition"], "pending work")
        p.cli("abandon", "--token", old["token"])
        abandoned = json.loads(p.cli("status", "--json"))
        self.assertEqual(abandoned["disposition"], "abandoned")
        self.assertEqual(abandoned["tasks"], old["tasks"])
        self.assertEqual(p.git("rev-parse", old["ref"]), old["tip"])
        p.cli("resume", ok=False)
        opts = [*p.providers, "--pairs", "2"]
        token = json.loads(p.cli("preview", *opts, "--json"))["token"]
        (self.home / "pause-integration").touch()
        p.cli("run", *opts, "--approve", token, ok=False)
        drained = json.loads(p.cli("status", "--json"))
        self.assertEqual(drained["phase"], "paused")
        self.assertEqual(list(drained["tasks"]), ["base"])
        self.assertEqual(drained["tasks"]["base"]["status"], "integrated")
        self.assertEqual(p.git("rev-parse", drained["ref"]), drained["tasks"]["base"]["integrated"])
        p.cli("resume")
        ready = json.loads(p.cli("status", "--json"))
        self.assertEqual(ready["disposition"], "pending owner review")
        self.assertIn("abandoned", p.cli("status"))
        p.git("merge", "--ff-only", ready["tip"])
        landed = json.loads(p.cli("status", "--json"))
        self.assertEqual(landed["disposition"], "landed")
        self.assertEqual(landed["retained_runs"][0]["disposition"], "abandoned")

    def test_measurement(self):
        log = """
with (home/'clock').open('a') as stream:
    print(time.time(), name, ROLE, file=stream)
"""
        check = self.p.root / "check.py"
        check.write_text(check.read_text().replace("if name == 'accept':",
                         self.fixture.common + log.replace("ROLE", "'check'") + "\nif name == 'accept':"))
        graph = {"first": [], "parent": [], "child": ["first", "parent"]}
        args = self.fixture.prepare(graph, coder=log.replace("ROLE", "'coder'")+"""
if name == 'parent':
    wait(lambda: (home/'checking').exists())
""", reviewer=log.replace("ROLE", "'reviewer'")+"""
if name == 'parent' and not (home/'retry').exists():
    (home/'retry').touch()
    print('invalid')
    sys.exit()
if name == 'child' and 'Owner reply' not in prompt:
    verdict = 'blocked'
""", check="""
if name == 'first' and not (home/'checking').exists() and (home/'events').read_text().count('check first') == 2:
    (home/'checking').touch()
    wait(lambda: state()['tasks']['parent']['status'] == 'reviewed')
""", readiness='[execution]\nparallel=2\nindependent=["first","parent","child"]')
        p = self.p
        self.crash(*args, script=KILL_INTEGRATION)
        interrupted = p.status()["scheduler_events"]
        unfinished, = [r for r in interrupted if r["event"] == "operation_started"
                       and r["stage"] == "integration"]
        self.assertEqual(unfinished["task"], "first")
        self.crash("resume")
        crashed = p.status()
        self.assertEqual(crashed["scheduler_events"][:len(interrupted)], interrupted)
        self.assertEqual(crashed["pending"]["task"], "first")
        self.assertEqual(crashed["tasks"]["parent"]["status"], "reviewed")
        p.cli("resume", ok=False)
        held = p.status()
        self.assertIn("child", held["questions"])
        p.cli("resume", "--answer", "child", "Owner reply")
        state = self.fixture.ready(graph)
        rows = state["scheduler_events"]
        self.assertEqual(rows[:len(crashed["scheduler_events"])], crashed["scheduler_events"])
        self.assertEqual(len({r["attempt"] for r in rows}), 4)
        self.assertEqual([r["seq"] for r in rows], list(range(1, len(rows)+1)))
        self.assertTrue({"retry", "integration_wait", "integrating", "hold", "finish"}
                        <= {r["event"] for r in rows})
        recoveries = [r for r in rows if r["event"] == "recovery"]
        self.assertEqual([r["interrupted"] for r in recoveries], [True, True, False])
        self.assertEqual(recoveries[0]["previous"], unfinished["attempt"])
        self.assertGreaterEqual(recoveries[0]["gap_seconds"], 0)
        self.assertEqual(recoveries[0]["seq"], interrupted[-1]["seq"] + 1)
        waiting, = [r for r in rows if r["event"] == "integration_wait" and r["task"] == "parent"]
        promoted, = [r for r in rows if r["event"] == "integrating" and r["task"] == "parent"]
        self.assertLess(waiting["seq"], promoted["seq"])
        self.assertNotEqual(waiting["attempt"], promoted["attempt"])
        ends = {r["operation"]: r for r in rows if r["event"] == "operation_ended"}
        starts = [r for r in rows if r["event"] == "operation_started"]
        self.assertNotIn(unfinished["operation"], ends)
        self.assertEqual([r for r in starts if r["operation"] not in ends], [unfinished])
        starts.remove(unfinished)
        self.assertCountEqual([r["operation"] for r in starts], list(ends))
        for row in starts:
            end = ends[row["operation"]]
            self.assertEqual(row["attempt"], end["attempt"])
            self.assertLess(row["seq"], end["seq"])
        integrations = [r for r in starts if r["stage"] == "integration"]
        self.assertCountEqual([r["task"] for r in integrations], graph)
        for row in integrations:
            starts.remove(row)
        observed = (self.home / "clock").read_text().splitlines()
        for line in observed:
            at, name, role = line.split()
            stage = {"coder": "coding", "reviewer": "final audit" if name == "audit" else "review",
                     "check": "check " + name}[role]
            matches = [r for r in starts if r["stage"] == stage and (role == "check" or r["task"] == name)
                       and r["at"] <= float(at) <= ends[r["operation"]]["at"]]
            self.assertEqual(len(matches), 1, line)
            row = matches[0]
            self.assertEqual(row["attempt"], ends[row["operation"]]["attempt"])
            starts.remove(row)
        self.assertFalse(starts)
        self.assertNotIn("Owner reply", json.dumps(rows))
