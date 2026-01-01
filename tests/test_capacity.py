"""Event-driven contention tests and public throughput evidence."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from kit import capacity, engine, report, runner, workers


class Admission(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        policy = dict(parallel=3, independent=["heavy", "light"], weights={"heavy": 3},
                      reusable=[])
        self.shared = runner.Runner(self.root, dict(execution=policy))

    def check(self, key, names, batch):
        with batch.task(key):
            self.shared.check(self.root, "head", names, self.root / key, 10)

    def test_preparation_and_two_pairs_share_fifo(self):
        heavy, light = threading.Event(), threading.Event()
        order, traces = [], []
        batch = workers.Batch()
        batch.trace = lambda event, key, **data: traces.append((event, key, data))

        def waiting(name, weight):
            self.assertEqual(weight, 3 if name == "heavy" else 1)
            {"heavy": heavy, "light": light}[name].set()

        def run(cwd, sha, name, *args):
            order.append(name)

        with patch.object(engine, "clone") as clone, patch.object(self.shared, "one", run), \
                patch.object(capacity, "queued", waiting), ThreadPoolExecutor(2) as pool:
            with self.shared.slots:
                first = pool.submit(self.check, "one", ["heavy"], batch)
                self.assertTrue(heavy.wait(5))
                second = pool.submit(self.check, "two", ["light"], batch)
                self.assertTrue(light.wait(5))
                clone.assert_not_called()
            first.result(timeout=5)
            second.result(timeout=5)
        self.assertEqual(order, ["heavy", "light"])
        waits = [(key, data["seconds"]) for event, key, data in traces if event == "capacity_wait"]
        self.assertEqual([key for key, _ in waits], ["one", "two"])
        self.assertTrue(all(seconds > 0 for _, seconds in waits))

    def test_hold_before_checkout_and_release_after_exception(self):
        batch = workers.Batch()
        waiting = threading.Event()
        with patch.object(engine, "clone") as clone, ThreadPoolExecutor(1) as pool, \
                patch.object(capacity, "queued", lambda *args: waiting.set()):
            with self.shared.slots:
                job = pool.submit(self.check, "pair", ["heavy"], batch)
                self.assertTrue(waiting.wait(5))
                with batch.lock:
                    batch.held = True
            with self.assertRaises(workers.Held):
                job.result(timeout=5)
            clone.assert_not_called()
            with batch.task("coder"), self.assertRaises(workers.Held), self.shared.slots:
                self.fail("coding preparation escaped the hold")
            self.assertEqual(self.shared.budget.available, 3)
            clone.side_effect = OSError("clone")
            with self.assertRaises(OSError):
                self.check("other", ["heavy"], workers.Batch())
            self.assertEqual(self.shared.budget.available, 3)

    def test_overlap_serial_order_and_error_priority(self):
        together = threading.Barrier(2, timeout=5)
        serial = []

        def run(cwd, sha, name, folder, timeout, independent):
            if independent:
                together.wait()
                raise engine.CheckTimeout("timeout")
            self.assertTrue(self.shared.serial.locked())
            serial.append((name, cwd))
            if name == "start":
                together.wait()
            else:
                raise engine.CheckFailure("defect")

        with patch.object(engine, "clone"), patch.object(self.shared, "one", run), \
                self.assertRaises(engine.CheckFailure):
            self.check("pair", ["start", "light", "end"], workers.Batch())
        self.assertEqual([name for name, _ in serial], ["start", "end"])
        self.assertEqual(serial[0][1], serial[1][1])
        self.assertEqual(self.shared.budget.available, 3)


class Evidence(unittest.TestCase):
    def build(self, *rows):
        events = [dict(event="begin"), *rows, dict(event="finish", phase="blocked")]
        state = dict(phase="blocked", options=dict(pairs=2), scheduler_events=[
            dict(row, seq=i, at=i, attempt="run") for i, row in enumerate(events, 1)])
        return report.build(None, state, "Inspect milestone status.")

    def test_wait_and_automatic_outcomes_only(self):
        setup = dict(event="infra_retry", step="setup", cause="exit_75", remedy="probe_then_setup")
        fetch = dict(event="infra_retry", step="fetch", cause="eagain", remedy="verify_then_fetch")
        data = self.build(dict(event="capacity_wait", seconds=1.5),
                          dict(event="capacity_wait", seconds=2),
                          dict(setup, outcome="recovered"), dict(fetch, outcome="exhausted"),
                          dict(event="retry", task="one", round=2))
        t = data["throughput"]
        self.assertEqual((t["resource_wait_seconds"], t["recoveries"], t["exhausted"]), (3.5, 1, 1))
        text = "\n".join(report.lines(data))
        self.assertIn("temporary fetch failure (EAGAIN)", text)
        self.assertLessEqual(len(text.splitlines()), 12)
        self.assertEqual(text.count("Next:"), 1)
        self.assertNotIn("verify_then_fetch", text + json.dumps(data))

    def test_unknown_history_and_partial_private_evidence(self):
        historical = self.build()["throughput"]
        for field in ("resource_wait_seconds", "recoveries", "exhausted"):
            self.assertIsNone(historical[field])
        rows = [dict(event="capacity_wait", seconds=v)
                for v in (True, -1, 2**64, float("inf"), "/PRIVATE", 0.25)]
        data = self.build(*rows, dict(event="infra_retry", step="setup", cause="exit_75",
                                      remedy="/PRIVATE", outcome="exhausted"))
        self.assertTrue(data["throughput"]["partial"])
        self.assertEqual(data["throughput"]["resource_wait_seconds"], 0.25)
        self.assertFalse(data["throughput"]["exhausted"])
        self.assertNotIn("PRIVATE", json.dumps(data, allow_nan=False) + "\n".join(report.lines(data)))

    def test_restart_is_separate_and_invalid_timeline_is_unknown(self):
        events = [
            dict(seq=1, at=1, attempt="first", event="begin"),
            dict(seq=2, at=2, attempt="first", event="checks_queued"),
            dict(seq=3, at=3, attempt="second", event="recovery", previous="first",
                 interrupted=True, gap_seconds=1),
            dict(seq=4, at=4, attempt="second", event="capacity_wait", seconds=0),
            dict(seq=5, at=5, attempt="second", event="finish", phase="blocked"),
        ]
        state = dict(phase="blocked", scheduler_events=events, options=dict(pairs=1))
        data = report.build(None, state, "Inspect milestone status.")
        self.assertEqual(data["activity"]["recoveries"], 1)
        self.assertEqual(data["throughput"]["recoveries"], 0)
        self.assertTrue(data["throughput"]["partial"])
        events[3]["seq"] = 3
        data = report.build(None, state, "Inspect milestone status.")
        self.assertIsNone(data["throughput"]["resource_wait_seconds"])
