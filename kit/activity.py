"""Read-only measurements for one checkpoint. All times are observed seconds."""

from collections import Counter, defaultdict
from itertools import groupby


def _seconds(value):
    # Bound even adversarial JSON numbers before doing arithmetic.
    return type(value) in (float, int) and 0 <= value < 1e15


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _union(intervals):
    end = total = 0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


def _attempts(rows):
    """Validate the append order before attributing any time to a driver."""
    if not isinstance(rows, list) or not rows:
        return
    last = 0
    for seq, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or type(row.get("seq")) is not int
                or row["seq"] != seq or not _name(row.get("attempt"))
                or not _name(row.get("event")) or not _seconds(row.get("at"))
                or row["at"] < last):
            return
        last = row["at"]
    attempts = []
    seen = set()
    for key, group in groupby(rows, lambda r: r["attempt"]):
        batch = list(group)
        first = batch[0]
        if (key in seen or first["event"] != ("recovery" if attempts else "begin")
                or any(r["event"] in ("begin", "recovery") for r in batch[1:])
                or any(r["event"] == "finish" for r in batch[:-1])):
            return
        if attempts:
            prior = attempts[-1][-1]
            if (first.get("previous") != prior["attempt"]
                    or not _seconds(first.get("gap_seconds", 0))
                    or first.get("gap_seconds", 0) > first["at"] - prior["at"]
                    or first.get("interrupted") is not (prior["event"] != "finish")):
                return
        seen.add(key)
        attempts.append(batch)
    return attempts


def _stage(name):
    if name in ("coding", "review", "integration", "final audit", "checks", "setup"):
        return name
    if name.startswith("check "):
        return "checks"
    if name.startswith("readiness "):
        return "readiness"
    return "other"


def _operations(rows, result, partial):
    groups = defaultdict(list)
    stages = defaultdict(list)
    for row in rows:
        if row["event"] in ("operation_started", "operation_ended"):
            if not _name(row.get("operation")):
                partial.add("active")
                continue
            groups[row["attempt"], row["operation"]].append(row)
    for pair in groups.values():
        start, end = pair[0], pair[-1]
        if (len(pair) != 2 or start["event"] != "operation_started"
                or end["event"] != "operation_ended"
                or not _name(start.get("stage")) or start["stage"] != end.get("stage")
                or not _name(start.get("task")) or start["task"] != end.get("task")
                or ("seconds" in end and not _seconds(end["seconds"]))):
            partial.add("active")
            continue
        stages[_stage(start["stage"])].append((start["at"], end["at"]))
    if stages or "active" not in partial:
        result["active"] = _union(span for spans in stages.values() for span in spans)
        result["stage_seconds_non_additive"] = {k: _union(v) for k, v in stages.items()}


def _capacity(state, attempts, result, partial):
    """Sweep event boundaries. A round failure is internal to an admission."""
    limit = _mapping(state.get("options")).get("pairs")
    valid = type(limit) is int and 1 <= limit <= 16
    impact = _mapping(_mapping(state.get("revision")).get("impact"))
    idle = backlog = backlog_time = queue = waiting = 0
    queued = reviewed = 0
    eligible, promoted = set(), set()
    # Eligibility survives recovery. Queue timestamps and occupied slots do not.
    runnable, blocked = set(), set()
    for batch in attempts:
        ready, integration = {}, {}
        running = set()
        # A later admission proves the block lifted even without a retry row.
        runnable.update(row["task"] for row in batch if row["event"] == "started"
                        and _name(row.get("task")) and row["task"] in blocked)
        held = False
        previous = batch[0]["at"]
        for row in batch:
            now, event, task = row["at"], row["event"], row.get("task")
            if valid:
                free = (limit - len(running)) * (now - previous)
                idle += free
                if runnable and not held:
                    backlog += free
                    backlog_time += now - previous
            previous = now
            if event in ("hold", "pause"):
                held = True
            if event not in ("eligible", "started", "integration_wait", "integrating",
                             "retry", "failure", "integrated"):
                continue
            if not _name(task):
                if event == "failure" and task is None:
                    continue  # Final audit or final checks.
                valid = False
                partial.update(("queue", "integration_wait"))
                continue
            if event == "eligible":
                if task in eligible:
                    partial.add("queue")
                    ready.pop(task, None)
                    valid = False
                elif impact.get(task) != "recheck":
                    ready[task] = now
                    runnable.add(task)
                eligible.add(task)
            elif event == "started":
                if task in ready:
                    queue += now - ready.pop(task)
                    queued += 1
                elif task not in eligible:
                    partial.add("queue")
                runnable.discard(task)
                blocked.discard(task)
                if task in running or task in integration:
                    valid = False
                running.add(task)
                if valid and len(running) > limit:
                    valid = False
            elif event == "integration_wait":
                if task not in running:
                    valid = False
                running.discard(task)
                if task in integration:
                    integration[task] = None
                    partial.add("integration_wait")
                    valid = False
                else:
                    integration[task] = now
            elif event == "integrating":
                start = integration.pop(task, None)
                if start is not None:
                    waiting += now - start
                    reviewed += 1
                elif row.get("stage") != "recheck" and task not in promoted:
                    partial.add("integration_wait")
                promoted.add(task)
                if task in running:
                    valid = False
            elif event == "failure" and "round" not in row:
                if task in running or task in runnable:
                    blocked.add(task)
                running.discard(task)
                runnable.discard(task)
            elif event == "retry" and task not in running and row.get("stage") not in (
                    "integration", "recheck", "final audit"):
                runnable.add(task)
            elif event == "integrated" and task in running:
                valid = False
        if running:
            valid = False
        if ready:
            partial.add("queue")
        if integration:
            partial.add("integration_wait")
    if valid:
        result.update(idle_slot_seconds=idle, idle_with_backlog_slot_seconds=backlog,
                      runnable_backlog_seconds=backlog_time)
    else:
        partial.add("idle")
    if queued or "queue" not in partial:
        result["queue_task_seconds"] = queue
    if reviewed or "integration_wait" not in partial:
        result["integration_wait_task_seconds"] = waiting


def _counts(rows, result):
    events = Counter(row["event"] for row in rows)
    causes = {}
    corrections = infrastructure = 0
    for row in rows:
        task = row.get("task")
        if not _name(task):
            continue
        if row["event"] == "failure":
            causes[task] = row.get("kind")
        elif row["event"] == "retry":
            cause = causes.pop(task, None)
            if "round" in row or cause == "defect":
                corrections += 1
            elif cause == "infrastructure" or (
                    cause is None and row.get("stage") in ("review", "final audit")):
                # review() retries an unreadable provider reply inline,
                # without a separate task failure transition.
                infrastructure += 1
        elif row["event"] == "started":
            causes.pop(task, None)
    result.update(holds=events["hold"], answers=events["answered"], retries=events["retry"],
                  failures=events["failure"], recoveries=events["recovery"],
                  interruptions=sum(r["event"] == "recovery" and r["interrupted"] for r in rows),
                  corrections=corrections, infrastructure_retries=infrastructure,
                  other_retries=events["retry"] - corrections - infrastructure,
                  pauses=events["pause"], starts=events["started"], integrated=events["integrated"])


def _history(state):
    """Older receipts are estimates only. Never parse free-form log messages."""
    estimates = {}
    events = state.get("events")
    if isinstance(events, list) and len(events) >= 2:
        times = [r[0] for r in events if isinstance(r, list) and r and _seconds(r[0])]
        if len(times) == len(events) and times == sorted(times):
            estimates["elapsed"] = times[-1] - times[0]
    verification = _mapping(state.get("verification"))
    for name in ("live_seconds", "recovery_gap_seconds"):
        if _seconds(verification.get(name)):
            estimates[name] = verification[name]
    return estimates


def summarize(state):
    """Partial totals include only matched spans. Unknown measurements are null."""
    state = _mapping(state)
    result = dict.fromkeys((
        "elapsed", "live", "gap", "blocked_gap", "paused_gap", "active",
        "stage_seconds_non_additive", "queue_task_seconds", "integration_wait_task_seconds",
        "idle_slot_seconds", "idle_with_backlog_slot_seconds", "runnable_backlog_seconds",
        "holds", "answers", "retries",
        "failures", "recoveries", "interruptions", "corrections", "infrastructure_retries",
        "other_retries", "pauses", "starts", "integrated", "repairs"))
    rows = state.get("scheduler_events")
    revision = "revision" in state or (isinstance(rows, list) and bool(rows)
                                       and "previous_run" in _mapping(rows[0]))
    result.update(scope="selected run only", revision=revision, incomplete=True)
    prior = state.get("prior_repairs", [])
    if isinstance(prior, list):
        repairs = prior + ([state["repair"]] if "repair" in state else [])
        ids = {_mapping(r).get("id") for r in repairs if _name(_mapping(r).get("id"))}
        if len(ids) == len(repairs):
            result["repairs"] = len(ids)
    attempts = _attempts(rows)
    if not attempts:
        result.update(partial=["scheduler_events"], estimates=_history(state))
        answers = state.get("answers")
        if (not rows and not revision and isinstance(answers, list)
                and all(isinstance(a, list) and len(a) == 2 and all(map(_name, a)) for a in answers)):
            result["answers"] = len(answers)
        return result

    partial = set()
    if result["repairs"] is None:
        partial.add("repairs")
    spans = [(batch[0]["at"], batch[-1]["at"]) for batch in attempts]
    elapsed = spans[-1][1] - spans[0][0]
    gaps = Counter()
    for batch, following in zip(attempts, attempts[1:]):
        end = batch[-1]
        phase = end.get("phase") if end["event"] == "finish" else None
        if phase in ("paused", "blocked"):
            gaps[phase] += following[0]["at"] - end["at"]
    live = _union(spans)
    result.update(elapsed=elapsed, live=live, gap=max(0, elapsed - live),
                  blocked_gap=gaps["blocked"], paused_gap=gaps["paused"])
    if any(batch[-1]["event"] != "finish" for batch in attempts):
        partial.add("attempt")
    _counts(rows, result)
    _operations(rows, result, partial)
    _capacity(state, attempts, result, partial)
    result.update(incomplete=bool(partial), partial=sorted(partial))
    return result
