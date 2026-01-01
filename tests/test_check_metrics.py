import json
import os
from pathlib import Path
import tempfile
import unittest

from kit.checks import collect, summarize


def row(**fields):
    return dict(dict(name="suite", head="a"*40, outcome="passed", seconds=3,
                     stage="integration/PRIVATE", reason="PRIVATE", log="../../PRIVATE",
                     task="PRIVATE", attempt="first"), **fields)


class Metrics(unittest.TestCase):
    def test_completion_order_and_categories(self):
        rows = [row(outcome="held"), row(outcome="unstarted"), row(outcome="interrupted"),
                row(outcome="reused", reason="matching inputs and passed log"),
                row(started_at=1, ended_at=4),
                row(outcome="failed", head="b"*40, seconds=4, started_at=2, ended_at=6),
                row(stage="audit-PRIVATE", seconds=6, started_at=1, ended_at=7),
                row(head=None, seconds=2, started_at=5, ended_at=7)]
        result = summarize(rows)
        self.assertEqual(result["executed"], 4)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["interruptions"], 3)
        self.assertEqual(result["reused"], 1)
        self.assertEqual(result["by_reason"]["matching inputs and passed log"]["reuse_work"], 3)
        self.assertEqual(result["by_stage"]["final"]["same_head_work"], 6)
        self.assertEqual(result["top_repeated"][0]["repeats"], 3)
        self.assertEqual(result["changed_head_work"], 4)
        self.assertEqual(result["unknown_head_work"], 2)
        self.assertEqual(result["repeat_work"], 12)
        self.assertEqual(result["repeat_wall"], 6)
        self.assertEqual(result["exclusive_repeat_wall"], 3)
        self.assertIsNone(result["avoidable_seconds"])
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_case_evidence_is_nonadditive(self):
        targeted = row(name="small", scope="targeted", case_ids=["PRIVATE", "y"])
        full = row(scope="full", case_ids=["PRIVATE", "z", "PRIVATE"])
        result = summarize([targeted, full])
        self.assertEqual(result["case_overlap"], 1)
        self.assertEqual(result["work"], 6)
        self.assertEqual(result["repeat_work"], 0)
        self.assertIsNone(result["case_overlap_seconds"])
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertIsNone(summarize([targeted, row(case_ids=["y"])])["case_overlap"])

    def test_no_repetition(self):
        result = summarize([row()])
        self.assertEqual(result["repeat_wall"], 0)
        self.assertTrue(result["partial"])
        result = summarize([row(outcome="reused")])
        self.assertEqual(result["executed"], 0)
        self.assertEqual(result["repeat_wall"], 0)
        self.assertFalse(result["partial"])

    def test_bad_rows_do_not_supply_identity_or_time(self):
        bad = [row(seconds=s) for s in (-1, True, float("inf"), float("nan"), {}, 10**400)]
        bad.extend([None, {}, row(name="../PRIVATE"), row(outcome=[]), row(name={})])
        result = summarize(bad + [row(head=[]), row(reason={}, stage=[], started_at=9, ended_at=2)])
        self.assertEqual(result["invalid_records"], len(bad))
        self.assertEqual(result["unknown_head_work"], 3)
        self.assertIsNone(result["repeat_wall"])
        self.assertTrue(result["partial"])
        self.assertNotIn("PRIVATE", json.dumps(result, allow_nan=False))
        self.assertIsNone(summarize([])["repeat_wall"])


class Receipts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "run"
        self.root.mkdir()
        self.path = self.root / "state.json"
        self.path.write_text("{}")
        self.directory = self.root / "verification"
        self.directory.mkdir()
        self.state = dict(options=dict(coder="codex", reviewer="claude"), scheduler_events=[])

    def report(self):
        result = collect(self.path, self.state)
        self.assertNotIn("PRIVATE", json.dumps(result, allow_nan=False))
        return result

    def write(self, receipt_id, **fields):
        (self.directory / (receipt_id + ".json")).write_text(json.dumps(row(**fields)))

    def operation(self, key, stage, left, right, task="PRIVATE", outcome="returned"):
        fields = dict(operation=key, stage=stage, attempt="first", task=task)
        self.state["scheduler_events"].extend([
            dict(fields, event="operation_started", at=left),
            dict(fields, event="operation_ended", at=right, seconds=right-left, outcome=outcome)])

    def test_enrichment_and_independent_overlap(self):
        self.write("1", operation="one")
        self.write("2", operation="two", seconds=7)
        self.operation("one", "check suite", 1, 4)
        self.operation("outer", "integration", 5, 14)
        self.operation("two", "check suite", 6, 12)
        self.operation("sibling", "coding", 8, 10, task="b")
        self.operation("setup", "readiness setup", 9, 11, task="c")
        self.state["scheduler_events"].sort(key=lambda e: e["at"])
        result = self.report()
        self.assertEqual(result["repeat_work"], 7)
        self.assertEqual(result["repeat_wall"], 6)
        self.assertEqual(result["exclusive_repeat_wall"], 3)
        self.assertEqual(result["readiness_wall"], 2)
        self.assertEqual(result["verification_overhead_work"], 1)

    def test_symlinked_ancestor_and_unavailable_run(self):
        self.write("1")
        alias = self.root.parent / "PRIVATE"
        alias.symlink_to(self.root.parent, target_is_directory=True)
        self.path = alias / "run" / "state.json"
        self.assertEqual(self.report()["executed"], 1)
        self.path = alias / "missing" / "state.json"
        result = self.report()
        self.assertTrue(result["partial"])
        self.assertEqual(result["unavailable_reason"], "run directory unavailable")
        for field in ("executed", "work", "repeats", "repeat_wall", "repeat_work"):
            self.assertIsNone(result[field])
        self.path = self.root.parent / "linked" / "state.json"
        self.path.parent.symlink_to(self.root, target_is_directory=True)
        self.assertIsNone(self.report()["executed"])

    def test_deferred_check_masks_only_its_observed_time(self):
        self.write("1", operation="one")
        self.write("2", operation="held", outcome="held", name="small", task="b")
        self.write("3", operation="two", seconds=5)
        self.operation("one", "check suite", 1, 4)
        self.operation("two", "check suite", 5, 10)
        self.operation("held", "check small", 6, 8, task="b", outcome="deferred")
        self.state["scheduler_events"].sort(key=lambda event: event["at"])
        result = self.report()
        self.assertEqual(result["outcomes"], {"passed": 2, "held": 1})
        self.assertEqual(result["repeat_wall"], 5)
        self.assertEqual(result["exclusive_repeat_wall"], 3)
        self.assertEqual(result["overhead_samples"], 2)
        self.assertFalse(result["partial"])

    def test_interrupted_attempt_has_no_invented_end(self):
        self.write("1", operation="one")
        self.write("2", operation="two")
        self.operation("one", "check suite", 1, 4)
        self.operation("two", "check suite", 5, 8)
        events = self.state["scheduler_events"]
        events.pop()
        events.append(dict(event="recovery", attempt="next", at=20, interrupted=True))
        result = self.report()
        self.assertTrue(result["partial"])
        self.assertEqual(result["repeat_work"], 3)
        self.assertIsNone(result["repeat_wall"])
        self.assertIsNone(result["exclusive_repeat_wall"])

    def test_pre_scheduler_durations(self):
        del self.state["scheduler_events"]
        self.write("1", seconds=2)
        self.write("2", seconds=5, outcome="failed")
        result = self.report()
        self.assertEqual(result["executed"], 2)
        self.assertEqual(result["work"], 7)
        self.assertEqual(result["repeat_work"], 5)
        self.assertIsNone(result["repeat_wall"])
        self.assertTrue(result["partial"])

    def test_unmatched_operations(self):
        self.write("1")
        self.write("2", operation="op", started_at=0, ended_at=3)
        self.assertEqual(self.report()["repeat_work"], 3)
        self.assertIsNone(self.report()["repeat_wall"])
        self.operation("op", "check suite", 0, 3)
        events = self.state["scheduler_events"]
        for change in (dict(attempt="next"), dict(task="other"), dict(stage="check other"),
                       dict(at=4), dict(operation="different"), dict(task=[])):
            self.state["scheduler_events"] = [dict(events[0], **change), events[1]]
            self.assertIsNone(self.report()["repeat_wall"])
        self.state["scheduler_events"] = events * 2
        self.assertIsNone(self.report()["repeat_wall"])
        self.state["scheduler_events"] = events
        self.write("3", operation="op")
        self.assertIsNone(self.report()["repeat_wall"])

    def test_unsafe_inputs(self):
        outside = self.root / "PRIVATE"
        outside.write_text(json.dumps(row()))
        (self.directory / "link.json").symlink_to(outside)
        os.link(outside, self.directory / "hard.json")
        os.mkfifo(self.directory / "pipe.json")
        (self.directory / "large.json").write_text(json.dumps(row(extra=" " * 300000)))
        (self.directory / "broken.json").write_bytes(b"\xff")
        (self.directory / "duplicate.json").write_text('{"seconds":1,' + json.dumps(row())[1:])
        self.assertIsNone(self.report()["executed"])
        self.write("valid")
        self.assertEqual(self.report()["executed"], 1)
        moved = self.directory.rename(self.root / "moved")
        self.directory.symlink_to(moved, target_is_directory=True)
        self.assertIsNone(self.report()["executed"])

    def test_provider_boundaries(self):
        turn = self.root / ("task-" + "a"*12) / "1"
        turn.mkdir(parents=True)
        envelope = dict(type="result", subtype="success", is_error=False, result="PRIVATE",
                        usage=dict(input_tokens=7, output_tokens=4, PRIVATE=123),
                        total_cost_usd=.125)
        prefix = "PRIVATE\n--- stdout ---\n"
        valid = prefix + json.dumps(envelope)
        (turn / "reviewer.log").write_text(valid)
        (turn / "reviewer-retry.log").write_text(prefix + json.dumps(dict(envelope, total_cost_usd=True)))
        (turn / "coder.log").write_text(prefix + "PRIVATE\n--- answer ---\n" + json.dumps(envelope))
        (turn / "other.log").write_text(valid)
        (turn / ("reviewer-" + "a"*32 + ".log")).symlink_to(turn / "reviewer.log")
        (self.root / ("audit-" + "a"*32)).symlink_to(turn, target_is_directory=True)
        result = self.report()
        self.assertEqual(result["cost_usd"], .125)
        self.assertEqual(result["providers"]["claude"]["input_tokens"], 7)
        self.assertEqual(result["cost_coverage"], "partial")
        self.assertEqual(result["missing_providers"], ["codex"])
        (turn / "coder.log").write_text(prefix + json.dumps(dict(
            type="turn.completed", usage=dict(output_tokens=9), total_cost_usd=88)))
        (turn / "reviewer.log").write_text(valid + prefix + json.dumps(envelope))
        result = self.report()
        self.assertNotIn("output_tokens", result["providers"]["codex"])
        self.assertIn("codex", result["missing_usage"])
        self.assertIsNone(result["cost_usd"])
        self.state["options"]["coder"] = "/PRIVATE"
        self.assertEqual(self.report()["usage_coverage"], "unknown")
