"""Focused controls independent of the long scheduler runs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests import test_pilot
from tools import validation_baseline as workload
from tools import validation_scenarios as scenarios
from tools.validation_scale import capacity, compare, controls, graph_full, intervals, match_checks, measure
from tools.validation_gate import validate


class Scale(unittest.TestCase):
    def test_immediate_review_includes_head_observation(self):
        # A fast scripted verdict alone can fit inside a single clock tick.
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            script = {"home": home}
            exec(workload.COMMON, script)
            clock = Mock()
            clock.time.return_value = 10

            def git(*args):
                self.assertEqual(args, ("rev-parse", "HEAD"))
                clock.time.return_value = 10.01
                return "a" * 40

            script.update(time=clock, git=git)
            script["record"]("reviewer", "a", clock.time(), "pass")
            self.assertEqual(json.loads((home / "samples").read_text()),
                             ["reviewer", "a", 10, 10.01, "a" * 40, "pass"])

    def test_receipt_order_with_interleaved_processes(self):
        rows = [
            ("command", ["a", "x"], 1, 7), ("command", ["b", "y"], 2, 8),
            ("envelope", "y", 1, 9), ("envelope", "x", 0, 10),
            ("verification", "a", 0, 11), ("verification", "b", 1, 12),
            ("receipt", ["002.json", "x"], None, 10),
            ("receipt", ["001.json", "y"], None, 9)]
        checks = [["check", "b", 3, 5, "b"], ["check", "a", 3, 6, "a"]]
        commands, envelopes, work = match_checks(rows, checks)
        self.assertEqual(commands, ((2, 8), (1, 7)))
        self.assertEqual(work, ((1, 9), (0, 10)))
        self.assertEqual(envelopes, ((1, 9), (0, 10)))
        for bad in (checks[:1], [checks[0]] * 2, [checks[0], ["check", "a", 3, 8, "a"]]):
            with self.assertRaisesRegex(ValueError, "check"):
                match_checks(rows, bad)

    def test_archived_plan_preview(self):
        with workload.project(workload.SMALL, 2, True) as (p, args, digest):
            path = p.root / ".milestone/plan.toml"
            current = path.read_text()
            self.assertIn('owns=["d", "patch"]', current)
            legacy = "\n".join(line for line in current.splitlines() if not line.startswith("owns="))
            path.write_text(legacy)
            p.git("commit", "-qam", "Remove file assignments")
            self.assertNotIn("owns=", p.git("show", "HEAD:.milestone/plan.toml"))
            result = subprocess.run([test_pilot.CLI, "preview", *args[1:-2], "--json"],
                                    cwd=p.root, text=True, capture_output=True, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing owns", result.stderr)
            path.write_text(current)
            p.git("commit", "-qam", "Assign exact files")
            self.assertEqual(p.git("show", "HEAD:.milestone/plan.toml"), current)
            reviewed = json.loads(p.cli("preview", *args[1:-2], "--json"))
            self.assertTrue(reviewed["token"])
            self.assertNotEqual(reviewed["token"], args[-1])
            self.assertIn("--owns", p.cli("repair", "--help"))
        with workload.project(workload.SMALL, 2, True) as (_, _, repeat):
            self.assertEqual(digest, repeat)

    def test_held_checkpoint(self):
        p = Mock()
        p.root = test_pilot.CLI
        state = dict(next_action="resume --answer ask", questions={"ask": {}},
                     tasks={"seed": {"status": "integrated"}, "ask": {"status": "blocked"},
                            "fast": {"status": "reviewed"}}, verification={"executed": 4})
        report = dict(next_action=state["next_action"], outcome="held", integrated=1, blocked=1,
                      reviewed=1, pending_integration=False, open_questions=1,
                      activity={"holds": 1}, checks={"executed": 4})
        human = "held\nNext: " + state["next_action"]
        p.cli.side_effect = [json.dumps(state), human, json.dumps(report)]
        self.assertEqual(scenarios.inspect(p, "held"), (state, {"holds": 1}))
        for field in ("open_questions", "reviewed", "integrated", "blocked"):
            p.cli.side_effect = [json.dumps(state), human, json.dumps({**report, field: 0})]
            with self.assertRaises(ValueError):
                scenarios.inspect(p, "held")

    def test_graph(self):
        graph = graph_full()
        self.assertEqual(len(graph), 49)
        ancestors = {}
        for key, deps in graph.items():
            ancestors[key] = set(deps).union(*(ancestors[k] for k in deps))
        self.assertEqual(ancestors["join"], set(graph) - {"join"})
        self.assertEqual(sum(not deps for deps in graph.values()), 8)
        self.assertEqual(len(graph["join"]), 8)

    def test_interval_union(self):
        self.assertEqual(intervals([(1, 5), (2, 4), (3, 6), (6, 8), (9, 10)]), (8, 3))
        with self.assertRaisesRegex(ValueError, "positive interval"):
            intervals([(3, 2)])

    def test_idle_slot_seconds(self):
        # 20 available, 4+4+2 occupied. Backlog sees two free slots
        # from 1 to 2, one from 2 to 3 and one from 6 to 7.
        spans = [(1, 2, 6), (1, 3, 7), (4, 7, 9)]
        self.assertEqual(capacity(2, 0, 10, spans), (10, 4))
        with self.assertRaisesRegex(ValueError, "pair occupancy"):
            capacity(2, 0, 10, spans + [(4, 5, 6)])

    def test_mutations_fail_at_metric(self):
        for key in ("executed", "active", "repeat_work", "repeat_wall", "queue", "integration_wait",
                    "elapsed", "live", "idle_slot_seconds", "idle_with_backlog_slot_seconds"):
            tolerance = 0 if key == "executed" else .25
            compare(key, 5, 5+tolerance, tolerance)
            for mutation in (5-tolerance-.01, 5+tolerance+.01, None, 0, float("nan"), True):
                with self.subTest(key=key, mutation=mutation), self.assertRaisesRegex(ValueError, key):
                    compare(key, 5, mutation, tolerance)
            with self.assertRaisesRegex(ValueError, "measurement resolution"):
                compare(key, .01, .01, .01)

    def test_report_replay(self):
        checks = dict(executed=9, repeats=8, reused=0, failed=0, repeat_work=3, repeat_wall=2)
        activity = dict(active=6, elapsed=10, live=10, idle_slot_seconds=4,
                        idle_with_backlog_slot_seconds=1, queue_task_seconds=7,
                        integration_wait_task_seconds=5)
        report = dict(integrated=4, activity=activity, checks=checks)
        observations = dict(executed=(9,), repeat_work=(3, .25), repeat_wall=(2, .25),
                            active=(6, .25), elapsed=(10, .25), live=(10, .25),
                            idle_slot_seconds=(4, .25), idle_with_backlog_slot_seconds=(1, .25),
                            queue=(7, .25), integration_wait=(5, .25))
        retained = dict(graph=workload.SMALL, observations=observations, driver_estimates={},
                        attempt_bounds=dict(minimum=9.9, maximum=10.1))
        rows = controls(retained, report)
        self.assertEqual(rows.keys(), observations.keys())
        for name, row in rows.items():
            self.assertTrue(row["rejected"])
            self.assertGreater(row["corrupted"], 0)
            self.assertLess(row["corrupted"], row["observed"] - row["tolerance"])
            self.assertGreater(row["corrupted_high"], row["observed"] + row["tolerance"])
        for name, section in (("active", activity), ("repeat_work", checks)):
            for offset in (-.26, .26):
                with self.subTest(name=name, offset=offset), patch.dict(
                        section, {name: observations[name][0] + offset}):
                    with self.assertRaisesRegex(ValueError, "for " + name + "$"):
                        measure(retained, report)
        for name in ("elapsed", "live"):
            with patch.dict(activity, {name: 10.2}), self.assertRaisesRegex(ValueError, "driver " + name):
                measure(retained, report)

    def test_matched_workload_reports_different_counts(self):
        old = dict(workload="same", executions=10, reviews=7, coders=6)
        new = dict(workload="same", executions=12, reviews=6, coders=7)
        with patch.object(workload, "cycle", side_effect=[old, new]):
            result = workload.comparison()
        self.assertEqual(result["count_deltas"], dict(executions=2, reviews=-1, coders=1))

    def test_premature_join_and_false_receipt(self):
        graph = [dict(id=k, after=deps, started=t, finished=t+1, observed_integrated=t+2,
                      contents_ok=True, review_passed=True)
                 for (k, deps), t in zip(workload.SMALL.items(), (1, 1, 3, 5))]
        data = dict(graph=graph, pairs=2, audit_passed=True,
                    comparisons={k: dict(compare(k, 9, 9), corrupted=8, rejected=True)
                                 for k in ("active", "executed", "repeat_work")})
        validate(data, False)
        graph[-1]["started"] -= .1
        with self.assertRaisesRegex(ValueError, "premature release"):
            validate(data, False)
        graph[-1]["started"] += .1
        data["comparisons"]["active"]["rejected"] = False
        with self.assertRaisesRegex(ValueError, "corruption control"):
            validate(data, False)

    def test_incompatible_sibling_is_the_failure(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        (p.root / "check.py").write_text(
            workload.COMMON + f"home=Path.cwd().parent\ngraph={workload.SMALL!r}\nfaults=True\n"
            + workload.CHECK)
        (p.root / "test_b.py").write_text(workload.MODULE.format(
            key="b", deps=[], values=["ok", "incompatible"]))
        (p.root / "b").write_text("incompatible")
        for index, expected in enumerate((0, 1, 0)):
            if index == 1:
                (p.root / "a").write_text("ok")
            if index == 2:
                (p.root / "b").write_text("ok")
            p.git("add", ".")
            p.git("commit", "-qm", "b: deliver")
            result = subprocess.run([sys.executable, "-B", "check.py"], cwd=p.root,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, expected, result.stderr)
            self.assertIn(b"Ran 1 test", result.stderr)
            self.assertIn(b"OK", result.stderr)
        self.assertEqual([r[-1] for r in workload.samples(p, "check")], ["pass", "fail", "pass"])

    def test_report_canary(self):
        p = Mock()
        p.root = test_pilot.CLI
        state = dict(next_action="resume", token="private-token")
        report = dict(next_action="resume", outcome="paused", integrated=0, blocked=0,
                      reviewed=0, pending_integration=False, open_questions=0, activity={})
        for secret in (scenarios.ANSWER, state["token"], "coder exited 7"):
            p.cli.side_effect = [json.dumps(state), "paused\nNext: resume", json.dumps(dict(report, leak=secret))]
            with self.assertRaisesRegex(ValueError, "privacy"):
                scenarios.inspect(p, "paused")
