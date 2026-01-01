"""Public performance views. Never serialize the coordinator checkpoint."""
from collections import Counter
import json
import os
import re

from . import activity, checks, display, engine, handoff


def _value(value):
    return "unknown" if value is None else f"{value:.3f}".rstrip("0").rstrip(".")


def _seconds(value):
    return "unknown" if value is None else _value(value) + "s"


def _timing(stats):
    if not stats:
        return "Timing unavailable"
    partial = " (partial)" if stats.get("incomplete", True) else ""
    timing = (f"Elapsed {_seconds(stats['elapsed'])} · live {_seconds(stats['live'])}"
              f" · active {_seconds(stats['active'])} · between attempts {_seconds(stats['gap'])}{partial}")
    estimates = stats.get("estimates", {})
    if estimates:
        labels = {"elapsed": "elapsed", "live_seconds": "live", "recovery_gap_seconds": "gap"}
        timing += " · historical estimates " + ", ".join(
            f"{labels[key]} {_seconds(value)}" for key, value in estimates.items())
    return timing


def hint(path, stats=None):
    """Optional telemetry must never change a driver result."""
    try:
        if stats is None:
            stats = measure(json.loads(path.read_text()), path)
        timing = _timing(stats)
    except Exception:
        timing = "Timing unavailable"
    return timing + " · See milestone report."


def _historical_drives(path):
    """Read only bounded local drive receipts for pre-scheduler runs."""
    try:
        root = checks._run_directory(path)
    except (OSError, ValueError, RuntimeError):
        return {}
    if root is None:
        return {}
    drives = []
    try:
        for directory, name in checks._files(root, r"drive-[0-9]+\.json", []):
            row = checks._object(checks._read(directory, name, 4096) or b"")
            if not row or not all(type(row.get(k)) in (int, float) and 0 <= row[k] < 1e15
                                  for k in ("ended", "seconds")):
                return {}
            drives.append(row)
    finally:
        os.close(root)
    if not drives:
        return {}
    live = sum(row["seconds"] for row in drives)
    gap = drives[-1]["ended"] - drives[0]["ended"] + drives[0]["seconds"] - live
    return dict(live_seconds=round(live, 3), recovery_gap_seconds=round(max(0, gap), 3))


def measure(state, path=None):
    if path and not state.get("scheduler_events"):
        state = dict(state, verification=_historical_drives(path))
    stats = activity.summarize(state)
    possible = handoff.outcome(state) == "interrupted"
    stats.update(confirmed_interruptions=stats["interruptions"], possible_interruption=possible)
    if possible:
        stats["interruptions"] = None
    if possible or state.get("active"):
        stats["incomplete"] = True
    return stats


def outcome_label(outcome):
    if outcome == "interrupted":
        return "possibly interrupted (driver may be between operations, confirm exit)"
    return outcome


def interruption_label(stats):
    label = "interruptions " + _value(stats["interruptions"])
    if stats["possible_interruption"]:
        label += f" ({_value(stats['confirmed_interruptions'])} confirmed)"
    return label


def build(path, state, action):
    # A corrupt question identifier must not inject private text into a command.
    if state.get("questions") and action == engine.hold_action(state):
        key = next(iter(state["questions"]))
        if not re.fullmatch(r"@audit|[A-Za-z0-9][A-Za-z0-9_-]{0,63}", key):
            action = "Inspect the owner hold in milestone status."
    tasks = state.get("tasks", {})
    waits = sorted({note for row in [state, *tasks.values()] if (note := display.setup_wait(row))})
    prior = Counter(r["disposition"] for r in state.get("retained_runs", []))
    stats = measure(state, path)
    # Activity validates sequence, timestamps and attempt boundaries.
    events = state["scheduler_events"] if stats["elapsed"] is not None else ()
    return dict(outcome=handoff.outcome(state), activity=stats,
                throughput=checks.throughput(events, incomplete=stats["incomplete"]),
                checks=checks.collect(path, state) if path else {},
                integrated=sum(t["status"] == "integrated" for t in tasks.values()),
                blocked=sum(t["status"] == "blocked" for t in tasks.values()),
                reviewed=sum(t["status"] == "reviewed" for t in tasks.values()),
                pending_integration=state["phase"] != "empty" and bool(state.get("pending")),
                retained=dict(prior),
                open_questions=len(state.get("questions", {})), setup=waits, next_action=action)


def _largest(a, c):
    # Compare wall seconds only. Task and slot totals scale with concurrency.
    spans = {"blocked gaps": a["blocked_gap"], "paused gaps": a["paused_gap"],
             "setup/probes": c.get("readiness_wall"), "repeat checks": c.get("repeat_wall"),
             "runnable backlog": a["runnable_backlog_seconds"]}
    spans.update(a["stage_seconds_non_additive"] or {})
    largest = max(((seconds, label) for label, seconds in spans.items() if seconds),
                  default=None)
    if largest is None:
        return "none measured"
    seconds, label = largest
    return f"{label} {_seconds(seconds)}"


def lines(data):
    a, c, t = data["activity"], data["checks"], data["throughput"]
    outcome = outcome_label(data["outcome"])
    if data["pending_integration"]:
        outcome += " · integration pending"
    if data["retained"]:
        outcome += " · prior runs " + ", ".join(f"{n} {k}" for k, n in data["retained"].items())
    yield (f"Foreman · {outcome} · {data['integrated']} integrated, "
           f"{data['reviewed']} reviewed, {data['blocked']} blocked")
    if data["outcome"] == "empty":
        yield "No active run to measure."
        yield "Next: " + data["next_action"]
        return
    yield _timing(a)
    yield f"Largest observed delay or stage (non-additive) · {_largest(a, c)}"
    yield (f"Blocked gaps {_seconds(a['blocked_gap'])} · paused gaps {_seconds(a['paused_gap'])}"
           f" · setup/probes {_seconds(c.get('readiness_wall'))}"
           f" · capacity wait {_seconds(t['resource_wait_seconds'])} (non-additive)")
    yield (f"Queue {_value(a['queue_task_seconds'])} task-seconds · integration wait "
           f"{_value(a['integration_wait_task_seconds'])} task-seconds · "
           f"idle {_value(a['idle_slot_seconds'])} slot-seconds · "
           f"{_value(a['idle_with_backlog_slot_seconds'])} with backlog")
    # Checks returns up to ten names ordered by repeat work, breaking
    # frequency ties here in favor of the longer-running check.
    top = max(c.get("top_repeated", []), key=lambda row: row["repeats"], default=None)
    leader = "none observed"
    if top:
        unit = "repeat" if top["repeats"] == 1 else "repeats"
        leader = f"{top['name']} ({top['repeats']} {unit})"
    yield (f"Checks {_value(c.get('executed'))} executed, {_value(c.get('reused'))} reused, "
           f"{_value(c.get('failed'))} failed · repeat work {_seconds(c.get('repeat_work'))}, "
           f"wall {_seconds(c.get('repeat_wall'))}, exclusive {_seconds(c.get('exclusive_repeat_wall'))}"
           + (" (partial)" if c.get("partial", True) else ""))
    yield f"Most repeats among top checks · {leader} · avoidable work unknown"
    yield (f"Retries {_value(a['retries'])} including {_value(a['corrections'])} corrections · "
           f"restarts {_value(a['recoveries'])} · {interruption_label(a)}")
    labels = {"fetch": "temporary fetch failure (EAGAIN)", "setup": "setup exit 75"}
    causes = ", ".join(labels[step] for step in t["exhausted_steps"])
    yield (f"Automatic retries · recoveries {_value(t['recoveries'])} · exhausted {_value(t['exhausted'])}"
           + (f" after retry for {causes}" if causes else "")
           + (" (partial)" if t["partial"] else ""))
    yield (f"Holds {_value(a['holds'])} · answers {_value(a['answers'])} · "
           f"open questions {data['open_questions']} · repairs {_value(a['repairs'])}"
           + (" · " + " ".join(data["setup"]) if data["setup"] else ""))
    yield (f"Selected run only · provider cost USD {_value(c.get('cost_usd'))} "
           f"({c.get('cost_coverage', 'unknown')}) · usage coverage {c.get('usage_coverage', 'unknown')}")
    yield "Next: " + data["next_action"]


def show(path, state, action, raw):
    data = build(path, state, action)
    print(json.dumps(data, allow_nan=False) if raw else "\n".join(lines(data)))
    return 0
