"""Step recovery with local providers, disposable clones and injected Git failures."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
import unittest
from unittest.mock import patch

from kit import engine, plan, workers
from tests import test_pilot


class StepRecovery(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()

    @contextmanager
    def start(self, *names, owns=None):
        p = self.p
        p.prepare(*(names or ("one",)), owns=owns)
        spec = plan.load(p.root)
        options = json.loads(p.cli("preview", *p.providers, "--pairs", "2", "--json",
                                   draft=True))["options"]
        with engine.lock(p.root) as directory:
            token, _ = engine.approved(p.root, spec, options)
            yield engine.start(p.root, directory, spec, options, token), spec

    def inject(self, role, action):
        if role == "reviewer":
            return self.p.script_reviewer(action)
        script = self.p.root.parent / role
        original = script.read_text()
        marker = "print(json.dumps(dict(verdict=verdict"
        script.write_text(original.replace(marker, action + "\n" + marker))
        return lambda: script.write_text(original)

    def test_coder_runs_outside_git_directory(self):
        p = self.p
        args = p.prepare("retry")
        common = Path(p.git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
        self.inject("coder", f"assert not Path.cwd().resolve().is_relative_to(Path({str(common)!r}))")
        p.cli(*args)
        self.assertEqual(p.log.read_text().count("coder retry"), 2)

    def test_review_exhaustion_and_resume(self):
        p = self.p
        restore = self.inject("reviewer", """print('{"verdict":"revise","verdict":"pass","message":"ok"}')
sys.exit()""")
        p.cli(*p.prepare("one"), ok=False)
        task = p.status()["tasks"]["one"]
        self.assertEqual(task["step"], "review")
        self.assertNotIn("draft", task)
        self.assertNotIn("Untrusted draft", p.cli("status"))
        self.assertEqual(p.log.read_text().count("reviewer one"), 2)
        turn = Path(task["folder"]) / "1"
        logs = list(turn.glob("reviewer*.log"))
        self.assertEqual(len(logs), 2)
        self.assertTrue(all("revise" in log.read_text() for log in logs))
        restore()
        bundle = turn / "candidate.bundle"
        saved = bundle.read_bytes()
        bundle.write_bytes(saved + b"changed")
        before = p.log.read_text()
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_text(), before)
        self.assertEqual(p.status()["tip"], p.base)
        bundle.write_bytes(saved)
        p.cli("resume")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertEqual(p.log.read_text().count("reviewer one"), 3)
        self.assertEqual(len(list(turn.glob("reviewer*.log"))), 3)

    def test_audit_exhaustion_is_not_a_rejection(self):
        p = self.p
        restore = self.inject("reviewer", "if name == 'audit': print('pass'); sys.exit()")
        p.cli(*p.prepare("one"), ok=False)
        self.assertEqual(p.log.read_text().count("reviewer audit"), 2)
        self.assertNotIn("rejected", p.status())
        p.cli("repair", "--owns", "one", ok=False)
        restore()
        p.cli("resume")
        self.assertEqual(p.log.read_text().count("reviewer audit"), 3)
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertEqual(p.status()["phase"], "ready")

    def test_binary_draft_on_process_failure(self):
        p = self.p
        self.inject("coder", "Path('binary').write_bytes(bytes(range(256))); sys.exit(7)")
        p.cli(*p.prepare("one"), ok=False)
        state = p.status()
        self.assertIsNone(state["options"]["timeout"])
        self.assertEqual(engine.check_limit({"timeout": 12}), 12)
        task = state["tasks"]["one"]
        draft = Path(task["draft"])
        self.assertIn(b"GIT binary patch", draft.read_bytes())
        self.assertIn(str(draft), p.cli("status"))
        self.assertEqual(state["tip"], p.base)
        self.assertNotIn("reviewer", p.log.read_text())

    def test_blocked_draft_is_offered_to_retry(self):
        p = self.p
        restore = self.inject("coder", "verdict = 'blocked'")
        p.cli(*p.prepare("one"), ok=False)
        draft = Path(p.status()["tasks"]["one"]["draft"])
        original = draft.read_bytes()
        restore()
        self.inject("coder", f"""assert 'Untrusted draft' in prompt
assert {str(draft)!r} in prompt
assert b'initial' in Path({str(draft)!r}).read_bytes()""")
        p.cli("resume", "--answer", "one", "Use the corrected value")
        state = p.status()
        self.assertEqual(state["tasks"]["one"]["draft"], str(draft))
        self.assertIn(str(draft), p.cli("status"))
        self.assertEqual(draft.read_bytes(), original)
        self.assertEqual(p.git("show", state["tip"] + ":one"), "fixed")
        self.assertIn("reviewer one", p.log.read_text())

    def test_snapshot_failure_keeps_original_finding(self):
        p = self.p
        self.inject("coder", "sys.exit(7)")
        with self.start() as (path, spec), patch.object(
            engine, "snapshot", side_effect=engine.Stop("bad index")
        ):
            self.assertEqual(engine.drive(p.root, path, spec), 2)
        task = p.status()["tasks"]["one"]
        self.assertIn("coder exited 7", task["finding"])
        self.assertIn("bad index", task["finding"])
        self.assertEqual((Path(task["draft"]) / "one").read_text(), "initial")

    def test_bundle_exhaustion_resumes_committed_candidate(self):
        p = self.p
        real_git = engine.git
        attempts = []

        def race(root, command, *args):
            if command == "bundle" and args[0] == "create":
                attempts.append(root)
                raise engine.Stop("objects/pack/pack-abc.idx: No such file or directory")
            return real_git(root, command, *args)

        with self.start() as (path, spec), patch.object(engine, "git", race):
            self.assertEqual(engine.drive(p.root, path, spec), 2)
        self.assertEqual(len(attempts), 2)
        task = p.status()["tasks"]["one"]
        self.assertEqual(task["step"], "bundle")
        saved = json.loads((Path(task["folder"]) / "step.json").read_text())
        self.assertNotIn("reviewer", p.log.read_text())
        p.cli("resume")
        self.assertEqual(p.status()["tip"], saved["head"])
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertEqual(p.log.read_text().count("reviewer one"), 1)
        self.assertFalse(attempts[0].exists())

    def blocked_bundle(self):
        with self.start(owns={"one": ["one", "binary"]}) as (path, spec), patch.object(
            engine, "create_bundle", side_effect=engine.Stop("bundle unavailable")
        ) as create:
            self.assertEqual(engine.drive(self.p.root, path, spec), 2)
        work, bundle, _, tip = create.call_args.args
        self.addCleanup(shutil.rmtree, work.parent, ignore_errors=True)
        return work, bundle.parent, tip

    def test_missing_clone_restores_exact_commit(self):
        p = self.p
        self.inject("coder", "Path('binary').write_bytes(bytes(range(256)))")
        work, _, tip = self.blocked_bundle()
        shutil.rmtree(work.parent)
        p.cli("resume")
        self.assertEqual(p.status()["tip"], tip)
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertIn("reviewer one", p.log.read_text())
        self.assertFalse(work.parent.exists())

    def test_missing_clone_with_changed_patch_returns_to_coding(self):
        p = self.p
        work, turn, _ = self.blocked_bundle()
        shutil.rmtree(work)
        draft = turn / "draft.patch"
        changed = draft.read_bytes().replace(b"initial", b"changed")
        draft.write_bytes(changed)
        p.cli("resume", ok=False)
        state = p.status()
        self.assertEqual(state["tip"], p.base)
        self.assertEqual(state["tasks"]["one"]["step"], "coding")
        self.assertIn("Untrusted draft " + str(draft), p.cli("status"))
        self.assertNotIn("reviewer", p.log.read_text())
        self.inject("coder", f"assert 'Untrusted draft' in prompt and {str(draft)!r} in prompt")
        p.cli("resume")
        self.assertEqual(draft.read_bytes(), changed)
        self.assertEqual(p.log.read_text().count("coder one"), 2)

    def test_stale_bundle_cleans_clone(self):
        p = self.p
        work, turn, _ = self.blocked_bundle()
        with engine.lock(p.root) as directory:
            path = engine.load_state(directory)
            state = json.loads(path.read_text())
            state["answers"] = [["one", "New guidance"]]
            engine.save(path, state)
        p.cli("resume", ok=False)
        self.assertFalse(work.parent.exists())
        self.assertEqual(p.status()["tasks"]["one"]["draft"], str(turn / "draft.patch"))

    def test_interrupt_during_coding(self):
        p = self.p
        args = p.prepare("one")
        ready = p.root.parent / "ready"
        restore = self.inject("coder", f"""import time
Path({str(ready)!r}).write_text(str(Path.cwd()))
time.sleep(20)""")
        with subprocess.Popen([test_pilot.CLI, *args], cwd=p.root) as process:
            try:
                deadline = time.monotonic() + 10
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ready.exists())
                turn = Path(p.status()["tasks"]["one"]["folder"]) / "1"
                marker = turn / "workspace.json"
                work = Path(json.loads(marker.read_text()))
                self.assertEqual(work.resolve(), Path(ready.read_text()).resolve())
                process.send_signal(signal.SIGINT)
                self.assertEqual(process.wait(timeout=5), 130)
            finally:
                if process.poll() is None:
                    process.kill()
        self.assertIn(b"initial", (turn / "draft.patch").read_bytes())
        restore()
        p.cli("resume")
        self.assertEqual(p.status()["tasks"]["one"]["draft"], str(turn / "draft.patch"))

    def test_restart_with_only_workspace_marker(self):
        p = self.p
        with self.start() as (path, spec):
            folder = path.parent / "one-interrupted"
            turn = folder / "1"
            turn.mkdir(parents=True)
            work = p.root.parent / "interrupted"
            work.mkdir()
            (work / "one").write_text("unfinished")
            engine.save(turn / "workspace.json", str(work))
            state = json.loads(path.read_text())
            state["tasks"]["one"] = dict(status="running", folder=str(folder), base=p.base)
            engine.save(path, state)
            self.inject("coder", f"assert 'Untrusted draft' in prompt and {str(work)!r} in prompt")
            self.assertEqual(engine.drive(p.root, path, spec, retry=True), 0)
        self.assertIn(str(work), p.cli("status"))
        self.assertEqual((work / "one").read_text(), "unfinished")

    def test_corrupt_checkpoint_does_not_lose_sibling(self):
        p = self.p
        review = engine.review
        clones = []

        def corrupt(source, base, tip, prompt, opts, folder):
            if "Task one:" in prompt:
                clones.append(source)
                (folder.parent / "step.json").write_text('{"stage":')
                raise engine.Stop("interrupted")
            return review(source, base, tip, prompt, opts, folder)

        with self.start("one", "two") as (path, spec), patch.object(engine, "review", corrupt):
            self.assertEqual(engine.drive(p.root, path, spec), 2)
        tasks = p.status()["tasks"]
        self.assertFalse(clones[0].parent.exists())
        self.assertEqual(tasks["one"]["status"], "blocked")
        self.assertIn("interrupted", tasks["one"]["finding"])
        self.assertIn("Recovery evidence missing or changed", tasks["one"]["finding"])
        self.assertEqual(tasks["two"]["status"], "integrated")
        before = p.log.read_text()
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_text(), before)

    def test_stale_prompt_refuses_then_recodes(self):
        p = self.p
        restore = self.inject("reviewer", "print('invalid'); sys.exit()")
        p.cli(*p.prepare("one"), ok=False)
        restore()
        before = p.log.read_text()
        with engine.lock(p.root) as directory:
            path = engine.load_state(directory)
            state = json.loads(path.read_text())
            state["answers"] = [["one", "Use the corrected value"]]
            engine.save(path, state)
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_text(), before)
        self.assertEqual(p.status()["tasks"]["one"]["step"], "coding")
        p.cli("resume")
        self.assertEqual(p.git("show", p.status()["tip"] + ":one"), "fixed")
        self.assertEqual(p.log.read_text().count("coder one"), 2)

    def test_pack_race_exhaustion_and_stale_review(self):
        p = self.p
        real_git = engine.git
        attempts = []

        def race(root, command, *args):
            if command == "fetch":
                attempts.append(command)
                raise engine.Stop("fatal: objects/pack/pack-123.pack: No such file or directory")
            return real_git(root, command, *args)

        with self.start() as (path, spec):
            with patch.object(engine, "git", race):
                self.assertEqual(engine.drive(p.root, path, spec), 2)
        self.assertEqual(len(attempts), 2)
        task = p.status()["tasks"]["one"]
        self.assertEqual(task["step"], "integration")
        bundle = Path(task["bundle"])
        saved = bundle.read_bytes()
        verdict = bundle.parent / "1" / "verdict.json"
        original = verdict.read_text()
        verdict.write_text(original.replace(task["head"], p.base))
        before = p.log.read_text()
        p.cli("resume", ok=False)
        self.assertEqual(p.log.read_text(), before)
        self.assertEqual(p.status()["tip"], p.base)
        verdict.write_text(original)
        p.cli("resume")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(bundle.read_bytes(), saved)
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertEqual(p.log.read_text().count("reviewer one"), 1)

    def test_non_ancestor_base_returns_to_coding(self):
        p = self.p
        run = subprocess.run

        def divergent(argv, *args, **kwargs):
            if argv[3:5] == ["merge-base", "--is-ancestor"]:
                return subprocess.CompletedProcess(argv, 1, "", "")
            return run(argv, *args, **kwargs)

        with self.start() as (path, spec), patch.object(subprocess, "run", divergent):
            self.assertEqual(engine.drive(p.root, path, spec), 2)
        state = p.status()
        self.assertEqual(state["tip"], p.base)
        self.assertEqual(state["tasks"]["one"]["step"], "coding")
        p.cli("resume")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("coder one"), 2)
        self.assertEqual(p.log.read_text().count("reviewer one"), 2)

    def test_merge_conflict_recodes_on_integrated_tip(self):
        p = self.p
        # A Git directory rename conflicts with a sibling adding a distinct file.
        p.git("config", "--local", "merge.renames", "true")
        p.git("config", "--local", "merge.directoryRenames", "conflict")
        (p.root / "old").mkdir()
        (p.root / "old/source").write_text("one")
        # Make the rename integrate first without relying on declaration order.
        self.inject("reviewer", f"""
if name == 'two' and not Path('new/source').exists():
    import time
    directory = Path({str(p.root / ".git/milestone-kit")!r})
    checkpoint = directory / json.loads((directory / 'active.json').read_text()) / 'state.json'
    for _ in range(800):
        if json.loads(checkpoint.read_text())['tasks']['one']['status'] == 'integrated':
            break
        time.sleep(.025)
    else:
        raise TimeoutError('rename was held behind an unrelated reviewer')
""")
        args = p.prepare("one", "two", owns={
            "one": ["one", "old/source", "new/source"],
            "two": ["two", "old/addition", "new/addition", "shared"],
        })
        self.inject("coder", """if name == 'one':
    Path('old').rename('new')
else:
    moved = Path('new/source')
    folder = moved.parent if moved.exists() else Path('old')
    (folder / 'addition').write_text(name)
    Path('shared').write_text((moved.read_text() if moved.exists() else '') + name)""")
        p.cli(*args, ok=False)
        state = p.status()
        blocked, = [k for k, t in state["tasks"].items() if t["status"] == "blocked"]
        task = state["tasks"][blocked]
        self.assertEqual(task["step"], "coding")
        self.assertIn("Merge conflict", task["finding"])
        self.assertEqual(blocked, "two")
        self.assertIn("old/addition", task["finding"])
        self.assertEqual(state["tip"], state["tasks"]["one"]["head"])
        self.assertEqual(state["tasks"]["one"]["status"], "integrated")
        self.assertEqual(task["base"], p.base)
        self.assertEqual(p.git("show", state["tip"] + ":new/source"), "one")
        self.assertEqual(p.git("show", task["head"] + ":old/addition"), "two")
        p.cli("resume")
        ready = p.status()
        self.assertEqual(ready["phase"], "ready")
        self.assertEqual(ready["tasks"][blocked]["base"], state["tip"])
        self.assertEqual(p.log.read_text().count("coder " + blocked), 2)
        self.assertEqual(p.log.read_text().count("reviewer " + blocked), 2)
        self.assertIn(p.git("show", ready["tip"] + ":shared"), ("onetwo", "twoone"))
        self.assertEqual(p.log.read_text().count("coder one"), 1)
        self.assertEqual(p.log.read_text().count("reviewer one"), 1)
        tip = ready["tip"]
        self.assertEqual(ready["tasks"]["one"]["integrated"], state["tip"])
        self.assertEqual(ready["tasks"]["two"]["integrated"], tip)
        self.assertEqual(tip, p.git("rev-parse", ready["ref"]))
        self.assertEqual(tip, ready["tasks"]["two"]["head"])
        self.assertEqual(p.git("rev-parse", tip + "^"), state["tip"])
        self.assertEqual(p.git("ls-tree", tip, "--", "old"), "")
        self.assertEqual(p.git("show", tip + ":new/source"), "one")
        self.assertEqual(p.git("show", tip + ":new/addition"), "two")
        self.assertEqual(p.git("show", tip + ":one"), "initial")
        self.assertEqual(p.git("show", tip + ":two"), "initial")
        self.assertEqual(p.git("show", tip + ":shared"), "onetwo")

    def test_check_changes_return_to_coder(self):
        p = self.p
        execute = engine.execute
        defects = iter(["dirty", "move"])

        def mutate(cwd, *args):
            execute(cwd, *args)
            defect = next(defects, None)
            if defect == "dirty":
                (cwd / "untracked").touch()
            elif defect == "move":
                engine.git(cwd, "checkout", "--detach", p.base)

        with self.start() as (path, spec):
            with patch.object(engine, "execute", mutate):
                self.assertEqual(engine.drive(p.root, path, spec), 0)
        self.assertEqual(p.log.read_text().count("coder one"), 3)
        self.assertEqual(p.log.read_text().count("reviewer one"), 1)

    def test_repeated_check_timeout_returns_to_coder(self):
        p = self.p
        execute = engine.execute
        failures = iter([True, True])

        def timeout(cwd, argv, log, limit):
            if next(failures, False):
                raise subprocess.TimeoutExpired(argv, limit)
            execute(cwd, argv, log, limit)

        with self.start() as (path, spec):
            with patch.object(engine, "execute", timeout):
                self.assertEqual(engine.drive(p.root, path, spec), 2)
                task = p.status()["tasks"]["one"]
                self.assertEqual(task["step"], "checks")
                self.assertNotIn("draft", task)
                self.assertEqual(p.log.read_text().count("coder one"), 1)
                self.assertEqual(engine.drive(p.root, path, spec, retry=True), 0)
        self.assertEqual(p.log.read_text().count("coder one"), 2)
        self.assertEqual(p.log.read_text().count("reviewer one"), 1)

    def test_integration_timeout_retries_before_recoding(self):
        p = self.p
        execute = engine.execute

        def timeout(cwd, argv, log, limit):
            if log.parent.parent.name == "integration":
                raise subprocess.TimeoutExpired(argv, limit)
            execute(cwd, argv, log, limit)

        with self.start() as (path, spec), patch.object(engine, "execute", timeout):
            self.assertEqual(engine.drive(p.root, path, spec), 2)
            self.assertEqual(p.status()["tasks"]["one"]["step"], "integration")
            self.assertEqual(engine.drive(p.root, path, spec, retry=True), 2)
            self.assertEqual(p.status()["tasks"]["one"]["step"], "coding")
            self.assertEqual(p.log.read_text().count("coder one"), 1)
            self.assertEqual(p.log.read_text().count("reviewer one"), 1)
        p.cli("resume")
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().count("coder one"), 2)
        self.assertEqual(p.log.read_text().count("reviewer one"), 2)

    def test_active_marker_requires_live_lock(self):
        p = self.p
        p.cli(*p.prepare("one"))
        folder = Path(p.status()["tasks"]["one"]["folder"]) / "1"
        with engine.active(folder, "review"):
            item, = p.status()["active"]
            self.assertEqual(item["step"], "review")
            self.assertGreaterEqual(item["elapsed"], 0)
        engine.save(folder / ".active.json", dict(item, pid=os.getpid()))
        self.assertNotIn("active", p.status())
        for bad in ('{', '{"step":"coding","folder":"1"}', '{"started":0}'):
            with self.subTest(bad=bad), (folder / ".active.json").open("w") as marker:
                marker.write(bad)
                marker.flush()
                fcntl.flock(marker, fcntl.LOCK_EX)
                self.assertNotIn("active", p.status())

    def test_pack_retry_uses_fresh_destination(self):
        p = self.p
        p.prepare("one")
        real_git = engine.git
        targets = []

        def once(root, command, *args):
            if command == "clone":
                targets.append(args[-1])
                if len(targets) == 1:
                    args[-1].mkdir()
                    raise engine.Stop("objects/pack/pack-abc.idx: No such file or directory")
            return real_git(root, command, *args)

        destination = p.root.parent / "restored"
        with patch.object(engine, "git", once):
            engine.clone(p.root, destination, p.base)
        self.assertEqual(len(set(targets)), 2)
        self.assertEqual(engine.head(destination), p.base)

    def test_claude_conflicting_envelope(self):
        reply = self.p.root.parent / "reply"
        reply.write_text(json.dumps(dict(type="result", subtype="success", is_error=False,
                                         verdict="revise", result=json.dumps(
                                             dict(verdict="pass", message="ok")))))
        with self.assertRaises(ValueError):
            workers._parse(reply, "claude", "reviewer")
