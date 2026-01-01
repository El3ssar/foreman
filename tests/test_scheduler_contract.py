"""Signal-driven scheduling and restart cases. All processes and repos are disposable."""
import json
from pathlib import Path
import signal
import subprocess
import sys
import unittest

from tests import test_pilot


class Scheduler(unittest.TestCase):
    def setUp(self):
        p = self.p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.home = p.root.parent
        self.common = f"""
import json, time
home = Path({str(self.home)!r})
def wait(predicate):
    until = time.monotonic() + 18
    while not predicate():
        if time.monotonic() > until:
            raise TimeoutError("fixture barrier was never reached")
        time.sleep(.025)
def state():
    root = home / "repo/.git/milestone-kit"
    return json.loads((root / json.loads((root / "active.json").read_text()) / "state.json").read_text())
"""

    def prepare(self, graph, *, coder="", reviewer="", check="", pairs=2, readiness=""):
        p = self.p
        for role, body in (("coder", coder), ("reviewer", reviewer)):
            script = self.home / role
            marker = "print(json.dumps(dict(verdict=verdict"
            script.write_text(script.read_text().replace(marker, self.common + body + "\n" + marker))
        path = p.root / "check.py"
        path.write_text(path.read_text() + self.common + check)
        p.prepare(*graph)
        plan = p.root / ".milestone/plan.toml"
        spec = plan.read_text()
        for name, deps in graph.items():
            if deps:
                text = 'id = "' + name + '"'
                spec = spec.replace(text, text + "\nafter = " + json.dumps(deps))
        plan.write_text(spec + "\n" + readiness)
        p.git("add", ".")
        p.git("commit", "-qm", "Set dependency graph", "--allow-empty")
        p.base = p.git("rev-parse", "HEAD")
        opts = [*p.providers, "--pairs", str(pairs)]
        receipt = json.loads(p.cli("preview", *opts, "--json"))
        return ["run", *opts, "--approve", receipt["token"]]

    def ready(self, names):
        p = self.p
        state = p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["tip"], p.git("rev-parse", state["ref"]))
        self.assertEqual(state["audit"]["head"], state["tip"])
        self.assertEqual(state["audit"]["verdict"], "pass")
        self.assertEqual(p.log.read_text().splitlines().count("reviewer audit"), 1)
        self.assertCountEqual([e["task"] for e in state["edits"]], names)
        for name in names:
            self.assertEqual(state["tasks"][name]["status"], "integrated")
            self.assertEqual(p.git("show", state["tip"] + ":" + name), "initial")
        return state

    def test_release_and_join(self):
        graph = {"slow": [], "fast": [], "child": ["fast"], "join": ["slow", "child"]}
        args = self.prepare(graph, coder="""
if name == 'slow':
    (home/'active').touch()
    wait(lambda: (home/'child-started').exists())
elif name == 'fast':
    wait(lambda: (home/'active').exists())
elif name == 'child':
    assert Path('fast').is_file() and not Path('slow').exists()
    assert state()['tasks']['fast']['status'] == 'integrated'
    (home/'child-started').touch()
elif name == 'join':
    assert all(Path(k).is_file() for k in ['slow','fast','child'])
    assert all(state()['tasks'][k]['status'] == 'integrated' for k in ['slow','child'])
""")
        self.p.cli(*args)
        state = self.ready(graph)
        self.assertEqual(state["tasks"]["child"]["base"], state["tasks"]["fast"]["integrated"])
        self.assertEqual(self.p.log.read_text().count("coder "), 4)
        self.assertTrue((self.home / "child-started").exists())

    def test_refill_during_unrelated_integration(self):
        graph = {"slow": [], "fast": [], "other": []}
        args = self.prepare(graph, coder="""
if name == 'slow':
    wait(lambda: (home/'other').exists())
elif name == 'other':
    (home/'other').touch()
""", check="""
if name == 'fast' and (home/'events').read_text().splitlines().count('check fast') == 2:
    wait(lambda: (home/'other').exists())
    (home/'observed').touch()
""")
        self.p.cli(*args)
        self.ready(graph)
        self.assertTrue((self.home / "observed").exists())

    def test_hold_during_integration(self):
        graph = {"ask": [], "fast": [], "dependent": ["fast"]}
        args = self.prepare(graph, coder="""
if name == 'ask' and not (home/'answered').exists():
    wait(lambda: (home/'integrating').exists())
    verdict = 'blocked'
""", check="""
if name == 'fast' and (home/'events').read_text().splitlines().count('check fast') == 2:
    (home/'integrating').touch()
    wait(lambda: 'ask' in state().get('questions',{}))
    (home/'held').touch()
""")
        p = self.p
        p.cli(*args, ok=False)
        self.assertTrue((self.home / "held").exists())
        held = p.status()
        self.assertEqual(list(held["questions"]), ["ask"])
        self.assertEqual(held["tip"], p.base)
        self.assertEqual(p.git("rev-parse", held["ref"]), p.base)
        before = p.log.read_text()
        self.assertNotIn("dependent", before)
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_text(), before)
        (self.home / "answered").touch()
        p.cli("resume", "--answer", "ask", "Keep current value")
        self.ready(graph)
        self.assertEqual(p.log.read_text().splitlines().count("coder fast"), 1)
        self.assertEqual(p.log.read_text().splitlines().count("reviewer fast"), 1)

    def test_setup_and_rejection_overlap(self):
        graph = {"offline": [], "retry": [], "later": ["offline"]}
        prep = self.p.root / "ready.py"
        prep.write_text("from pathlib import Path\n" + self.common + """
if Path('offline').exists() and not (home/'restored').exists():
    (home/'outage').touch()
    wait(lambda: (home/'rejecting').exists())
    raise SystemExit(1)
""")
        cmd = json.dumps([sys.executable, "ready.py"])
        args = self.prepare(graph, reviewer="""
if name == 'retry' and verdict == 'revise':
    (home/'rejecting').touch()
    wait(lambda: (home/'outage').exists())
""", readiness=f"""
[readiness]
probe={cmd}
setup={cmd}
inputs=["ready.py"]
remedy="Restore fixture"
[execution]
parallel=2
independent=["offline","retry","later"]
""")
        p = self.p
        p.cli(*args, ok=False)
        held = p.status()
        self.assertEqual(held["tasks"]["offline"]["failure_kind"], "readiness")
        self.assertEqual(held["tasks"]["retry"]["status"], "integrated")
        self.assertEqual(p.git("show", held["tip"] + ":retry"), "fixed")
        self.assertNotIn("coder later", p.log.read_text())
        self.assertTrue((self.home / "outage").exists() and (self.home / "rejecting").exists())
        (self.home / "restored").touch()
        p.cli("resume")
        state = p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["audit"]["head"], state["tip"])
        self.assertCountEqual([e["task"] for e in state["edits"]], graph)
        calls = p.log.read_text().splitlines()
        for key, count in (("offline", 1), ("retry", 2), ("later", 1)):
            self.assertEqual(calls.count("coder " + key), count)
        self.assertEqual(calls.count("reviewer audit"), 1)

    def crash(self, when):
        graph = {"parent": [], "child": ["parent"]}
        args = self.prepare(graph)
        script = """
import os, signal, sys
sys.path.insert(0,sys.argv.pop(1))
from kit import engine
from kit.cli import main
when = sys.argv.pop(1)
original = engine.save
def save(path,data):
    if path.name == "state.json" and "pending" in data and when == "before":
        original(path,data)
        os.kill(os.getpid(),signal.SIGKILL)
    if path.name == "state.json" and data.get("tasks",{}).get("parent",{}).get("status") == "integrated" and when == "after":
        os.kill(os.getpid(),signal.SIGKILL)
    return original(path,data)
engine.save = save
sys.exit(main())
"""
        p = self.p
        child = subprocess.run([sys.executable, "-IB", "-c", script, test_pilot.CLI.parent, when, *args],
                               cwd=p.root, capture_output=True, timeout=60)
        self.assertEqual(child.returncode, -signal.SIGKILL, child.stderr)
        directory = p.root / ".git/milestone-kit"
        path = directory / json.loads((directory / "active.json").read_text()) / "state.json"
        state = json.loads(path.read_text())
        target = state["pending"]["tip"]
        self.assertNotEqual(target, p.base)
        self.assertEqual(state["tip"], p.base)
        self.assertEqual(p.git("rev-parse", state["ref"]), target if when == "after" else p.base)
        self.assertNotIn("coder child", p.log.read_text())
        p.cli("resume")
        final = self.ready(graph)
        self.assertEqual(final["tasks"]["parent"]["integrated"], target)
        self.assertEqual(final["tasks"]["child"]["base"], target)
        calls = p.log.read_text().splitlines()
        self.assertEqual(calls.count("coder parent"), 1)
        self.assertEqual(calls.count("reviewer parent"), 1)

    def test_crash_before_ref(self):
        self.crash("before")

    def test_crash_after_ref(self):
        self.crash("after")

        # Check the trace of the same crash, without repeating the scenario.
        state = self.p.status()
        events = state["scheduler_events"]
        seq = [row["seq"] for row in events]
        self.assertEqual(seq, sorted(set(seq)))
        self.assertGreaterEqual(len({row["attempt"] for row in events}), 2)
        for row in events:
            self.assertIsInstance(row["at"], (int, float))
            self.assertNotIn("prompt", row)
            self.assertNotIn("message", row)
        def one(task, event):
            item, = [e for e in events if e.get("task") == task and e["event"] == event]
            return item
        for key in ["parent", "child"]:
            ready = one(key, "eligible")
            start = one(key, "started")
            landed = one(key, "integrated")
            self.assertLess(ready["seq"], start["seq"])
            self.assertLess(start["seq"], landed["seq"])
            self.assertEqual(landed["tip"], state["tasks"][key]["integrated"])
            self.assertEqual(start["base"], state["tasks"][key]["base"])
        self.assertLess(one("parent", "integrated")["seq"], one("child", "eligible")["seq"])
        self.assertNotEqual(one("parent", "started")["attempt"], one("child", "started")["attempt"])
