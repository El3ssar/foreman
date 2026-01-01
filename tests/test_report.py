"""Public CLI and private coordinator views in disposable local projects."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from kit import cli, engine, report
from tests import test_pilot


class Report(unittest.TestCase):
    def setUp(self):
        self.p = p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.directory = engine.common(p.root)

    def invoke(self, expected, *args, stderr=None):
        output, errors = io.StringIO(), io.StringIO()
        with (contextlib.chdir(self.p.root), patch.dict(os.environ),
              patch.object(sys, "argv", ["milestone", *args]),
              contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors)):
            result = cli.main()
        self.assertEqual(result, expected, errors.getvalue())
        if stderr is not None:
            self.assertEqual(errors.getvalue(), stderr)
        self.assertNotIn("PRIVATE", output.getvalue() + errors.getvalue())
        return output.getvalue()

    def test_dominant_delay(self):
        data = report.build(None, {"phase": "blocked"}, "Inspect status.")
        data["activity"].update(stage_seconds_non_additive={"review": 8, "coding": 2},
                                blocked_gap=4, idle_slot_seconds=100, queue_task_seconds=60)
        data["checks"].update(top_repeated=[dict(name="slow", repeats=1), dict(name="suite", repeats=3)],
                              exclusive_repeat_wall=1, usage_coverage="partial")
        data["setup"] = ["Waiting for setup."]
        lines = list(report.lines(data))
        self.assertLessEqual(len(lines), 12)
        text = "\n".join(lines)
        self.assertRegex(text, r"Largest observed .*non-additive.*review 8s")
        self.assertIn("suite (3 repeats)", text)
        self.assertIn("exclusive 1s", text)
        self.assertIn("usage coverage partial", text)
        data["activity"]["blocked_gap"] = 20
        self.assertRegex("\n".join(report.lines(data)), r"Largest observed .*blocked gaps 20s")

    def test_empty_with_suffixes(self):
        data = report.build(None, {"phase": "empty", "pending": {"tip": "PRIVATE"},
                                   "retained_runs": [{"disposition": "abandoned"}]}, "Inspect status.")
        self.assertEqual(data["outcome"], "empty")
        self.assertFalse(data["pending_integration"])
        lines = list(report.lines(data))
        self.assertIn("1 abandoned", lines[0])
        self.assertNotIn("integration pending", lines[0])
        self.assertEqual(lines[1:], ["No active run to measure.", "Next: Inspect status."])

    def read(self, expected, *args):
        p = self.p
        before = json.loads(p.cli("status", *args, "--json"))
        text = p.cli("report", *args)
        raw = p.cli("report", *args, "--json")
        data = json.loads(raw)
        self.assertEqual(data["outcome"], expected)
        if "verification" in before:
            verification = before["verification"]
            stats = data["activity"]
            self.assertEqual(verification["live_seconds"], stats["live"])
            self.assertEqual(verification["recovery_gap_seconds"], stats["gap"])
            for key in ("interruptions", "possible_interruption", "confirmed_interruptions", "incomplete"):
                self.assertEqual(verification[key], stats[key])
            self.assertEqual(verification.get("estimates"), stats.get("estimates"))
        self.assertLessEqual(len(text.splitlines()), 12)
        self.assertEqual(text.count("Next:"), 1)
        self.assertEqual(data["next_action"], before["next_action"])
        self.assertTrue(text.endswith("Next: " + data["next_action"] + "\n"))
        for value in (str(p.root.parent), "PRIVATE", "Use the corrected value",
                      before.get("token", "NO_TOKEN")):
            self.assertNotIn(value, text + raw)
        self.assertIn("milestone report", p.cli("status", *args))
        return data

    def test_delivery_and_drift(self):
        p = self.p
        self.read("empty")
        self.assertFalse(self.directory.exists())
        self.assertIn("milestone report", p.cli(*p.prepare("retry")))
        state = p.status()
        path = engine.load_state(self.directory)
        before = path.read_bytes(), p.log.read_bytes(), p.git("show-ref")
        data = self.read("pending owner review")
        self.assertGreater(data["activity"]["active"], 0)
        self.assertEqual(data["checks"]["executed"], state["verification"]["executed"])
        self.assertGreater(data["checks"]["repeat_work"], 0)
        self.assertEqual(before, (path.read_bytes(), p.log.read_bytes(), p.git("show-ref")))
        self.assertEqual(state, p.status())
        p.git("merge", "--ff-only", state["tip"])
        self.read("landed")
        p.git("update-ref", state["ref"], state["base"])
        self.read("stale")

    def test_hold_and_reply(self):
        p = self.p
        restore = p.script_reviewer("verdict = 'blocked'\nmessage = 'PRIVATE question'")
        self.assertIn("milestone report", p.cli(*p.prepare("one"), ok=False))
        held = self.read("held")
        self.assertEqual(held["open_questions"], 1)
        self.assertFalse(held["activity"]["possible_interruption"])
        self.assertEqual(held["activity"]["interruptions"], 0)
        self.assertIn("resume --answer one", held["next_action"])
        restore()
        p.cli("resume", "--answer", "one", "PRIVATE reply")
        self.assertEqual(self.read("pending owner review")["activity"]["answers"], 1)

    def test_hold_with_pending_integration(self):
        p = self.p
        p.cli(*p.prepare("one", "two"))
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        # Project a held sibling alongside an interrupted publication.
        state.pop("audit")
        sibling = state["tasks"]["one"]
        sibling["status"] = "reviewed"
        state["tasks"]["two"]["status"] = "blocked"
        state.update(phase="blocked", pending={"tip": state["tip"], "task": "one"},
                     tip=state["base"], questions={"two": dict(role="reviewer", message="PRIVATE")})
        engine.save(path, state)
        expected = 'resume --answer two "TEXT"'
        self.assertIn(expected, p.status()["next_action"])
        self.assertIn(expected, p.cli("status"))
        held = self.read("held")
        self.assertTrue(held["pending_integration"])
        self.assertIn(expected, held["next_action"])
        state["questions"]["PRIVATE\nNext: injected"] = state["questions"].pop("two")
        engine.save(path, state)
        for args in ([], ["--json"]):
            self.assertNotIn("PRIVATE", p.cli("report", *args))

    def test_retained_and_stale_guidance(self):
        p = self.p
        p.cli(*p.prepare("one"))
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        state.pop("design_context")
        engine.save(path, state)
        p.git("commit", "--allow-empty", "-qm", "Diverge")
        token = "0" * 16
        prior = engine.load_state(self.directory, token)
        prior.parent.mkdir()
        old = dict(state, token=token, phase="running")
        old.pop("audit")
        engine.save(prior, old)
        stale = self.read("stale")
        self.assertIn("request owner review", stale["next_action"])
        self.assertEqual(stale["retained"], {"interrupted": 1})
        self.assertEqual(json.loads(p.cli("status", "--json"))["retained_runs"][0]["disposition"],
                         "interrupted")
        old["phase"] = "abandoned"
        engine.save(prior, old)
        abandoned = self.read("abandoned", "--token", token)
        self.assertIn("fresh design and owner approval", abandoned["next_action"])

    def test_live_and_interrupted(self):
        p = self.p
        p.cli(*p.prepare("one"))
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        folder = Path(state["tasks"]["one"]["folder"]) / "1"
        state.pop("audit")
        state.update(phase="running", next_action="PRIVATE", active=[{"step": "PRIVATE"}],
                     disposition="abandoned", retained_runs=[{"id": "PRIVATE"}],
                     pending={"tip": state["tip"]})
        state["scheduler_events"].pop()
        engine.save(path, state)
        with engine.active(folder, "PRIVATE"):
            marker, = p.status()["active"]
            self.assertEqual(marker["step"], "PRIVATE")
            self.assertGreaterEqual(marker["elapsed"], 0)
            active = self.read("active")
            self.assertIn("Wait", active["next_action"])
            self.assertTrue(active["activity"]["incomplete"])
            self.assertFalse(active["activity"]["possible_interruption"])
            self.assertEqual(active["activity"]["interruptions"], 0)
        interrupted = self.read("interrupted")
        self.assertTrue(interrupted["activity"]["possible_interruption"])
        self.assertIsNone(interrupted["activity"]["interruptions"])
        self.assertEqual(interrupted["activity"]["confirmed_interruptions"], 0)
        for command in ("status", "report"):
            self.assertIn("driver may be between operations", p.cli(command))
        self.assertTrue(interrupted["pending_integration"])
        self.assertIn("resume", interrupted["next_action"])
        self.assertEqual(interrupted["integrated"], 1)

    def test_repeated_recovery_and_pause(self):
        p = self.p
        p.cli(*p.prepare("one"))
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        state.pop("audit")
        rows = [
            dict(seq=1, at=10, attempt="a", event="begin"),
            dict(seq=2, at=12, attempt="a", event="pause"),
            dict(seq=3, at=18, attempt="b", event="recovery", previous="a", interrupted=True),
        ]
        state.update(phase="running", scheduler_events=rows)
        engine.save(path, state)
        possible = self.read("interrupted")["activity"]
        self.assertIsNone(possible["interruptions"])
        self.assertEqual(possible["confirmed_interruptions"], 1)
        self.assertIn("interruptions unknown (1 confirmed)", p.cli("report"))
        rows.extend([
            dict(seq=4, at=21, attempt="b", event="finish", phase="paused"),
            dict(seq=5, at=30, attempt="c", event="recovery", previous="b", interrupted=False),
            dict(seq=6, at=34, attempt="c", event="finish", phase="paused"),
        ])
        state["phase"] = "paused"
        engine.save(path, state)
        paused = self.read("paused")["activity"]
        self.assertEqual(paused["recoveries"], 2)
        self.assertEqual(paused["interruptions"], 1)
        self.assertEqual(paused["confirmed_interruptions"], 1)
        self.assertFalse(paused["possible_interruption"])
        self.assertEqual((paused["live"], paused["gap"], paused["paused_gap"]), (9, 15, 9))
        for command in ("status", "report"):
            text = p.cli(command)
            self.assertIn("live 9s", text)
            self.assertIn("between attempts 15s", text)
            self.assertEqual(text.count("between attempts"), 1)
            self.assertNotIn("historical estimates", text)

    def test_pre_scheduler_estimates(self):
        p = self.p
        p.cli(*p.prepare("one"))
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        state.pop("scheduler_events")
        state["events"] = [[10, "PRIVATE"], [17, "PRIVATE"]]
        engine.save(path, state)
        drive, = path.parent.glob("drive-*.json")
        engine.save(drive, dict(ended=16, seconds=4))
        stats = self.read("pending owner review")["activity"]
        self.assertIsNone(stats["live"])
        self.assertIsNone(stats["gap"])
        self.assertIsNone(stats["confirmed_interruptions"])
        self.assertEqual(stats["estimates"], dict(elapsed=7, live_seconds=4, recovery_gap_seconds=0))
        for command in ("status", "report"):
            text = p.cli(command)
            self.assertIn("between attempts unknown", text)
            self.assertIn("historical estimates elapsed 7s, live 4s, gap 0s", text)

    def test_interrupted_launch(self):
        p = self.p
        args = p.prepare("one")
        preview = json.loads(p.cli("preview", *args[1:-2], "--json"))
        with engine.lock(p.root) as directory:
            path = engine.start(p.root, directory, preview["milestone"],
                                preview["options"], preview["token"])
        original = path.read_bytes()
        # Acquire the writer lock during status and keep it through the
        # activity scan. A planning command must not look like live work.
        validate = engine.validate_inputs
        flock = fcntl.flock
        with contextlib.ExitStack() as stack:
            def overlap(*args):
                stack.enter_context(engine.lock(p.root))
                return validate(*args)

            def observe(stream, flags):
                if flags & fcntl.LOCK_SH:
                    self.assertNotEqual(Path(stream.name), self.directory / "lock")
                return flock(stream, flags)

            with (patch.object(engine, "validate_inputs", side_effect=overlap) as validation,
                  patch.object(fcntl, "flock", side_effect=observe)):
                status = json.loads(self.invoke(0, "status", "--json"))
                validation.assert_called_once()
                self.assertNotIn("active", status)
            self.assertEqual(json.loads(p.cli("report", "--json"))["outcome"], "interrupted")
        data = self.read("interrupted")
        self.assertIn("resume", data["next_action"])
        self.assertIsNone(data["activity"]["active"])
        self.assertEqual(original, path.read_bytes())
        self.assertFalse(p.log.exists())

    def test_revision_and_retained_checkpoint(self):
        p = self.p
        p.cli(*p.prepare("one"))
        previous = p.status()
        p.git("switch", "-qc", "codex/revise")
        plan = p.root / ".milestone/plan.toml"
        plan.write_text(plan.read_text().replace("Write the file", "Write it carefully"))
        p.git("commit", "-qam", "Revise task")
        proposal = json.loads(p.cli("replan", "--json"))
        p.cli("replan", "--approve", proposal["token"])
        initial = json.loads(engine.load_state(self.directory).read_text())
        self.assertEqual(initial, p.status())
        self.assertEqual(self.read("paused")["retained"], {"superseded": 1})
        old = self.read("superseded", "--token", previous["token"])
        self.assertNotIn("resume", old["next_action"])
        p.cli("abandon", "--token", initial["token"])
        self.assertNotIn("resume", self.read("abandoned")["next_action"])

    def test_setup_preserves_step(self):
        p = self.p
        p.cli(*p.prepare("one"))
        path = engine.load_state(self.directory)
        state = json.loads(path.read_text())
        state.pop("audit")
        state.update(phase="blocked")
        for step, phrase in (("bundle", "Rejected bundle"), ("correction", "Saved correction")):
            state["tasks"]["one"].update(status="blocked", failure_kind="readiness",
                                         finding="PRIVATE diagnostic", step=step)
            engine.save(path, state)
            self.assertIn(phrase, self.read("blocked")["setup"][0])
            self.assertIn(phrase, p.cli("status"))
            self.assertEqual(p.status()["tasks"]["one"]["step"], step)

    def test_optional_failure(self):
        p = self.p
        args = p.prepare("one")
        fail = p.root.parent / "fail"
        fail.touch()
        fallback = "Timing unavailable · See milestone report."
        with (patch.object(report.activity, "summarize", side_effect=ValueError("PRIVATE")),
              patch.object(report.checks, "collect", side_effect=RuntimeError("PRIVATE")) as collect):
            self.assertIn(fallback, self.invoke(2, *args))
            self.assertIn(fallback, self.invoke(0, "status"))
            with patch.object(engine, "drive", side_effect=engine.Stop("Execution stopped")):
                self.assertIn(fallback, self.invoke(2, "resume", stderr="milestone: Execution stopped\n"))
            fail.unlink()
            self.assertIn(fallback, self.invoke(0, "resume"))
            collect.assert_not_called()
        self.assertEqual(p.status()["phase"], "ready")

    def test_collection_failure_is_private_and_read_only(self):
        p = self.p
        p.cli(*p.prepare("one"))

        def snapshot():
            return (p.git("show-ref"), p.log.read_bytes(),
                    {f: f.read_bytes() for f in self.directory.rglob("*") if f.is_file()})

        before = snapshot()
        with patch.object(report.checks, "collect", side_effect=RuntimeError("PRIVATE")) as collect:
            self.assertIn("Report unavailable", self.invoke(2, "report"))
            self.assertEqual(json.loads(self.invoke(2, "report", "--json"))["outcome"], "unavailable")
            self.assertEqual(collect.call_count, 2)
        self.assertEqual(before, snapshot())
