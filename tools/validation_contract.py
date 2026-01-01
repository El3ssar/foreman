"""Owner-side examples. Run from a fresh clone using the requested section."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Contract(unittest.TestCase):
    def test_activity(self):
        from kit.activity import summarize

        rows = []

        def at(t, event, task=None, **fields):
            row = dict(seq=len(rows)+1, tip="a"*40, attempt="one" if t < 20 else "two",
                       at=100+t, event=event, **fields)
            if task:
                row["task"] = task
            rows.append(row)

        at(0, "begin")
        at(0, "eligible", "a")
        at(0, "eligible", "b")
        at(1, "started", "a", base="a"*40)
        at(1, "operation_started", "a", operation="x", stage="coding")
        at(3, "started", "b", base="a"*40)
        at(3, "operation_started", "b", operation="y", stage="coding")
        at(6, "operation_ended", "a", operation="x", stage="coding", outcome="returned", seconds=5)
        at(7, "operation_ended", "b", operation="y", stage="coding", outcome="failed", seconds=4)
        at(8, "failure", "b", stage="coding", kind="infrastructure")
        at(9, "hold", "a", role="reviewer")
        at(10, "finish", phase="blocked")
        at(20, "recovery", previous="one", gap_seconds=10, interrupted=False)
        at(20, "answered", "a")
        at(20, "retry", "b", stage="coding")
        at(22, "finish", phase="paused")
        state = dict(options=dict(pairs=2), phase="paused", scheduler_events=rows)
        stats = summarize(state)
        for key, expected in dict(elapsed=22, live=12, active=6, queue_task_seconds=4,
                                  gap=10, retries=1, holds=1, answers=1).items():
            self.assertAlmostEqual(stats[key], expected, msg=key)
        rows.pop()
        at(21, "operation_started", "b", operation="z", stage="coding")
        state["phase"] = "running"
        self.assertTrue(summarize(state)["incomplete"])
        self.assertIsNone(summarize({})["active"])

    def test_checks(self):
        from kit.checks import summarize

        def record(head, outcome, seconds):
            return dict(name="suite", head=head*40, outcome=outcome, seconds=seconds,
                        stage="integration/x", reason="SECRET", log="SECRET")
        records = [record("a","passed",3), record("a","reused",.01),
                   record("a","failed",5), record("b","passed",7),
                   record("b","held",10), record("b","unstarted",9)]
        report = summarize(records)
        for key, expected in dict(executed=3, reused=1, repeat_work=12, same_head_work=5,
                                  changed_head_work=7).items():
            self.assertAlmostEqual(report[key], expected, msg=key)
        self.assertIsNone(report["repeat_wall"])
        self.assertNotIn("SECRET", json.dumps(report))
        for row, start in zip(records, (0, 0, 4, 7, 0, 0)):
            row.update(started_at=start, ended_at=start+row["seconds"])
        self.assertAlmostEqual(summarize(records)["repeat_wall"], 10)

    def test_report(self):
        from tests import test_pilot
        case = test_pilot.Pilot()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.prepare("retry")
        before = case.git("rev-parse", "HEAD")
        cmd = [test_pilot.CLI, "report"]
        def read(*args):
            return subprocess.check_output([*cmd, *args], cwd=case.root, text=True, timeout=30)
        self.assertIn("Next:", read())
        args = [*case.providers, "--pairs", "2"]
        token = json.loads(case.cli("preview", *args, "--json"))["token"]
        case.cli("run", *args, "--approve", token)
        original = case.status()
        text = read()
        data = json.loads(read("--json"))
        self.assertEqual(data["next_action"], original["next_action"])
        self.assertEqual(data["checks"]["executed"], original["verification"]["executed"])
        self.assertGreater(data["checks"]["repeat_work"], 0)
        self.assertGreater(data["activity"]["active"], 0)
        self.assertIn("Next:", text)
        self.assertLessEqual(len(text.splitlines()), 12)
        for secret in (token, str(case.root.parent), "Use the corrected value"):
            self.assertNotIn(secret, text + json.dumps(data))
        self.assertEqual(case.status(), original)
        self.assertEqual(case.git("rev-parse", "HEAD"), before)
        self.assertLessEqual(sum(len(p.read_text().split()) for p in ROOT.glob("skills/*/SKILL.md")), 377)


if __name__ == "__main__":
    unittest.main()
