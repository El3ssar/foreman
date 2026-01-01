"""Approval boundaries and durable recovery in disposable local projects."""
import errno
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit import display, engine, plan, replan, runner, workers
from tests import test_verification_policy
from tools import throughput_contract as contract


class Policy(unittest.TestCase):
    def setUp(self):
        fixture = test_verification_policy.Policy()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.load = fixture.load
        self.root = fixture.root
        self.policy = '[execution]\nparallel=3\nindependent=["other"]\nreusable=["other"]\n'

    def test_exact_sources(self):
        (self.root / "link").symlink_to("test.py")
        for path in ["missing", "link", "link/file", ".milestone/plan.toml", "A.txt", "a.txt/file",
                     "test.py/file", "./test.py", "a//b", "a/../b", ".GIT/config", "git~1/x"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.load(self.policy + f'sources={{other=["{path}"]}}')
        for field in ("weights={}", "sources={}", 'sources={other=["x","X"]}'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.load(self.policy + field)

    def test_revision_and_disclosure(self):
        def compare(old, new, a):
            tasks = {t["id"]: t for t in old["tasks"]}
            result = replan._analysis(old, new, tasks, set(tasks), {}, {replan.PLAN},
                                      set(), set(), SimpleNamespace(reason=[], recheck=[]), {})
            self.assertEqual(result["impact"], dict(a=a, b="recheck", last="recheck"))
            return " ".join(display.revision(result["changes"]))

        simple = self.load(self.policy)
        projected = self.load(self.policy + 'sources={other=["b.txt","test.py"]}')
        self.assertIn("sources", compare(simple, projected, "keep"))
        self.assertIn("b.txt", compare(projected, simple, "keep"))
        light = self.load(self.policy + "weights={other=1}")
        heavy = self.load(self.policy + "weights={other=3}")
        for old, new in [(light, heavy), (heavy, simple), (simple, light)]:
            self.assertIn("weights", compare(old, new, "recheck"))
        setup = contract.SETUP.replace("check.py", "test.py")
        enabled = self.load(setup)
        disabled = self.load(setup.replace("true", "false"))
        self.assertIn("exit 75", compare(disabled, enabled, "recheck"))
        self.assertIn("retry_setup=True", compare(enabled, disabled, "recheck"))


SETUP = ("setup", "exit_75", "probe_then_setup")
FETCH = ("fetch", "eagain", "verify_then_fetch")


class Durable(contract.Outage):
    def events(self, *expected):
        rows = self.p.status()["scheduler_events"]
        actual = [tuple(row[k] for k in ("step", "cause", "remedy", "outcome"))
                  for row in rows if row["event"] == "infra_retry"]
        self.assertEqual(actual, list(expected))

    def test_stale_permission(self):
        stale = self.setup_outage(1, approved=False)
        self.plan.write_text(self.plan.read_text() + "\nretry_setup=true\n")
        self.commit()
        preview = self.p.cli("preview", *self.p.providers, "--rounds", "1")
        for text in ("retry_setup", "exit 75", "idempotent", "local", "nonbillable"):
            self.assertIn(text, preview)
        self.p.cli(*stale, ok=False)
        self.assertEqual(self.calls(), [])

    def test_independent_recovery_on_resume(self):
        self.p.cli(*self.setup_outage(2, weighted=True), ok=False)
        exhausted = (*SETUP, "exhausted")
        self.events(exhausted)
        self.offline.write_text("1")
        self.p.cli("resume")
        self.events(exhausted, (*SETUP, "recovered"))
        self.ready_once()

    def test_retained_correction(self):
        self.setup_outage(2)
        script = self.p.root / "check.py"
        script.write_text(script.read_text() + f"""
if name == 'one' and Path(name).read_text() != 'fixed':
    Path({str(self.offline)!r}).write_text('2')
    sys.exit('Use the corrected value')
""")
        self.commit()
        args = [*self.p.providers, "--rounds", "2"]
        token = json.loads(self.p.cli("preview", *args, "--json"))["token"]
        self.p.cli("run", *args, "--approve", token, ok=False)
        self.assertEqual(self.p.status()["tasks"]["one"]["step"], "checks")
        self.offline.unlink()
        self.p.cli("resume", ok=False)
        self.assertEqual(self.p.status()["tasks"]["one"]["step"], "correction")
        self.assertEqual(self.calls().count("coder one"), 1)
        self.offline.unlink()
        self.p.cli("resume")
        self.assertEqual(self.p.status()["phase"], "ready")
        self.assertEqual(self.calls().count("coder one"), 2)
        self.assertEqual(self.calls().count("reviewer one"), 1)
        self.events((*SETUP, "exhausted"), (*SETUP, "exhausted"))

    def test_permanent_setup(self):
        self.p.cli(*self.setup_outage(1, code=17), ok=False)
        self.events()

    def test_fetch_once(self):
        contract.Recovery.git_fault(self, "once")
        self.events((*FETCH, "recovered"))
        self.ready_once()

    def test_fetch_resume(self):
        contract.Recovery.git_fault(self, "persistent")
        self.events((*FETCH, "exhausted"))
        self.p.cli("resume")
        self.events((*FETCH, "exhausted"))
        self.ready_once()

    def test_stale_bundle(self):
        original = engine.import_bundle
        failures = []

        def capture(*args, **kwargs):
            try:
                return original(*args, **kwargs)
            except engine.Stop as exc:
                failures.append(type(exc))
                raise

        with patch.object(engine, "import_bundle", capture):
            contract.Recovery.git_fault(self, "tampered")
        self.assertEqual(failures, [engine.Stop])
        status = self.p.cli("status").lower()
        self.assertIn("task bundle changed", status)
        self.assertNotIn("eagain", status)
        self.assertNotIn("process capacity", status)
        self.events((*FETCH, "exhausted"))
        before = self.calls()
        self.p.cli("resume", ok=False)
        self.events((*FETCH, "exhausted"))
        self.assertEqual(self.calls(), before)


class Barriers(contract.Project):
    def setUp(self):
        super().setUp()
        self.batch = workers.Batch()
        self.events = []

        def observe(event, key, **fields):
            if event == "infra_retry":
                self.events.append(fields)

        self.batch.trace = observe

    def test_setup_probe_success_and_hold(self):
        self.p.prepare("one")
        spec = plan.load(self.p.root)
        spec["readiness"] = dict(probe=["probe"], setup=["setup"], inputs=["check.py"],
                                 remedy="Restore fixture", retry_setup=True)
        shared = runner.Runner(self.home, spec, base=self.p.base)
        for case, error, outcomes in [
            ("ready", None, ["recovered"]),
            ("held", workers.Held, []),
            ("interrupted", engine.ReadinessFailure, []),
            ("changed", engine.ReadinessFailure, ["exhausted"]),
        ]:
            with self.subTest(case=case):
                self.events.clear()
                self.batch.held = False
                calls = []

                def execute(cwd, argv, log, timeout, **kwargs):
                    calls.append(argv[0])
                    if len(calls) <= 2:
                        return 1 if len(calls) == 1 else 75
                    if case == "held":
                        self.batch.held = True
                        return 1
                    if case == "changed":
                        (cwd / "check.py").write_text("pass")
                        return 1
                    return -9 if case == "interrupted" else 0

                with self.batch.task("one"), patch.object(engine, "execute", execute):
                    if error:
                        with self.assertRaises(error):
                            shared.prepare(self.p.root, self.home, 10)
                    else:
                        shared.prepare(self.p.root, self.home, 10)
                self.assertEqual(calls, ["probe", "setup", "probe"])
                self.assertEqual(self.events, [dict(step="setup", cause="exit_75",
                                                    remedy="probe_then_setup", outcome=o)
                                               for o in outcomes])

    def test_hold_after_fetch_preserves_outcome(self):
        bundle = self.home / "approved.bundle"
        bundle.write_bytes(b"fixture")
        attempts = []
        lock_available = threading.Event()

        def check_lock():
            if self.batch.lock.acquire(blocking=False):
                self.batch.lock.release()
                lock_available.set()

        def verified(*args):
            with self.batch.lock:
                self.batch.held = True

        def git(root, command, *args):
            if command == "bundle" and args[0] == "list-heads":
                return "tip refs/heads/approved"
            if command == "fetch":
                attempts.append(command)
                if len(attempts) == 1:
                    raise BlockingIOError(errno.EAGAIN, "temporary")
                other = threading.Thread(target=check_lock)
                other.start()
                other.join()
            if command == "rev-list":
                return "tip base"

        with self.batch.task("one"), patch.object(engine, "git", git), patch.object(engine, "guard", verified):
            engine.import_bundle(self.p.root, bundle, "base", "tip", engine.digest(bundle), {}, {})
        self.assertTrue(lock_available.is_set())
        self.assertTrue(self.batch.held)
        self.assertEqual(self.events, [dict(step="fetch", cause="eagain",
                                           remedy="verify_then_fetch", outcome="recovered")])

    def test_fetch_boundaries(self):
        bundle = self.home / "approved.bundle"
        bundle.write_bytes(b"fixture")
        temporary = BlockingIOError(errno.EAGAIN, "temporary")
        pack = engine.Stop("objects/pack/pack-abc.idx: No such file or directory")
        for faults, error, count, outcomes in [
            (["hold"], workers.Held, 1, []),
            (["cancel"], InterruptedError, 1, []),
            (["validation"], BlockingIOError, 0, []),
            ([engine.Stop("EAGAIN Resource temporarily unavailable")], engine.Stop, 1, []),
            ([PermissionError(errno.EACCES, "denied")], PermissionError, 1, []),
            ([pack, temporary], engine.FetchUnavailable, 2, []),
            ([temporary, pack], engine.Stop, 2, ["exhausted"]),
            ([temporary, InterruptedError()], InterruptedError, 2, []),
            ([temporary, KeyboardInterrupt()], KeyboardInterrupt, 2, []),
        ]:
            with self.subTest(faults=faults):
                self.batch.held = False
                self.batch.cancelled = False
                self.events.clear()
                calls = []

                def git(root, command, *args):
                    if command == "bundle" and args[0] == "list-heads":
                        return "tip refs/heads/approved"
                    if faults[0] == "validation":
                        raise temporary
                    if command == "fetch":
                        calls.append(command)
                        if faults[0] == "hold":
                            self.batch.held = True
                            raise temporary
                        if faults[0] == "cancel":
                            self.batch.cancel()
                            raise temporary
                        raise faults[len(calls) - 1]

                with self.batch.task("one"), patch.object(engine, "git", git), self.assertRaises(error) as caught:
                    engine.import_bundle(self.p.root, bundle, "base", "tip", engine.digest(bundle), {}, {})
                self.assertIs(type(caught.exception), error)
                if faults == [pack, temporary]:
                    self.assertIn("No EAGAIN retry attempted", str(caught.exception))
                    self.assertNotIn("exhausted", str(caught.exception))
                self.assertEqual(len(calls), count)
                self.assertEqual([e["outcome"] for e in self.events], outcomes)
