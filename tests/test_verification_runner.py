"""Small disposable check runs. Full discovery and replay are separate oracles."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

from kit import engine, runner, workers
from tests import test_pilot
from tools import verification_comparison as comparison


class Comparison(unittest.TestCase):
    def test_exact_coverage_and_alternating_replay(self):
        summary = {k: dict(exit_code=0, seconds=1)
                   for k in ("discovery", "partition", "replay", "live")}
        evidence = dict(started=["a", "b"], passed=["b", "a"])
        baseline = json.dumps(evidence)
        candidate = dict(status="passed", discovered=["a", "b"], results=[evidence])
        rows = [dict(optimized=flag, seconds=1 if flag else 2)
                for flag in (False, True, True, False, False, True)]
        rows.append(dict(baseline=2, candidate=1, ratio=0.5))

        def compare():
            return comparison.compare(summary, baseline, json.dumps(candidate),
                                      "\n".join(map(json.dumps, rows)))

        self.assertEqual(compare(), 0)
        evidence["passed"] = ["a", "a"]
        with self.assertRaisesRegex(ValueError, "coverage mismatch"):
            compare()
        evidence["passed"] = ["a", "b"]
        rows[1], rows[0] = rows[0], rows[1]
        with self.assertRaisesRegex(ValueError, "unmatched replay"):
            compare()
        rows[1], rows[0] = rows[0], rows[1]
        rows[-1]["ratio"] = 0.1
        with self.assertRaisesRegex(ValueError, "medians"):
            compare()


class Runner(unittest.TestCase):
    def setUp(self):
        p = self.p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.home = p.root.parent
        self.run_dir = self.home / "run"
        self.dependency = self.home / "dependency"
        self.dependency.write_text("pass")
        (p.root / ".milestone").mkdir()
        (p.root / ".milestone/closed-inputs.json").write_text(
            json.dumps({"a": [str(self.dependency)]}))
        self.commit()
        self.spec = dict(execution=dict(parallel=2, independent=list("abcd"), reusable=["a"]),
                         checks={k: [sys.executable, "-IB", "-c", "print('ok')"] for k in "abcd"})

    def commit(self):
        self.p.git("add", ".")
        self.p.git("commit", "-qm", "Fixture")
        self.sha = self.p.git("rev-parse", "HEAD")

    def check(self, names="a", directory=None):
        directory = directory or self.run_dir
        runner.Runner(directory, self.spec).check(self.p.root, self.sha, names,
                                                 directory / "checks", 10)
        return runner.report(directory)["checks"][-1]["outcome"]

    def test_comparison_requires_same_clean_candidate(self):
        with patch.object(comparison, "ROOT", self.p.root):
            source = comparison.identity()
            self.assertEqual(source["revision"], self.sha)
            self.assertEqual(source["tree"], self.p.git("rev-parse", "HEAD^{tree}"))
            self.assertFalse(source["dirty"])
            (self.p.root / "new").touch()
            with self.assertRaisesRegex(SystemExit, "clean"):
                comparison.identity()
            self.p.git("add", "new")
            with self.assertRaisesRegex(SystemExit, "clean"):
                comparison.identity()
            self.commit()
            with self.assertRaisesRegex(SystemExit, "changed"):
                comparison.unchanged(source)
            (self.p.root / "new").write_text("modified")
            with self.assertRaisesRegex(SystemExit, "clean"):
                comparison.identity()

    def test_budget_across_tasks_and_isolation(self):
        self.spec["execution"]["reusable"] = []
        for argv in self.spec["checks"].values():
            argv[-1] = "import os; print(os.getcwd(), os.getenv('TMPDIR'))"
        shared = runner.Runner(self.run_dir, self.spec)
        barrier = threading.Barrier(2, timeout=15)
        self.spec["execution"]["independent"] = list("bcd")
        # Make all four tasks contend before letting either initial check finish.
        queued = threading.Barrier(4, timeout=15)
        slots = shared.slots

        class Contention:
            def __enter__(self):
                queued.wait()
                return slots.__enter__()

            def __exit__(self, *args):
                return slots.__exit__(*args)

        shared.slots = Contention()
        lock = threading.Lock()
        seen = []
        active = 0
        peak = 0
        execute = engine.execute

        def overlap(cwd, argv, log, timeout, temporary=None):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(active, peak)
                self.assertLessEqual(active, 2)
                seen.append((cwd, temporary))
            barrier.wait()
            execute(cwd, argv, log, timeout, temporary=temporary)
            if temporary:
                self.assertEqual(log.read_text().strip(), f"{cwd.resolve()} {temporary}")
            with lock:
                active -= 1

        with patch.object(engine, "execute", overlap), ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(shared.check, self.p.root, self.sha, names,
                                self.run_dir / names, 10) for names in "abcd"]
            for job in jobs:
                job.result()
        self.assertEqual(peak, 2)
        for column in zip(*seen):
            self.assertEqual(len(set(column)), 4)
            self.assertFalse(any(path.exists() for path in column if path))
        self.assertEqual(sum(tmp is not None for _, tmp in seen), 3)

    def test_interleaved_serial_checks_keep_ignored_outputs(self):
        (self.p.root / ".gitignore").write_text("build\n")
        self.commit()
        self.spec["execution"]["independent"] = ["b"]
        for name, script in {
            "a": "Path('build').write_text('built')",
            "b": "assert not Path('build').exists()",
            "c": "assert Path('build').read_text() == 'built'",
        }.items():
            self.spec["checks"][name][-1] = "from pathlib import Path; " + script
        self.check("abc")
        self.assertEqual(runner.report(self.run_dir)["executed"], 3)

    def test_serial_groups_share_one_lock_across_tasks(self):
        self.spec["execution"]["independent"] = []
        shared = runner.Runner(self.run_dir, self.spec)
        together = threading.Barrier(2, timeout=10)
        entered = []

        def request(name):
            together.wait()
            shared.check(self.p.root, self.sha, [name], self.run_dir / name, 10)

        def observe(source, sha, names, folder, timeout, independent):
            self.assertFalse(independent)
            self.assertTrue(shared.serial.locked())
            entered.extend(names)

        with patch.object(shared, "group", observe), ThreadPoolExecutor(2) as pool:
            list(pool.map(request, "ab"))
        self.assertCountEqual(entered, "ab")

    def test_ignored_declaration_cannot_enable_reuse(self):
        (self.p.root / ".milestone/closed-inputs.json").unlink()
        (self.p.root / ".gitignore").write_text(".milestone/closed-inputs.json\n")
        self.commit()
        self.spec["execution"]["independent"] = []
        self.spec["checks"]["b"][-1] = (
            "from pathlib import Path; Path('.milestone').mkdir(exist_ok=True); "
            """Path('.milestone/closed-inputs.json').write_text('{"a":[]}')""")
        for _ in range(2):
            self.assertEqual(self.check("ba"), "passed")
        self.assertEqual(runner.report(self.run_dir)["executed"], 4)

    def test_cancelled_before_launch_is_not_executed(self):
        batch = workers.Batch()
        batch.cancel()
        with batch.task("task"), self.assertRaisesRegex(RuntimeError, "Batch interrupted"):
            self.check()
        report = runner.report(self.run_dir)
        self.assertEqual(report["executed"], 0)
        self.assertEqual(report["checks"][0]["outcome"], "unstarted")

    def test_elapsed_write_cannot_mask_failure(self):
        save = engine.save

        def fail_timing(path, data):
            if path.name.startswith("elapsed-"):
                raise OSError("no space")
            save(path, data)

        self.spec["checks"]["a"][-1] = "raise SystemExit(1)"
        with patch.object(engine, "save", fail_timing):
            with self.assertRaises(engine.CheckFailure):
                self.check()
            with self.assertRaises(workers.Held), engine.active(self.run_dir, "review"):
                raise workers.Held("defer")
        self.assertEqual(runner.report(self.run_dir)["executed"], 1)

    def test_defect_takes_priority_over_sibling_timeout(self):
        def fail(shared, cwd, sha, name, *args):
            if name == "a":
                raise engine.CheckTimeout("timeout")
            raise engine.CheckFailure("defect")

        with patch.object(runner.Runner, "one", fail), self.assertRaises(engine.CheckFailure):
            self.check("ab")

    def test_mid_batch_hold_preserves_pass_and_defers_queue(self):
        folder = self.run_dir / "checks"
        folder.mkdir(parents=True)
        (folder / "b.log").write_text("prior result")
        batch = workers.Batch()
        self.spec["execution"]["parallel"] = 1
        execute = engine.execute

        def hold(*args, **kwargs):
            execute(*args, **kwargs)
            with batch.lock:
                batch.held = True

        with batch.task("task"), patch.object(engine, "execute", hold), self.assertRaises(workers.Held):
            self.check("ab")
        self.assertEqual([r["outcome"] for r in runner.report(self.run_dir)["checks"]],
                         ["passed", "held"])
        self.assertFalse(any(path.is_dir() for path in folder.iterdir()))
        self.assertEqual((folder / "b.log").read_text(), "prior result")
        self.check("ab")
        self.assertEqual([r["outcome"] for r in runner.report(self.run_dir)["checks"]][-2:],
                         ["reused", "passed"])

    def test_cold_retry_drift_and_missing_log(self):
        self.assertEqual(self.check(), "passed")
        self.assertEqual(self.check(), "reused")
        self.assertEqual(self.check(directory=self.home / "other"), "passed")
        (self.run_dir / "checks/a.log").write_text("changed")
        self.assertEqual(self.check(), "passed")
        with patch.dict(os.environ, {"RUNNER_TEST": "private-value"}):
            self.assertEqual(self.check(), "passed")
            self.assertNotIn("private-value", (self.run_dir / "passes/a.json").read_text())
        self.assertEqual(self.check(), "passed")
        self.dependency.write_text("changed")
        self.assertEqual(self.check(), "passed")
        (self.p.root / "source").touch()
        self.commit()
        self.assertEqual(self.check(), "passed")
        self.spec["checks"]["a"][-1] = "print(42)"
        self.assertEqual(self.check(), "passed")
        (self.run_dir / "passes/a.json").write_text("{}")
        self.assertEqual(self.check(), "passed")
        self.dependency.unlink()
        self.assertEqual(self.check(), "passed")
        self.assertEqual(self.check(), "passed")

    def test_failure_is_never_reused(self):
        self.spec["checks"]["a"][-1] = (
            f"from pathlib import Path; raise SystemExit(Path({str(self.dependency)!r}).read_text() != 'pass')")
        self.assertEqual(self.check(), "passed")
        self.dependency.write_text("fail")
        for _ in range(2):
            with self.assertRaises(engine.CheckFailure):
                self.check()
        self.dependency.write_text("pass")
        self.assertEqual(self.check(), "passed")


class Integration(unittest.TestCase):
    def test_old_plan_two_pairs_overlap(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        # The default check limit must leave the two coder processes independent.
        script = p.root.parent / "coder"
        script.write_text(script.read_text() + f"""
import time
markers = Path({str(p.root.parent)!r})
(markers / name).touch()
deadline = time.monotonic() + 10
while not all((markers / n).exists() for n in ("one", "two")):
    if time.monotonic() >= deadline:
        sys.exit(1)
    time.sleep(0.02)
""")
        p.cli(*p.prepare("one", "two"))
        self.assertEqual(p.status()["phase"], "ready")
        self.assertEqual(p.log.read_text().splitlines().count("coder one"), 1)
        self.assertEqual(p.log.read_text().splitlines().count("coder two"), 1)

    def test_serial_pass_reused_but_acceptance_and_review_are_fresh(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.prepare("one")
        folder = p.root / ".milestone"
        command = [sys.executable, "-IB", "-c",
                   "from pathlib import Path; assert Path('one').read_text() == 'initial'"]
        plan = folder / "plan.toml"
        spec = plan.read_text().replace(
            json.dumps([sys.executable, "check.py", "one"]), json.dumps(command))
        plan.write_text(spec + '\n[execution]\nreusable=["one","accept"]\n')
        (folder / "closed-inputs.json").write_text('{"one":[]}')
        p.git("add", ".")
        p.git("commit", "-qm", "Declare a closed check")
        p.base = p.git("rev-parse", "HEAD")
        token = json.loads(p.cli("preview", *p.providers, "--json"))["token"]
        p.cli("run", *p.providers, "--approve", token)
        p.cli("verify")
        result = p.status()
        self.assertEqual(result["phase"], "ready")
        checks = result["verification"]["checks"]
        self.assertEqual([r["outcome"] for r in checks if r["name"] == "one"],
                         ["passed", "reused", "reused", "passed"])
        events = p.log.read_text().splitlines()
        self.assertEqual(events.count("check accept"), 2)
        self.assertEqual(events.count("reviewer audit"), 2)
