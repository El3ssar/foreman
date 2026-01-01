"""Synthetic coordinator observations only."""
from copy import deepcopy
import json
import unittest

from kit.activity import summarize


class Activity(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.state = dict(options=dict(pairs=2), scheduler_events=self.rows)
        self.at(0, "begin")

    def at(self, t, event, task=None, attempt="one", **fields):
        row = dict(seq=len(self.rows) + 1, at=t, event=event, attempt=attempt, **fields)
        if task is not None:
            row["task"] = task
        self.rows.append(row)
        return row

    def metrics(self, **expected):
        before = deepcopy(self.state)
        data = summarize(self.state)
        self.assertEqual(self.state, before)
        self.assertNotIn("SECRET", json.dumps(data, allow_nan=False))
        for key, value in expected.items():
            self.assertEqual(data[key], value, key)
        return data

    def test_nested_and_concurrent_operations(self):
        a = dict(operation="x", stage="integration")
        b = dict(operation="y", stage="check SECRET")
        c = dict(operation="z", stage="check other")
        self.at(1, "operation_started", "a", **a)
        self.at(2, "operation_started", "a", **b)
        self.at(3, "operation_started", "b", **c)
        self.at(4, "operation_ended", "a", **b)
        self.at(5, "operation_ended", "a", **a)
        self.at(6, "operation_ended", "b", **c)
        self.at(8, "finish", phase="ready")
        self.metrics(active=5, elapsed=8, live=8, gap=0, incomplete=False,
                     stage_seconds_non_additive={"integration": 4, "checks": 4})

    def test_admission_release_and_integration(self):
        for task in "abc":
            self.at(0, "eligible", task)
        self.at(1, "started", "a")
        self.at(2, "started", "b")
        self.at(3, "failure", "a", kind="defect", round=1)
        self.at(4, "retry", "a", stage="coding", round=2)
        self.at(5, "integration_wait", "b")
        self.at(6, "started", "c")
        self.at(7, "integration_wait", "a")
        self.at(7, "integrating", "b")
        self.at(8, "failure", "c", kind="infrastructure")
        self.at(9, "integrated", "b")
        self.at(10, "integrating", "a")
        self.at(11, "integrated", "a")
        self.at(12, "finish", phase="blocked")
        # 24 available slot seconds less a=6, b=3, c=2. During [2,5]
        # a runnable task waits, but both slots are occupied.
        self.metrics(queue_task_seconds=9, integration_wait_task_seconds=5,
                     idle_slot_seconds=13, idle_with_backlog_slot_seconds=4,
                     runnable_backlog_seconds=6, retries=1, corrections=1,
                     integrated=2, failures=2, infrastructure_retries=0, incomplete=False)

    def test_hold_stops_runnable_backlog(self):
        self.at(1, "eligible", "a")
        self.at(2, "hold", "b", message="SECRET")
        self.at(4, "finish", phase="blocked")
        self.at(14, "recovery", attempt="two", previous="one", interrupted=False)
        self.at(14, "answered", "b", attempt="two")
        self.at(15, "started", "a", attempt="two")
        self.at(17, "failure", "a", attempt="two", kind="infrastructure")
        self.at(18, "pause", attempt="two")
        self.at(18, "finish", attempt="two", phase="paused")
        self.at(24, "recovery", attempt="three", previous="two", interrupted=False)
        self.at(24, "retry", "a", attempt="three", stage="coding")
        self.at(25, "started", "a", attempt="three")
        self.at(26, "failure", "a", attempt="three", kind="held")
        self.at(27, "finish", attempt="three", phase="blocked")
        self.metrics(elapsed=27, live=11, gap=16, blocked_gap=10, paused_gap=6,
                     queue_task_seconds=None, holds=1, answers=1, recoveries=2,
                     infrastructure_retries=1, retries=1, interruptions=0, pauses=1,
                     idle_with_backlog_slot_seconds=6, runnable_backlog_seconds=3,
                     idle_slot_seconds=19, incomplete=True)

    def test_pause_preserves_queued_task_without_counting_gap(self):
        self.at(1, "eligible", "a")
        self.at(3, "pause")
        self.at(4, "finish", phase="paused")
        self.at(14, "recovery", attempt="two", previous="one", interrupted=False)
        self.at(17, "started", "a", attempt="two")
        self.at(18, "failure", "a", attempt="two", kind="infrastructure")
        self.at(19, "finish", attempt="two", phase="blocked")
        self.metrics(paused_gap=10, queue_task_seconds=None, partial=["queue"],
                     idle_slot_seconds=17, idle_with_backlog_slot_seconds=10,
                     runnable_backlog_seconds=5)

    def test_only_readmitted_blocked_tasks_resume_backlog(self):
        for task in "ab":
            self.at(0, "eligible", task)
            self.at(0, "started", task)
        for task in "ab":
            self.at(1, "failure", task, kind="held")
        self.at(2, "finish", phase="blocked")
        self.at(12, "recovery", attempt="two", previous="one", interrupted=False)
        self.at(14, "started", "a", attempt="two")
        self.at(15, "failure", "a", attempt="two", kind="infrastructure")
        self.at(16, "finish", attempt="two", phase="blocked")
        self.metrics(idle_slot_seconds=9, idle_with_backlog_slot_seconds=4,
                     runnable_backlog_seconds=2, queue_task_seconds=0)

    def test_crash_and_open_work_never_match_across_attempts(self):
        self.at(1, "eligible", "a")
        self.at(2, "started", "a")
        self.at(3, "operation_started", "a", operation="x", stage="coding")
        self.at(13, "recovery", attempt="two", previous="one", interrupted=True)
        self.at(14, "operation_ended", "a", attempt="two", operation="x", stage="coding")
        self.at(15, "operation_started", "a", attempt="two", operation="y", stage="review")
        self.metrics(active=None, elapsed=15, live=5, gap=10, interruptions=1,
                     idle_slot_seconds=None, incomplete=True)
        self.at(18, "operation_ended", "a", attempt="two", operation="y", stage="review")
        self.at(19, "operation_started", "a", attempt="two", operation="z", stage="coding")
        self.metrics(active=3, live=9, incomplete=True)

    def test_missing_release_does_not_inflate_idle(self):
        self.at(1, "eligible", "a")
        self.at(2, "started", "a")
        self.at(4, "integrating", "a")
        self.at(10, "finish", phase="ready")
        self.metrics(idle_slot_seconds=None, integration_wait_task_seconds=None, incomplete=True)

    def test_inline_review_retry_keeps_slot_and_first_queue_time(self):
        self.at(0, "eligible", "a")
        self.at(1, "started", "a")
        self.at(2, "retry", "a", stage="review")
        self.at(4, "failure", "a", stage="review", kind="question")
        self.at(5, "finish", phase="blocked")
        self.at(9, "recovery", attempt="two", previous="one", interrupted=False)
        self.at(9, "retry", "a", attempt="two", stage="review")
        self.at(10, "started", "a", attempt="two")
        self.at(12, "integration_wait", "a", attempt="two")
        self.at(13, "finish", attempt="two", phase="paused")
        self.at(30, "recovery", attempt="three", previous="two", interrupted=False)
        self.at(32, "integrating", "a", attempt="three", stage="reviewed")
        self.at(33, "finish", attempt="three", phase="ready")
        self.metrics(retries=2, infrastructure_retries=1, corrections=0, other_retries=1,
                     queue_task_seconds=1, integration_wait_task_seconds=None,
                     idle_slot_seconds=19, incomplete=True)

    def test_invalid_capacity_and_overbooking(self):
        for task in "ab":
            self.at(0, "eligible", task)
            self.at(1 if task == "b" else 0, "started", task)
        for task in "ab":
            self.at(3, "failure", task)
        self.at(4, "finish", phase="blocked")
        for pairs in (1, 0, -1, True, 2.5, [], None):
            self.state["options"]["pairs"] = pairs
            self.metrics(idle_slot_seconds=None, queue_task_seconds=1, incomplete=True)

    def test_bad_operation_identities(self):
        self.at(1, "operation_started", "a", operation="op", stage="coding")
        end = self.at(2, "operation_ended", "a", operation="op", stage="coding")
        for fields in (dict(stage="review"), dict(operation=[]), dict(task="b"),
                       dict(seconds=-1), dict(event="operation_started")):
            self.rows[-1] = dict(end, **fields)
            self.metrics(active=None, incomplete=True)
        self.rows[-1] = end
        self.at(3, "operation_ended", "a", operation="op", stage="coding")
        self.metrics(active=None, incomplete=True)

    def test_invalid_order_and_recovery(self):
        self.at(3, "finish", phase="blocked")
        recovery = self.at(6, "recovery", attempt="two", previous="one", interrupted=False)
        for fields in (dict(at=2), dict(at=True), dict(at=float("nan")), dict(at=float("inf")),
                       dict(at=10**400), dict(seq=1), dict(attempt=[]), dict(previous="wrong"),
                       dict(interrupted=True), dict(gap_seconds=20)):
            self.rows[-1] = dict(recovery, **fields)
            self.metrics(elapsed=None, live=None, gap=None, incomplete=True)

    def test_revision_and_repairs(self):
        self.state.update(revision=dict(impact={"a": "recheck"}, old=dict(token="SECRET")),
                          answers=[["a", "SECRET"]], repair=dict(id="new"),
                          prior_repairs=[dict(id="old")])
        self.at(1, "eligible", "a")
        self.at(3, "integrating", "a", stage="recheck")
        self.at(4, "integrated", "a")
        self.at(5, "finish", phase="ready")
        self.metrics(revision=True, repairs=2, queue_task_seconds=0, idle_slot_seconds=10,
                     idle_with_backlog_slot_seconds=0, answers=0, incomplete=False)

    def test_history_is_separate_and_private(self):
        self.state = dict(events=[[5, "SECRET"], [20, "SECRET"]], answers=[["a", "SECRET"]],
                          verification=dict(live_seconds=10, recovery_gap_seconds=3))
        self.metrics(elapsed=None, active=None, answers=1, incomplete=True,
                     estimates=dict(elapsed=15, live_seconds=10, recovery_gap_seconds=3))
        for rows in (None, {}, [None], ["SECRET"], [[]], []):
            self.state = dict(scheduler_events=rows)
            self.metrics(active=None, live=None, queue_task_seconds=None, incomplete=True)
