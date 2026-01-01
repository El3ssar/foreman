"""Local scripted load on the real Git scheduler. No provider credentials needed."""
from collections import Counter
import contextlib
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.validation_baseline import ROOT, SMALL, comparison, final, project, samples
from tools.validation_gate import require, validate


def graph_full():
    graph = {}
    previous = []
    for layer in range(6):
        group = [f"t{layer}{i}" for i in range(8)]
        for i, key in enumerate(group):
            graph[key] = [previous[i], previous[(i+1) % 8]] if previous else []
        previous = group
    return dict(graph, join=previous)


def observe():
    """Driver-side stopwatches. Never read event rows or report timestamps."""
    from kit import engine, runner, scheduler, timeline
    from kit.cli import main

    log = Path.cwd().parent / "observer"

    def mark(kind, key, start=None):
        end = time.time()
        with log.open("ab", buffering=0) as stream:
            stream.write((json.dumps([kind, key, start, end]) + "\n").encode())

    active, one, git = engine.active, runner.Runner.one, engine.git
    run, admit, collect, prepare = scheduler.run, engine.admit, engine.collect, scheduler.prepare
    emit, telemetry = timeline.emit, engine.telemetry

    def transition(state, event, task=None, **fields):
        if event not in ("begin", "finish", "eligible", "started", "integration_wait", "integrating"):
            return emit(state, event, task, **fields)
        start = time.time()
        emit(state, event, task, **fields)
        mark("boundary:" + event, task, start)

    @contextlib.contextmanager
    def operation(folder, step, *args, **kwargs):
        outer = time.time()
        event = None
        try:
            with active(folder, step, *args, **kwargs):
                if step == "check combination":
                    event = args[1]
                start = time.time()
                try:
                    yield
                finally:
                    mark("operation", step, start)
                    if event is not None:
                        mark("command", [event["head"], event["operation"]], start)
        finally:
            mark("outer", step, outer)
            if event is not None:
                mark("envelope", event["operation"], outer)

    def receipt(path, data):
        if path.parent.name == "verification":
            mark("receipt", [path.name, data["operation"]])
        return telemetry(path, data)

    def check(self, cwd, sha, *args):
        start = time.time()
        try:
            return one(self, cwd, sha, *args)
        finally:
            mark("verification", sha, start)

    def command(root, *args):
        result = git(root, *args)
        if args[0] == "update-ref" and len(args) == 4:
            mark("published", args[2])
        return result

    def begin(*args):
        mark("begin", "")
        return run(*args)

    def admission(root, runner, spec, state, path, task, *args):
        mark("admit", task["id"])
        return admit(root, runner, spec, state, path, task, *args)

    def release(state, path, key, job):
        mark("release", key)
        return collect(state, path, key, job)

    def promote(*args):
        mark("promote", args[-1]["id"])
        return prepare(*args)

    timeline.emit, engine.telemetry = transition, receipt
    engine.active, runner.Runner.one, engine.git = operation, check, command
    scheduler.run, engine.admit, engine.collect, scheduler.prepare = begin, admission, release, promote
    return main()


def intervals(spans):
    edges = []
    for start, end in spans:
        require(start < end, "positive interval")
        edges.extend([(start, 1), (end, -1)])
    total = live = peak = previous = 0
    for at, delta in sorted(edges):
        if live:
            total += at - previous
        live += delta
        peak = max(peak, live)
        previous = at
    return total, peak


def compare(name, observed, reported, tolerance=0, reason="exact count"):
    require(0 <= tolerance < observed, name + " measurement resolution")

    require(type(reported) in (float, int) and reported >= 0 and
            abs(observed - reported) <= tolerance, name)
    return dict(observed=observed, reported=reported, tolerance=tolerance, reason=reason)


def capacity(pairs, start, end, spans):
    """Sweep (eligible, admitted, released) triples, counting each occupied slot."""
    edges = []
    for ready, admit, release in spans:
        require(start <= ready <= admit < release <= end, "capacity boundaries")
        edges.extend(((ready, 0, 1), (admit, 1, -1), (release, -1, 0)))
    busy = queued = idle = backlog = 0
    previous = start
    for at, occupied, waiting in sorted(edges):
        free = (pairs - busy) * (at - previous)
        idle += free
        if queued:
            backlog += free
        busy += occupied
        queued += waiting
        require(0 <= busy <= pairs, "pair occupancy")
        previous = at
    return idle + pairs * (end - previous), backlog


def match_checks(rows, checks):
    """Match nested probes by identity and containment, then order by receipt."""
    receipts = sorted((key[0], key[1], end) for kind, key, _, end in rows if kind == "receipt")
    commands = {key[1]: (key[0], a, b) for kind, key, a, b in rows if kind == "command"}
    envelopes = {key: (a, b) for kind, key, a, b in rows if kind == "envelope"}
    work = [(key, a, b) for kind, key, a, b in rows if kind == "verification"]
    counts = Counter(r[0] for r in rows)
    require(all(counts[k] == len(checks) for k in ("receipt", "command", "envelope", "verification"))
            and len(commands) == len(envelopes) == len(checks)
            and commands.keys() == envelopes.keys() == {op for _, op, _ in receipts}, "check identities")
    ordered = []
    used_samples, used_calls = set(), set()
    for _, op, recorded in receipts:
        head, start, end = commands[op]
        left, right = envelopes[op]
        samples_here = [i for i, r in enumerate(checks)
                        if head == r[4] and start <= r[2] < r[3] <= end]
        calls = [i for i, (sha, a, b) in enumerate(work)
                 if head == sha and a <= left <= start < end <= right <= recorded <= b]
        require(len(samples_here) == len(calls) == 1 and samples_here[0] not in used_samples
                and calls[0] not in used_calls, "check probes")
        used_samples.add(samples_here[0])
        used_calls.add(calls[0])
        ordered.append(((start, end), (left, right), (work[calls[0]][1], recorded)))
    return tuple(zip(*ordered))


def evidence(p, graph, pairs, digest, wall):
    state = final(p, graph)
    rows = [json.loads(s) for s in (p.root.parent / "observer").read_text().splitlines()]
    coders, reviews, checks = (samples(p, role) for role in ("coder", "reviewer", "check"))
    expected = Counter(graph.keys())
    require(Counter(r[1] for r in coders) == expected == Counter(r["task"] for r in state["edits"])
            and Counter(r[1] for r in reviews) == expected + Counter(["audit"]), "unique work")
    require(len(checks) == 2*len(graph)+1 and all(r[5] == "pass" for r in checks),
            "task, combination and final checks")

    require(checks[-1][4] == state["tip"] and checks[-1][3] <= reviews[-1][2],
            "final verification before audit")

    def times(kind):
        selected = [(key, end) for event, key, _, end in rows if event == kind]
        require(len(selected) == len(dict(selected)), kind)
        return dict(selected)

    published = times("published")
    admitted, released, promoted = map(times, ("admit", "release", "promote"))
    require(admitted.keys() == released.keys() == promoted.keys() == graph.keys(), "admissions")
    entry = times("begin")[""]
    boundaries = {}
    uncertainty = Counter()
    for kind, key, left, right in rows:
        if kind.startswith("boundary:"):
            event = kind.split(":")[1]
            require((event, key) not in boundaries and left <= right, "transition probes")
            boundaries[event, key] = left
            uncertainty[event] += right - left
    start, end = boundaries["begin", None], boundaries["finish", None]
    elapsed = end - start
    deliveries, spans, driver_spans = [], [], []
    queue = wait = 0
    for key, deps in graph.items():
        task = state["tasks"][key]
        coder = next(r for r in coders if r[1] == key)
        review = next(r for r in reviews if r[1] == key)
        tip = task["integrated"]
        ready = max((published[state["tasks"][k]["integrated"]] for k in deps), default=entry)
        require(ready <= admitted[key] <= coder[2] < coder[3] <= review[2] < review[3]
                <= released[key] <= promoted[key] <= published[tip], "process order")
        require(coder[4] == task["base"] and p.git("show", tip+":"+key) == "ok" and
                any(r[4] == task["head"] and coder[3] <= r[2] < r[3] <= review[2]
                    for r in checks) and
                any(r[4] == tip and promoted[key] <= r[2] < r[3] <= published[tip]
                    for r in checks), "tested delivery")
        eligible = boundaries["eligible", key]
        occupied = boundaries["started", key]
        free = boundaries["integration_wait", key]
        writer = boundaries["integrating", key]
        require(start <= ready <= eligible <= admitted[key] <= occupied <= coder[2]
                and released[key] <= free <= writer <= promoted[key] <= published[tip] <= end,
                "transition order")
        driver_spans.append((ready, admitted[key], released[key]))
        spans.append((eligible, occupied, free))
        queue += occupied - eligible
        wait += writer - free
        deliveries.append(dict(id=key, after=deps, started=coder[2], finished=coder[3],
                               observed_integrated=published[tip], contents_ok=True, review_passed=True))
    _, slots = intervals((admitted[k], released[k]) for k in graph)
    _, peak = intervals((r[2], r[3]) for r in coders)
    require(peak == slots == pairs, "observed capacity")
    idle, backlog = capacity(pairs, start, end, spans)
    driver_idle, driver_backlog = capacity(pairs, start, end, driver_spans)
    driver_queue = sum(admit - ready for ready, admit, _ in driver_spans)
    driver_wait = sum(promoted[k] - released[k] for k in graph)
    ops = [(a, b) for kind, _, a, b in rows if kind == "operation"]
    commands, outer_checks, work = match_checks(rows, checks)
    outer = [(a, b) for kind, _, a, b in rows if kind == "outer"]
    active, overlap = intervals(ops)
    repeat_wall = intervals(commands[1:])[0]
    require(len(ops) == len(outer) and len(outer_checks) == len(work), "complete boundaries")
    for r in coders + reviews:
        step = "coding" if r[0] == "coder" else "final audit" if r[1] == "audit" else "review"
        require(any(kind == "operation" and key == step and left <= r[2] < r[3] <= right
                    for kind, key, left, right in rows), "provider within observed activity")
    require(overlap >= 2 and active < sum(b-a for a, b in ops), "overlapping operations")
    # The uninterrupted attempt contains scheduler entry through the audit
    # script's last observation and fits inside the entire driver subprocess.
    minimum = reviews[-1][3] - entry
    require(0 < minimum <= elapsed <= wall, "attempt bounds")
    # Each endpoint can move by at most its measured call width. During
    # that uncertainty at most one pair changes occupancy, but eligibility
    # and admission can change whether *all* free slots count as backlog.
    clock = uncertainty["begin"] + uncertainty["finish"]
    occupancy = uncertainty["started"] + uncertainty["integration_wait"]
    reason = "Measured transition call widths plus 1 microsecond for arithmetic"
    observations = dict(
        executed=(len(checks),),
        repeat_work=(sum(b-a for a, b in work[1:]), .003*len(work),
                     "3 ms per verification for wrapper overhead and rounding"),
        repeat_wall=(repeat_wall, intervals(outer_checks[1:])[0] - repeat_wall + .001,
                     "Measured check context entry and exit plus 1 ms rounding"),
        active=(active, intervals(outer)[0] - active + .001,
                "Measured operation context entry and exit plus 1 ms rounding"),
        elapsed=(elapsed, clock + 1e-6, reason),
        live=(elapsed, clock + 1e-6, reason),
        idle_slot_seconds=(idle, pairs * clock + occupancy + 1e-6, reason),
        idle_with_backlog_slot_seconds=(
            backlog, pairs * (uncertainty["eligible"] + occupancy) + 1e-6, reason),
        queue=(queue, uncertainty["eligible"] + uncertainty["started"] + 1e-6, reason),
        integration_wait=(wait, uncertainty["integration_wait"] + uncertainty["integrating"] + 1e-6,
                          reason))
    # Fixed per-task budgets, independent of the discrepancies being tested.
    # Publication precedes eligibility scanning. Writer dispatch follows checkpoint I/O.
    independent = {}
    for field, value, allowance in (
            ("queue_task_seconds", driver_queue, .050),
            ("integration_wait_task_seconds", driver_wait, .050),
            ("idle_slot_seconds", driver_idle, .005),
            ("idle_with_backlog_slot_seconds", driver_backlog, .055 * pairs)):
        tolerance = allowance * len(graph)
        independent[field] = dict(observed=value, tolerance=tolerance, resolved=value > tolerance)
    return dict(driver_estimates=independent, graph=deliveries, pairs=pairs, workload=digest,
                attempt_bounds=dict(minimum=minimum, maximum=wall), observations=observations,
                audit_passed=True, peak_coders=peak, peak_pairs=slots)


def measure(retained, report):
    c, a = report["checks"], report["activity"]
    observations = retained["observations"]
    require(report["integrated"] == len(retained["graph"]) and
            c["repeats"] == observations["executed"][0]-1 and
            c["failed"] == c["reused"] == 0, "report counts")
    values = dict(executed=c["executed"], repeat_work=c["repeat_work"],
                  repeat_wall=c["repeat_wall"], active=a["active"], elapsed=a["elapsed"],
                  live=a["live"], idle_slot_seconds=a["idle_slot_seconds"],
                  idle_with_backlog_slot_seconds=a["idle_with_backlog_slot_seconds"],
                  queue=a["queue_task_seconds"], integration_wait=a["integration_wait_task_seconds"])
    comparisons = {}
    for name, (observed, *options) in observations.items():
        comparisons[name] = compare(name, observed, values[name], *options)
    bounds = retained["attempt_bounds"]
    for field in ("elapsed", "live"):
        require(bounds["minimum"] <= a[field] <= bounds["maximum"], "driver " + field)
    for field, row in retained["driver_estimates"].items():
        require(abs(row["observed"] - a[field]) <= row["tolerance"], "driver " + field)
    return comparisons


def controls(retained, report):
    comparisons = measure(retained, report)
    for name, row in comparisons.items():
        section = "checks" if name in ("executed", "repeat_work", "repeat_wall") else "activity"
        field = name + "_task_seconds" if name in ("queue", "integration_wait") else name
        observed, tolerance = row["observed"], row["tolerance"]
        step = 1 if name == "executed" else min(.000001, (observed - tolerance) / 2)
        low, high = observed - tolerance - step, observed + tolerance + step
        for value in (low, high):
            changed = {**report, section: {**report[section], field: value}}
            try:
                measure(retained, changed)
            except ValueError as exc:
                if str(exc) != "Missing or invalid scale evidence for " + name:
                    raise
            else:
                raise AssertionError("mutation survived " + name)
        row.update(corrupted=low, corrupted_high=high, rejected=True)
    return comparisons


def scale(full):
    graph, pairs = (graph_full(), 4) if full else (SMALL, 2)
    with project(graph, pairs) as (p, args, digest):
        script = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
                  "from tools.validation_scale import observe; sys.exit(observe())")
        start = time.time()
        result = subprocess.run([sys.executable, "-IB", "-c", script, ROOT, *args],
                                cwd=p.root, stdout=subprocess.PIPE, timeout=1200 if full else 120)
        wall = time.time() - start
        require(result.returncode == 0, f"disposable run (exit {result.returncode})")
        report = json.loads(p.cli("report", "--json"))
        data = evidence(p, graph, pairs, digest, wall)
        data["comparisons"] = controls(data, report)
        del data["observations"]
        for field, row in data["driver_estimates"].items():
            row["reported"] = report["activity"][field]
    if full:
        from tools.validation_scenarios import scenarios
        data.update(scenarios=scenarios(), **comparison())
    validate(data, full)
    return data


if __name__ == "__main__":
    mode, = sys.argv[1:]
    require(mode in ("--smoke", "--full"), "mode")
    print(json.dumps(scale(mode == "--full"), allow_nan=False))
