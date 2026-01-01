"""Read-only check metrics. Work is additive, wall seconds are interval unions.

Only public check identifiers and fixed categories leave this module. Repetition
does not establish equivalence of inputs or a counterfactual saving.
The interruptions total groups held, unstarted and interrupted rows. See
outcomes for individual counts. Runner currently supplies neither scope nor
case_ids, so its targeted versus full-suite overlap remains unknown.
"""
from collections import Counter, defaultdict
import json
import os
import re
import stat

_NAME = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}"
_HEAD = r"(?:[a-f0-9]{40}|[a-f0-9]{64})"
_REASONS = ("explicit verification", "final acceptance", "reuse not requested", "prepared environment unverified",
            "no matching pass", "inputs not closed", "matching inputs and passed log",
            "owner answer required", "check did not launch")
_OUTCOMES = ("passed", "failed", "reused", "held", "unstarted", "interrupted")


def _number(value):
    return type(value) in (float, int) and 0 <= value <= 2**53


def throughput(events, *, incomplete=False):
    """Summarize validated timeline rows without exposing their payloads."""
    requested, observed = set(), set()
    retries = False
    seconds = recovered = exhausted = 0
    causes = set()
    for row in events:
        if row["event"] == "checks_queued":
            requested.add(row["attempt"])
        elif row["event"] == "capacity_wait":
            value = row.get("seconds")
            if not _number(value) or not _number(seconds + value):
                incomplete = True
                continue
            observed.add(row["attempt"])
            seconds += value
        elif row["event"] == "infra_retry":
            triple = row.get("step"), row.get("cause"), row.get("remedy")
            outcome = row.get("outcome")
            if (triple not in (("setup", "exit_75", "probe_then_setup"),
                               ("fetch", "eagain", "verify_then_fetch"))
                    or outcome not in ("recovered", "exhausted")):
                incomplete = True
                continue
            retries = True
            if outcome == "recovered":
                recovered += 1
            else:
                exhausted += 1
                causes.add(row["step"])
    # A recorded admission, even with zero wait, distinguishes an instrumented
    # run from an older checkpoint where no retries were observed.
    known = bool(observed) or retries
    return dict(resource_wait_seconds=seconds if observed else None,
                recoveries=recovered if known else None, exhausted=exhausted if known else None,
                exhausted_steps=sorted(causes),
                partial=incomplete or not observed or not requested.issubset(observed))


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _stage(value):
    if isinstance(value, str):
        if value.endswith("/checks"):
            return "task"
        if value.startswith("integration/"):
            return "integration"
        if value.startswith("audit-"):
            return "final"
        if value.startswith("recheck-"):
            return "recheck"
    return "unknown"


def _interval(start, end):
    if _number(start) and _number(end) and start <= end:
        return start, end


def _wall(spans):
    end = seconds = 0
    for left, right in sorted(spans):
        seconds += max(0, right - max(left, end))
        end = max(end, right)
    return seconds


def _counts():
    return dict(executed=0, failed=0, reused=0, interruptions=0, work=0,
                reuse_work=0, interruption_work=0,
                repeats=0, repeat_work=0, same_head_work=0, changed_head_work=0,
                unknown_head_work=0)


def _count(group, outcome, seconds, repeat):
    if outcome == "reused":
        group["reused"] += 1
        group["reuse_work"] += seconds
    elif outcome in ("passed", "failed"):
        group["executed"] += 1
        group["failed"] += outcome == "failed"
        group["work"] += seconds
        if repeat:
            group["repeats"] += 1
            group["repeat_work"] += seconds
            group[repeat] += seconds
    else:
        group["interruptions"] += 1
        group["interruption_work"] += seconds


def summarize(records):
    """Rows are in completion order. Optional case_ids describe executed cases."""
    return _summary(records, {})


def _summary(records, operations):
    totals = _counts()
    stages, names, reasons = defaultdict(_counts), defaultdict(_counts), defaultdict(_counts)
    seen = defaultdict(set)
    repeated, other = [], []
    nested = defaultdict(list)
    cases = {"full": set(), "targeted": set()}
    incomplete = cases_partial = False
    invalid = 0
    outcomes = Counter()
    try:
        records = iter(records)
    except TypeError:
        records = []
        incomplete = True
    for row in records:
        if not isinstance(row, dict):
            invalid += 1
            continue
        name, outcome, seconds = row.get("name"), row.get("outcome"), row.get("seconds")
        if not _matches(_NAME, name) or outcome not in _OUTCOMES or not _number(seconds):
            invalid += 1
            continue
        outcomes[outcome] += 1
        repeat = None
        if outcome in ("passed", "failed"):
            head = row.get("head")
            if not _matches(_HEAD, head):
                head = None
            previous = seen[name]
            if previous:
                if head and head in previous:
                    repeat = "same_head_work"
                elif head and None not in previous:
                    repeat = "changed_head_work"
                else:
                    repeat = "unknown_head_work"
            previous.add(head)
            span = _interval(row.get("started_at"), row.get("ended_at"))
            if span is None:
                incomplete = True
            else:
                (repeated if repeat else other).append(span)
                if operations and _stage(row.get("stage")) == "integration":
                    nested[row["attempt"], row.get("task")].append(span)
            ids = row.get("case_ids")
            kind = row.get("scope")
            if (kind in ("full", "targeted") and isinstance(ids, list) and ids
                    and all(isinstance(i, str) and i.strip() for i in ids)):
                cases[kind].update(ids)
            else:
                cases_partial = True
        reason = row.get("reason")
        for group in (totals, stages[_stage(row.get("stage"))], names[name],
                      reasons[reason if reason in _REASONS else "unknown"]):
            _count(group, outcome, seconds, repeat)

    # Integration wraps its own checks. Only independent operations can mask
    # their wall time. This is observed concurrency, never a savings estimate.
    for event, (start, end) in operations.values():
        stage = event["stage"]
        if stage.startswith("check ") and event.get("outcome") != "deferred":
            continue
        if stage == "integration":
            key = event["attempt"], event.get("task")
            wrapper_start = start
            for left, right in sorted(nested[key]):
                if wrapper_start <= left and start < right <= end:
                    if start < left:
                        other.append((start, left))
                    start = right
        other.append((start, end))
    wall = None
    if outcomes and len(repeated) == totals["repeats"] and (repeated or not invalid):
        wall = _wall(repeated)
    exclusive = None
    if wall is not None and not incomplete and not invalid:
        exclusive = _wall(other + repeated) - _wall(other)
    overlap = None
    if all(cases.values()):
        overlap = len(cases["full"] & cases["targeted"])
    top = sorted((n for n in names if names[n]["repeats"]),
                 key=lambda n: (-names[n]["repeat_work"], n))
    return dict(**totals, outcomes=dict(outcomes), by_stage=dict(stages), by_reason=dict(reasons),
                top_repeated=[dict(name=n, **names[n]) for n in top[:10]],
                repeat_wall=wall, exclusive_repeat_wall=exclusive, avoidable_seconds=None,
                case_overlap=overlap, case_overlap_seconds=None,
                case_coverage_partial=cases_partial or overlap is None or bool(invalid),
                invalid_records=invalid, partial=incomplete or bool(invalid) or not outcomes)


def _operations(state):
    events = state.get("scheduler_events")
    grouped = defaultdict(list)
    partial = not isinstance(events, list)
    for event in events if not partial else ():
        if not isinstance(event, dict):
            partial = True
        elif event.get("event") in ("operation_started", "operation_ended"):
            key = event.get("operation")
            if isinstance(key, str) and key:
                grouped[key].append(event)
            else:
                partial = True
    matched = {}
    for key, pair in grouped.items():
        first, last = pair[0], pair[-1]
        span = _interval(first.get("at"), last.get("at"))
        if (len(pair) != 2 or first["event"] != "operation_started"
                or last["event"] != "operation_ended" or span is None
                or not all(isinstance(first.get(k), str) and first[k]
                           and first[k] == last.get(k) for k in ("attempt", "stage"))
                or not isinstance(first.get("task", ""), str)
                or first.get("task") != last.get("task")):
            partial = True
            continue
        matched[key] = last, span
    return matched, partial


def _enrich(rows, state):
    operations, partial = _operations(state)
    keys = Counter(r["operation"] for r in rows if isinstance(r.get("operation"), str))
    overhead = []
    linked = set()
    expected = {"passed": ("returned",), "failed": ("returned", "failed"),
                "held": ("deferred",)}
    for row in rows:
        # Only the checkpoint supplies wall-clock evidence on disk.
        row.pop("started_at", None)
        row.pop("ended_at", None)
        key = row.get("operation")
        if not isinstance(key, str) or key not in operations or keys[key] != 1:
            continue
        end, span = operations[key]
        outcome = row.get("outcome")
        if (not isinstance(outcome, str)
                or not _matches(_NAME, row.get("name"))
                or end["stage"] != "check " + row["name"]
                or end.get("attempt") != row.get("attempt")
                or end.get("task") != row.get("task")
                or end.get("outcome") not in expected.get(outcome, ())):
            continue
        linked.add(key)
        if outcome == "held":
            continue  # The deferred span counts as other activity only.
        row.update(started_at=span[0], ended_at=span[1])
        # Runner includes proof lookup, post-check cleanliness and proof writes.
        if _number(row.get("seconds")) and _number(end.get("seconds")):
            delta = row["seconds"] - end["seconds"]
            if delta >= -.0005:  # runner rounds to milliseconds
                overhead.append(max(0, delta))
    result = _summary(rows, operations)
    readiness = [span for event, span in operations.values() if event["stage"].startswith("readiness ")]
    result["readiness_wall"] = _wall(readiness) if readiness else None
    result["verification_overhead_work"] = sum(overhead) if overhead else None
    result["overhead_samples"] = len(overhead)
    if partial or any(e["stage"].startswith("check ") and k not in linked
                      for k, (e, _) in operations.items()):
        result.update(partial=True, exclusive_repeat_wall=None)
    return result


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def _object(raw):
    def reject(_):
        raise ValueError("nonfinite")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=reject)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError, OverflowError):
        pass


def _read(directory, name, limit):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            return
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            current = os.fstat(fd)
            if (stat.S_ISREG(current.st_mode) and current.st_nlink == 1
                    and os.path.samestat(info, current) and current.st_size <= limit):
                raw = stream.read(limit + 1)
                if len(raw) == current.st_size:
                    return raw
    except OSError:
        pass


# Follow only driver-created directory layouts, never a path from a row,
# checkpoint or reply. Keep directory descriptors pinned across reads.
def _files(parent, pattern, partial, *, child=None):
    try:
        fd = os.open(child, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=parent) if child is not None else os.dup(parent)
        try:
            for name in sorted(os.listdir(fd)):
                if _matches(pattern, name):
                    yield fd, name
        finally:
            os.close(fd)
    except OSError:
        partial.append(True)


def _logs(root, partial):
    review = r"reviewer(?:-retry|-[a-f0-9]{32})?\.log"
    for parent, folder in _files(root, _NAME + r"-[a-f0-9]{12}|audit-[a-f0-9]{32}", partial):
        if _matches(r"audit-[a-f0-9]{32}", folder):
            yield from _files(parent, review, partial, child=folder)
        else:
            turns = r"[1-9][0-9]*|interrupted-[0-9]+-[a-f0-9]{32}"
            for task, turn in _files(parent, turns, partial, child=folder):
                yield from _files(task, review + r"|coder\.log", partial, child=turn)


def _claude_usage(raw):
    # workers.invoke frames stdout separately from diagnostics and Codex answers.
    marker = b"\n--- stdout ---\n"
    if not raw or raw.count(marker) != 1:
        return
    payload = raw.partition(marker)[2]
    if len(payload) > 1_048_576:
        return
    obj = _object(payload)
    if (not obj or obj.get("type") != "result" or obj.get("subtype") != "success"
            or obj.get("is_error") is not False or not isinstance(obj.get("result"), str)
            or {"structured_output", "verdict", "message"} & obj.keys()):
        return
    usage = obj.get("usage", {})
    if not isinstance(usage, dict):
        return
    values = {}
    for field in ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                  "cache_read_input_tokens"):
        if field in usage:
            if type(usage[field]) is not int or not _number(usage[field]):
                return
            values[field] = usage[field]
    if "total_cost_usd" in obj:
        if not _number(obj["total_cost_usd"]):
            return
        values["cost_usd"] = obj["total_cost_usd"]
    return values or None


def _providers(root, state):
    options = state.get("options")
    options = options if isinstance(options, dict) else {}
    roles = {}
    for role in ("coder", "reviewer"):
        name = options.get(role)
        roles[role] = name if name in ("codex", "claude") else "unknown"
    totals = {name: dict(files=0, receipts=0, usage_receipts=0, cost_receipts=0)
              for name in roles.values()}
    costs = []
    if root is not None:
        for fd, name in _logs(root, []):
            provider = roles["coder" if name == "coder.log" else "reviewer"]
            group = totals[provider]
            group["files"] += 1
            # Codex exec logs plain text and a final answer, no usage envelope.
            if provider != "claude":
                continue
            values = _claude_usage(_read(fd, name, 2_097_152))
            if values:
                group["receipts"] += 1
                if values.keys() - {"cost_usd"}:
                    group["usage_receipts"] += 1
                for field, value in values.items():
                    group[field] = group.get(field, 0) + value
                if "cost_usd" in values:
                    group["cost_receipts"] += 1
                    costs.append(values["cost_usd"])
    # Files alone cannot prove all launches were retained.
    return dict(providers=totals, cost_usd=sum(costs) if costs else None,
                cost_coverage="partial" if costs else "unknown",
                usage_coverage="partial" if any(g["usage_receipts"] for g in totals.values()) else "unknown",
                missing_providers=sorted(p for p, g in totals.items() if not g["receipts"]),
                missing_usage=sorted(p for p, g in totals.items() if not g["usage_receipts"]),
                missing_cost=sorted(p for p, g in totals.items() if not g["cost_receipts"]))


def _run_directory(path):
    if path.name != "state.json" or ".." in path.parts:
        return
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    search = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))
    # Canonicalize driver-selected ancestors (including macOS /var and /tmp).
    # Still reject links at the run directory, checkpoint and all descendants.
    run = path.parent.absolute()
    parent = run.parent.resolve(strict=True) / run.name
    fd = os.open(parent.anchor, flags | search)
    try:
        for component in parent.parts[1:]:
            child = os.open(component, flags | search, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return os.open(".", flags | os.O_RDONLY, dir_fd=fd)
    finally:
        os.close(fd)


def collect(path, state):
    """Read only the selected run, including retained pre-scheduler receipts."""
    state = state if isinstance(state, dict) else {}
    rows, partial = [], []
    root = None
    try:
        root = _run_directory(path)
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        if root is not None:
            for directory, name in _files(root, r"[^.]+\.json", partial, child="verification"):
                row = _object(_read(directory, name, 262144) or b"")
                if row is None:
                    partial.append(True)
                else:
                    rows.append(row)
        result = _enrich(rows, state)
        if root is None or (partial and not rows):
            result.update(dict.fromkeys(_counts()))
            result["unavailable_reason"] = ("run directory unavailable" if root is None
                                            else "verification records unavailable")
        if partial:
            result.update(partial=True, exclusive_repeat_wall=None)
        result.update(_providers(root, state))
        return result
    finally:
        if root is not None:
            os.close(root)
