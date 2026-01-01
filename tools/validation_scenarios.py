"""Signal-driven disposable recovery and interactive lead checkpoints."""
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_scheduler_edges import SchedulerEdges
from tools.validation_gate import require

ANSWER = "Keep the initial value CANARY-6754"
GRAPH = {"seed": [], "fast": [], "ask": ["seed"], "broken": ["seed"],
         "join": ["fast", "ask", "broken"]}

CODER = """
if name == 'ask':
    if not (home/'answered').exists():
        wait(lambda: (home/'checking').exists() and (home/'breaking').exists())
        verdict = 'blocked'
    elif 'CANARY-6754' not in prompt:
        sys.exit(8)
if name == 'broken' and not (home/'fixed').exists():
    (home/'breaking').touch()
    if not (home/'answered').exists():
        wait(lambda: 'ask' in state().get('questions',{}))
    sys.exit(7)
"""

CHECK = """
import os
if name == 'fast' and not (home/'release').exists():
    (home/'live').write_text(str(os.getpid()))
    wait(lambda: (home/'release').exists())
    (home/'exiting').touch()
if name == 'seed':
    wait(lambda: (home/'live').exists())
if name == 'fast' and not (home/'answered').exists() and any(
        r['event']=='integrating' and r.get('task')=='fast' for r in state()['scheduler_events']):
    (home/'checking').touch()
    wait(lambda: 'ask' in state().get('questions',{}))
    (home/'drained').touch()
"""


@contextmanager
def fixture():
    case = SchedulerEdges()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def inspect(p, outcome, *options):
    state = json.loads(p.cli("status", *options, "--json"))
    human = p.cli("report", *options)
    raw = p.cli("report", *options, "--json")
    report = json.loads(raw)
    require(report["outcome"] == outcome and report["next_action"] == state["next_action"]
            and "Next: " + state["next_action"] in human and outcome in human
            and len(human.splitlines()) <= 12, "handoff action " + outcome)
    for secret in (str(p.root.parent), "CANARY-6754", "Use the corrected value",
                   "coder exited 7", state.get("token")):
        require(not secret or secret not in human + raw, "report privacy")
    tasks = state.get("tasks", {})
    for label in ("integrated", "reviewed", "blocked"):
        require(report[label] == sum(t["status"] == label for t in tasks.values()), label)
    require(report["pending_integration"] == bool(state.get("pending")) and
            report["open_questions"] == len(state.get("questions", {})), "pending evidence")
    if "verification" in state:
        require(report["checks"]["executed"] == state["verification"]["executed"], "check count")
    return state, report["activity"]


def evidence(p, size, outcome, state, assertions):
    """Cumulative script observations at a verified report checkpoint."""
    calls = p.log.read_text().splitlines()
    checks = [line.removeprefix("check ") for line in calls if line.startswith("check ")]
    require(checks and len(state.get("tasks", {})) <= size, "scenario observations")
    return dict(verified=True, report_checked=True, tasks=size, outcome=outcome,
                assertions=assertions, checks_seen=checks,
                integrated=sum(t["status"] == "integrated" for t in state["tasks"].values()))


def checkpoint(p):
    print(p.root, flush=True)
    if input("Type continue after read-only inspection. ") != "continue":
        raise RuntimeError("Handoff stopped")


def recovery(interactive=False):
    with fixture() as case:
        p, home = case.p, case.home
        args = case.fixture.prepare(GRAPH, pairs=3, coder=CODER, check=CHECK,
                                    readiness='[execution]\nparallel=2\nindependent=["seed","fast"]')
        inspect(p, "empty")
        try:
            case.crash(*args)
            before = p.log.read_bytes()
            p.cli("resume", ok=False)
            require(before == p.log.read_bytes(), "live sibling barrier")
        finally:
            (home/"release").touch()
        case.wait(lambda: (home/"exiting").exists())
        pid = (home/"live").read_text()
        case.wait(lambda: subprocess.run(["ps", "-p", pid, "-o", "stat="], text=True,
                                         capture_output=True, timeout=5).stdout.strip()[:1] in ("", "Z"))
        killed, activity = inspect(p, "interrupted")
        pending = killed["pending"]
        require(pending["task"] == "seed" and activity["incomplete"] and
                p.git("rev-parse", killed["ref"]) == p.base == killed["tip"] and
                p.git("show", pending["tip"] + ":seed") == "initial", "pending kill")
        rows = {"pending_kill": evidence(p, len(GRAPH), "interrupted", killed,
                                         ["live sibling barrier", "pending seed", "unchanged ref"])}
        if interactive:
            checkpoint(p)
        p.cli("resume", ok=False)
        held, activity = inspect(p, "held")
        require(activity["interruptions"] == activity["holds"] == 1 and
                list(held["questions"]) == ["ask"] and "--answer ask" in held["next_action"]
                and (home/"drained").exists() and held["tasks"]["fast"]["status"] == "reviewed"
                and "coder exited 7" in held["tasks"]["broken"]["finding"]
                and p.git("rev-parse", held["ref"]) == held["tip"] == pending["tip"]
                and "join" not in held["tasks"], "failure during hold")
        rows["overlapping_failure"] = evidence(p, len(GRAPH), "held", held,
            ["coder failure", "integration drained", "join withheld"])
        if interactive:
            checkpoint(p)
        before = p.log.read_bytes()
        p.cli("resume", ok=False)
        refused, _ = inspect(p, "held")
        require(before == p.log.read_bytes() and refused["questions"] == held["questions"]
                and p.git("rev-parse", held["ref"]) == pending["tip"], "unanswered hold")
        rows["hold"] = evidence(p, len(GRAPH), "held", refused,
            ["question retained", "no new calls", "unchanged ref"])
        (home/"answered").touch()
        p.cli("resume", "--answer", "ask", ANSWER, ok=False)
        partial, activity = inspect(p, "blocked")
        require(partial["answers"] == [["ask", ANSWER]] and activity["answers"] == 1
                and partial["tasks"]["broken"]["status"] == "blocked"
                and "join" not in partial["tasks"] and
                all(partial["tasks"][k]["status"] == "integrated" for k in ("seed", "ask", "fast")),
                "partial restart")
        rows["partial_restart"] = evidence(p, len(GRAPH), "blocked", partial,
            ["answer retained", "three integrated", "join withheld"])
        (home/"fixed").touch()
        p.cli("resume")
        ready = case.fixture.ready(GRAPH)
        _, activity = inspect(p, "pending owner review")
        require(ready["answers"] == partial["answers"] and activity["answers"] == 1
                and activity["recoveries"] >= 3 and activity["failures"] >= 2
                and ready["tasks"]["seed"]["integrated"] == pending["tip"], "recovery evidence")
        calls = p.log.read_text().splitlines()
        for key, count in dict(seed=1, fast=1, ask=2, broken=3, join=1).items():
            require(calls.count("coder "+key) == count and calls.count("reviewer "+key) == 1,
                    "retained work")
        require(set(p.git("diff", "--name-only", p.base, ready["tip"]).splitlines()) == GRAPH.keys(),
                "handoff branch")
        rows["resume"] = evidence(p, len(GRAPH), "pending owner review", ready,
            ["exact branch", "retained work", "answer retained", "audit"])
        return rows


def revision():
    with fixture() as case:
        p = case.p
        inspect(p, "empty")
        old = case.pause()
        _, activity = inspect(p, "paused")
        require(activity["pauses"] == 1 and all(old["tasks"][k]["status"] == "reviewed"
                                              for k in ("one", "two")), "drained pause")
        p.git("switch", "-qc", "codex/revise")
        plan = p.root / ".milestone/plan.toml"
        before = 'id = "one"\nafter = ["base"]\ngoal = "Write the file"'
        plan.write_text(plan.read_text().replace(before, before[:-1] + ' carefully"'))
        p.git("commit", "-qam", "Revise plan")
        opts = ["--recheck", "base", "Verify retained work"]
        draft = json.loads(p.cli("replan", *opts, "--json", draft=True))
        require("token" not in draft, "review gate")
        proposal = json.loads(p.cli("replan", *opts, "--review-design", "--json"))
        require(proposal["design_review"]["verdict"] == "pass" and
                proposal["impact"]["one"] == "reopen" and proposal["impact"]["base"] == "recheck",
                "reviewed revision")
        p.cli("replan", *opts, "--approve", proposal["token"])
        prior, _ = inspect(p, "superseded", "--token", old["token"])
        require(prior["scheduler_events"] == old["scheduler_events"], "prior evidence")
        inspect(p, "paused")
        p.cli("resume")
        ready, activity = inspect(p, "pending owner review")
        require(activity["revision"] and ready["scheduler_events"][0]["previous_run"] == old["token"]
                and p.git("rev-parse", old["ref"]) == old["tip"]
                and p.log.read_text().splitlines().count("coder base") == 1
                and ready["audit"]["head"] == ready["tip"] == p.git("rev-parse", ready["ref"])
                and ready["audit"]["verdict"] == "pass", "revision audit")
        for key in ("base", "one", "two", "backlog"):
            require(ready["tasks"][key]["status"] == "integrated" and
                    p.git("show", ready["tip"] + ":" + key) == "initial", "revision contents")

        return evidence(p, 4, "pending owner review", ready,
            ["paused drain", "design review", "supersession", "retained base", "audit"])


def scenarios():
    rows = recovery()
    rows["reviewed_revision"] = revision()
    return rows


if __name__ == "__main__":
    require(sys.argv[1:] == ["--handoff"], "handoff mode")
    recovery(interactive=True)
    print("Final audit, decisions and contents verified.")
