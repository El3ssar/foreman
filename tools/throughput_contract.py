"""Private, disposable projects. No live workers, network or installation needed."""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import engine, plan, runner, workers
from tests import test_pilot


class Project(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.home = p.root.parent
        self.folder = p.root / ".milestone"
        self.plan = self.folder / "plan.toml"

    def commit(self):
        p = self.p
        p.git("add", ".")
        p.git("commit", "-qm", "Declare fixture")
        p.base = p.git("rev-parse", "HEAD")

    def calls(self):
        return self.p.log.read_text().splitlines() if self.p.log.exists() else []


class Guidance(Project):
    def test_lead_and_skills(self):
        for name in ("plan", "workers"):
            words = " ".join((ROOT / "docs" / (name + ".md")).read_text().lower().split())
            self.assertRegex(words, r"delegat\w*[^.]{0,150}(fix|remedi|correct|finding|resolv|repair)")
            self.assertNotIn("the lead resolves routine issues", words)
        skills = list((ROOT / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(skills), 5)
        self.assertLessEqual(sum(len(s.read_text().split()) for s in skills), 377)

    def test_one_reply_per_open_question(self):
        p = self.p
        restore = p.script_reviewer("if name == 'ask': verdict = 'blocked'")
        p.cli(*p.prepare("ask"), ok=False)
        restore()
        held = json.loads(p.cli("delegate", "troubleshooting", "--json"))
        self.assertEqual(held["questions"], ["ask"])
        before = self.calls()
        p.cli("resume", ok=False)
        self.assertEqual(self.calls(), before)
        p.cli("resume", "--answer", "ask", "Keep initial")
        ready = p.status()
        self.assertEqual(ready["phase"], "ready")
        self.assertEqual(ready["answers"], [["ask", "Keep initial"]])
        before = self.calls()
        p.cli("resume", "--answer", "ask", "Replace it", ok=False)
        after = p.status()
        self.assertEqual(self.calls(), before)
        for key in ("answers", "tip", "audit"):
            self.assertEqual(after[key], ready[key])
        self.assertEqual(before.count("coder ask"), 1)
        for surface in (held["next_action"], p.cli("resume", "--help"), (ROOT / "README.md").read_text()):
            words = " ".join(surface.lower().split())
            self.assertNotRegex(words, r"last (reply|answer) continues")
            self.assertRegex(words, r"(last|final) open question")


POLICY = """
[execution]
parallel=3
independent=["one"]
reusable=["one"]
weights={one=2}
sources={one=["check.py","one"]}
"""
SETUP = """
[readiness]
probe=["p"]
setup=["s"]
inputs=["check.py"]
remedy="Restore fixture"
retry_setup=true
"""


class Policy(Project):
    def test_strict_opt_in(self):
        self.p.prepare("one")
        original = self.plan.read_text()
        for policy in [POLICY, SETUP]:
            self.plan.write_text(original + policy)
            plan.load(self.p.root)
        for policy in [
            POLICY + SETUP, SETUP.replace("true", "1"), SETUP.replace('setup=["s"]', ""),
            POLICY.replace("weights", "weight"), POLICY.replace('reusable=["one"]', ""),
            POLICY.replace("sources={one", "sources={accept"),
            *[POLICY.replace("one=2", field) for field in
              ("accept=1", "unknown=2", "one=true", "one=4", "one=0", "one=1.5")],
            *[POLICY.replace('["check.py","one"]', files) for files in
              ('[]', '["one","one"]', '["../file"]', '["/root"]', '[".git/index"]')],
        ]:
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.plan.write_text(original + policy)
                plan.load(self.p.root)


# Real computation and the same fault oracle in both arms. Count actual launches,
# independently of the driver's event labels. No timing threshold or synthetic delay.
CHECK = """
from pathlib import Path
import hashlib, os, sys
data = Path('one').read_bytes()
result = hashlib.pbkdf2_hmac('sha256', data, b'fixture', 250000)
reference = hashlib.pbkdf2_hmac('sha256', b'initial', b'fixture', 250000)
if result != reference:
    sys.exit('bad source')
if Path(sys.argv[1]).read_text() != 'good':
    sys.exit('bad dependency')
if os.getenv('FOREMAN_CHECK_SENTINEL') == 'deny':
    sys.exit('bad environment')
if 'deny' in sys.argv:
    sys.exit('bad command')
"""


class Verification(Project):
    def test_matched_execution_and_drift(self):
        p = self.p
        dep = self.home / "dependency"
        dep.write_text("good")
        self.folder.mkdir()
        (self.folder / "closed-inputs.json").write_text(json.dumps({"one": [str(dep)]}))
        (p.root / "check.py").write_text(CHECK)
        source = p.root / "one"
        source.write_text("initial")
        other = p.root / "other"
        heads = []
        for i in range(4):
            other.write_text(str(i))
            self.commit()
            heads.append(p.base)
        source.write_text("defect")
        self.commit()
        bad = p.base
        execute = engine.execute
        for projected in (False, True):
            with self.subTest(projected=projected):
                directory = self.home / str(projected)
                policy = dict(parallel=1, independent=["one"], reusable=["one"])
                if projected:
                    policy["sources"] = {"one": ["check.py", "one"]}
                command = [sys.executable, "-IB", "check.py", str(dep)]
                spec = dict(execution=policy, checks=dict(one=command))
                batch = runner.Runner(directory, spec)
                launches = []

                def observe(cwd, argv, *args, **kwargs):
                    launches.append(argv)
                    if projected:
                        self.assertEqual({f.name for f in cwd.iterdir()}, {"check.py", "one"})
                    return execute(cwd, argv, *args, **kwargs)

                def check(head):
                    batch.check(p.root, head, ["one"], directory / "checks", 20)

                with patch.object(engine, "execute", observe):
                    for head in heads:
                        check(head)
                    self.assertEqual(len(launches), 1 if projected else len(heads))
                    for _ in range(2):
                        with self.assertRaisesRegex(engine.CheckFailure, "bad source"):
                            check(bad)
                    if not projected:
                        continue
                    check(heads[-1])
                    dep.write_text("deny")
                    with self.assertRaisesRegex(engine.CheckFailure, "bad dependency"):
                        check(heads[-1])
                    dep.write_text("good")
                    check(heads[-1])
                    with patch.dict(os.environ, FOREMAN_CHECK_SENTINEL="deny"):
                        with self.assertRaisesRegex(engine.CheckFailure, "bad environment"):
                            check(heads[-1])
                    check(heads[-1])
                    command.append("deny")
                    with self.assertRaisesRegex(engine.CheckFailure, "bad command"):
                        check(heads[-1])
                    command.pop()
                    check(heads[-1])
                    for log in directory.rglob("one.log"):
                        log.write_text("corrupted")
                    count = len(launches)
                    check(heads[-1])
                    self.assertEqual(len(launches), count + 1, "tampered evidence reused")

                # Keep the projection, remove trustworthy closure. Neither a missing
                # dependency nor a malformed declaration justifies skipping execution.
                command[:] = [sys.executable, "-IB", "-c", "print('ok')"]
                source.write_text("initial")
                self.commit()
                dep.unlink()
                for malformed in (False, True):
                    if malformed:
                        (self.folder / "closed-inputs.json").write_text("{")
                        self.commit()
                    count = len(launches)
                    with patch.object(engine, "execute", observe):
                        check(p.base)
                        check(p.base)
                    self.assertEqual(len(launches), count + 2, "uncertain inputs reused")

    def test_full_candidate_and_explicit_verification(self):
        p = self.p
        p.prepare("one", "two")
        self.plan.write_text(self.plan.read_text().replace('id = "two"', 'id = "two"\nafter=["one"]')
                             + POLICY.replace("weights={one=2}", ""))
        (self.folder / "closed-inputs.json").write_text('{"one":[]}')
        # Count launches through receipts here. The isolated check does not
        # write an external call log or depend on unrelated project files.
        script = p.root / "check.py"
        script.write_text("import sys\nfrom pathlib import Path\nif sys.argv[1]=='one':\n"
                          "    sys.exit(Path('one').read_text() != 'initial')\n" + script.read_text())
        self.commit()
        opts = p.providers
        token = json.loads(p.cli("preview", *opts, "--json"))["token"]
        p.cli("run", *opts, "--approve", token)
        p.cli("verify")
        state = p.status()
        self.assertEqual(state["phase"], "ready")
        checks = state["verification"]["checks"]
        rows = [r for r in checks if r["name"] == "one"]
        self.assertTrue(any(r["outcome"] == "reused" and r["head"] == state["tip"]
                            and r["stage"].startswith("integration/") for r in rows))
        for name in ("one", "two", "accept"):
            final = [r for r in checks if r["name"] == name and r["stage"].startswith("audit-")]
            self.assertEqual([(r["outcome"], r["head"]) for r in final], [("passed", state["tip"])] * 2)
        for event in ("reviewer one", "reviewer two"):
            self.assertEqual(self.calls().count(event), 1)
        for event in ("check accept", "reviewer audit"):
            self.assertEqual(self.calls().count(event), 2)


class Capacity(Project):
    def test_overlap_and_shared_limit(self):
        from kit import capacity

        p = self.p
        self.commit()
        directory = self.home / "run"
        spec = dict(execution=dict(parallel=3, independent=["heavy", "next"],
                                   weights={"heavy": 2, "next": 2}, reusable=[]),
                    checks={k: [sys.executable, "-IB", "-c", "print('ok')"]
                            for k in ("serial", "tail", "heavy", "next")})
        shared = runner.Runner(directory, spec)
        entered = threading.Barrier(3, timeout=20)
        blocked = threading.Event()
        dispatch = engine.execute
        order, paths, waits = [], {}, []

        def observe(cwd, argv, log, timeout, **kw):
            name = log.stem
            order.append(name)
            paths[name] = cwd
            if name in ("serial", "heavy"):
                entered.wait()  # The same request must overlap both checks.
                self.assertTrue(blocked.wait(20), "second task escaped shared budget")
            return dispatch(cwd, argv, log, timeout, **kw)

        def queued(name, weight):
            waits.append((name, weight))
            blocked.set()

        with patch.object(engine, "execute", observe), patch.object(capacity, "queued", queued), \
                ThreadPoolExecutor(2) as pool:
            first = pool.submit(shared.check, p.root, p.base, ["serial", "heavy", "tail"],
                                directory / "first", 20)
            entered.wait()
            second = pool.submit(shared.check, p.root, p.base, ["next"], directory / "second", 20)
            first.result()
            second.result()
        self.assertIn(("next", 2), waits)
        self.assertCountEqual(order, spec["checks"].keys())
        self.assertLess(order.index("serial"), order.index("tail"))
        self.assertEqual(paths["serial"], paths["tail"])
        self.assertEqual(len(set(paths.values())), 3)

    def test_fifo_without_bypass(self):
        from kit import capacity

        p = self.p
        self.commit()
        directory = self.home / "run"
        names = ["first", "heavy", "light"]
        spec = dict(execution=dict(parallel=3, independent=names, weights={"first": 2, "heavy": 2},
                                   reusable=[]),
                    checks={k: [sys.executable, "-IB", "-c", "print('ok')"] for k in names})
        shared = runner.Runner(directory, spec)
        # One free unit cannot let late light work skip the waiting heavy job.
        started, waiting, last = (threading.Event() for _ in names)
        dispatch = engine.execute

        def observe(cwd, argv, log, timeout, **kw):
            if log.stem == "first":
                started.set()
                self.assertTrue(last.wait(20), "light bypassed heavy")
            return dispatch(cwd, argv, log, timeout, **kw)

        def queued(name, weight):
            if name == "heavy":
                waiting.set()
            if name == "light":
                last.set()

        with patch.object(engine, "execute", observe), patch.object(capacity, "queued", queued), \
                ThreadPoolExecutor(3) as pool:
            jobs = []
            for name, event in zip(names, (started, waiting, last)):
                jobs.append(pool.submit(shared.check, p.root, p.base, [name], directory / name, 20))
                self.assertTrue(event.wait(20), name)
            for job in jobs:
                job.result()

    def test_hold_stops_weighted_queue(self):
        p = self.p
        self.commit()
        spec = dict(execution=dict(parallel=2, independent=["a", "b"], weights={"a": 2, "b": 2},
                                   reusable=[]),
                    checks={k: [sys.executable, "-IB", "-c", "print('ok')"] for k in "ab"})
        batch = workers.Batch()
        dispatch = engine.execute
        launched = []

        def hold(*args, **kw):
            dispatch(*args, **kw)
            with batch.lock:
                launched.append(True)
                batch.held = True

        directory = self.home / "run"
        with batch.task("one"), patch.object(engine, "execute", hold), self.assertRaises(workers.Held):
            runner.Runner(directory, spec).check(p.root, p.base, list("ab"), directory / "checks", 20)
        self.assertEqual(len(launched), 1)


class Outage(Project):
    def setup_outage(self, failures, *, code=75, approved=True, weighted=False):
        p = self.p
        p.prepare("one")
        self.traces = self.home / "trace"
        self.offline = self.home / "outage"
        self.offline.write_text(str(failures))
        script = p.root / "prepare.py"
        script.write_text(f"""
from pathlib import Path
import sys
if not Path('one').exists():
    sys.exit(0)  # Only checks after the paid coding attempt encounter the outage.
trace = Path({str(self.traces)!r})
with trace.open('a') as log:
    print(sys.argv[1], file=log)
flag = Path({str(self.offline)!r})
if not flag.exists():
    sys.exit(0)
if sys.argv[1] == "probe":
    sys.exit(1)
n = int(flag.read_text())
if n:
    flag.write_text(str(n-1))
    sys.exit({code})
flag.unlink()
""")
        setting = SETUP.replace("check.py", "prepare.py").replace("Restore fixture", "Restore private-canary")
        for cmd, key in (("probe", "p"), ("setup", "s")):
            setting = setting.replace(json.dumps([key]), json.dumps([sys.executable, "prepare.py", cmd]))
        if not approved:
            setting = setting.replace("retry_setup=true", "")
        if weighted:
            setting += '\n[execution]\nparallel=2\nindependent=["one","accept"]\nweights={one=2,accept=2}\n'
        self.plan.write_text(self.plan.read_text() + setting)
        self.commit()
        args = [*p.providers, "--rounds", "1"]
        token = json.loads(p.cli("preview", *args, "--json"))["token"]
        return ["run", *args, "--approve", token]

    def ready_once(self):
        state = self.p.status()
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(state["tasks"]["one"]["rounds"], 1)
        for event in ("coder one", "reviewer one", "reviewer audit"):
            self.assertEqual(self.calls().count(event), 1, event)


class Recovery(Outage):
    def test_transient_after_coding(self):
        self.p.cli(*self.setup_outage(1))
        self.assertEqual(self.traces.read_text().splitlines()[:5],
                         ["probe", "setup", "probe", "setup", "probe"])
        self.ready_once()

    def test_bounded_and_resumable(self):
        p = self.p
        p.cli(*self.setup_outage(5), ok=False)
        self.assertEqual(self.traces.read_text().splitlines().count("setup"), 2)
        task = p.status()["tasks"]["one"]
        self.assertEqual(task["step"], "checks")
        self.assertEqual(task["failure_kind"], "readiness")
        self.assertEqual(self.calls(), ["coder one"])
        status = p.cli("status").lower()
        for phrase in ("setup", "75", "resume"):
            self.assertIn(phrase, status)
        self.assertRegex(status, r"retr(y|ied)|attempts?|exhaust")
        self.offline.unlink()
        p.cli("resume")
        self.ready_once()

    def test_unapproved_setup_retry(self):
        self.p.cli(*self.setup_outage(1, approved=False), ok=False)
        self.assertEqual(self.traces.read_text().splitlines(), ["probe", "setup"])
        self.assertEqual(self.calls(), ["coder one"])

    def test_permanent_failure(self):
        self.p.cli(*self.setup_outage(1, code=17), ok=False)
        self.assertEqual(self.traces.read_text().splitlines(), ["probe", "setup"])
        self.assertEqual(self.calls(), ["coder one"])

    def git_fault(self, kind):
        p = self.p
        p.prepare("one")
        spec = plan.load(p.root)
        options = json.loads(p.cli("preview", *p.providers, "--pairs", "2", "--json",
                                   draft=True))["options"]
        git = engine.git
        attempts = []
        checks = []

        def fault(root, command, *args):
            if command == "bundle" and args[0] in ("verify", "list-heads") and root == p.root:
                checks.append(args[0])
            if command == "fetch" and root == p.root:
                attempts.append(checks.copy())
                checks.clear()
                if len(attempts) == 1 or kind == "persistent":
                    self.assertIn("reviewer one", self.calls())
                    if kind == "tampered":
                        bundle = next(arg for arg in args if str(arg).endswith("approved.bundle"))
                        with Path(bundle).open("ab") as out:
                            out.write(b"altered")
                    raise BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")
            return git(root, command, *args)

        with engine.lock(p.root) as directory:
            token, _ = engine.approved(p.root, spec, options)
            path = engine.start(p.root, directory, spec, options, token)
            with patch.object(engine, "git", fault):
                result = engine.drive(p.root, path, spec)
        self.assertEqual(result, 0 if kind == "once" else 2)
        self.assertEqual(len(attempts), 1 if kind == "tampered" else 2)
        for evidence in attempts:
            self.assertIn("list-heads", evidence)
            self.assertIn("verify", evidence)
        if kind != "once":
            state = p.status()
            self.assertEqual(state["tip"], p.base)
            self.assertEqual(state["tasks"]["one"]["step"], "integration")
            self.assertNotIn("reviewer audit", self.calls())

    def test_post_review_retry(self):
        self.git_fault("once")
        self.ready_once()

    def test_exhausted_fetch_resume(self):
        self.git_fault("persistent")
        status = self.p.cli("status").lower()
        self.assertRegex(status, "fetch|bundle import")
        self.assertRegex(status, "temporar|eagain")
        self.p.cli("resume")
        self.ready_once()

    def test_changed_bundle_stops_before_retry(self):
        self.git_fault("tampered")
        self.assertIn("bundle", self.p.status()["tasks"]["one"]["finding"].lower())


class Evidence(Outage):
    def test_sanitized_recovery_totals(self):
        p = self.p
        p.cli(*self.setup_outage(2, weighted=True), ok=False)
        for repaired in (False, True):
            if repaired:
                self.offline.write_text("1")
                from kit import capacity

                waiting = threading.Event()
                execute = engine.execute

                def observe(cwd, argv, log, timeout, **kw):
                    if log.parent.name.startswith("audit-"):
                        self.assertTrue(waiting.wait(20), "expected contention during final checks")
                    return execute(cwd, argv, log, timeout, **kw)

                with engine.lock(p.root) as directory, patch.object(engine, "execute", observe), \
                        patch.object(capacity, "queued", lambda name, weight: waiting.set()):
                    path = engine.load_state(directory)
                    self.assertEqual(engine.drive(p.root, path, plan.load(p.root), retry=True), 0)
                self.assertTrue(waiting.is_set())
                self.ready_once()
            raw = p.cli("report", "--json")
            report = p.cli("report")
            self.assertLessEqual(len(report.splitlines()), 12)
            self.assertEqual(report.count("Next:"), 1)
            for hidden in ("private-canary", str(self.home)):
                self.assertNotIn(hidden, raw + report)
            totals = json.loads(raw)["throughput"]
            self.assertEqual(totals["exhausted"], 1)
            self.assertEqual(totals["recoveries"], int(repaired))
            self.assertGreaterEqual(totals["resource_wait_seconds"], 0)
            if repaired:
                self.assertGreater(totals["resource_wait_seconds"], 0)
            else:
                self.assertIn("setup", report.lower())
                self.assertIn("75", report)
                self.assertRegex(report.lower(), r"retr(y|ied)|attempts?|exhaust")


if __name__ == "__main__":
    unittest.main()
