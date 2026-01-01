"""CLI for the local coordinator."""

import argparse
import fcntl
import json
import os
import re
import time
from pathlib import Path
import sys
from . import delegation, waiting, design, display, engine as e, handoff, plan, replan, report, stages, runner


BOUNDARIES = (
    "Providers can receive repository contents and owner replies. Calls may incur charges "
    "of unknown cost. Work stays on a local candidate. Only the owner decides publication."
)

SCOPE = (
    "Compare the work and evidence with the approved goal. Return material scope changes "
    "to map approval and order or commitment changes to roadmap approval."
)

REVIEW = (
    "Resolve missing prerequisite evidence, uncovered commitments and unassigned tasks. "
    "Review [readiness] probe, optional setup, retry_setup, bound inputs and remedy without execution. "
    "Changed commands or inputs need fresh approval. "
)

HELP = {
    "wait": ("Observe the current driver in the original checkout. Block until an owner hold, "
             "task failure or exit. Reconcile again after exit. Never start a second driver."),
    "delegate": ("Read-only assignment template. Supply the actual question and authority separately. "
                 "No provider is called and no action authorized."),
    "map": "Review .milestone/capabilities.toml [areas]. Record explicit scope approval with milestone approve map TOKEN.",
    "roadmap": "Define [[milestones]] with id, goal, areas and optional after and commitments (ID to wording) in .milestone/roadmap.toml. Obtain separate ordering approval before milestone approve roadmap TOKEN.",
    "interview": (
        "Reuse plan and task decisions. In .milestone/plan.toml define id, goal, acceptance, "
        "protected, [checks] command arrays and [[tasks]] with id, goal, checks, exact owns paths and optional "
        "after and context. List protected evidence by direct prerequisite ID in [prerequisites]. "
        "Link tasks and acceptance IDs in [coverage.ID] for each commitment. "
        "Commit the plan and tests before preview."
    ),
    "status": (
        "Start here in the original checkout, even before a run. Read task context. "
        "Save planning decisions in the plan or referenced task notes. "
        "Use --json privately for branch, scheduler_events, logs and receipts. Landed means an audited tip "
        "is in this branch history. It grants no approval and does not verify later work."
    ),
    "preview": REVIEW + (
        "Use a clean planning base. In [execution], "
        f"parallel limits concurrent checks (1–{plan.MAX_PARALLEL}, default 1). "
        "independent and reusable list check IDs. Optional weights reserve parallel units for independent checks. Optional sources project independent reusable checks onto exact files and exclude readiness. Reuse requires matching evidence. " + BOUNDARIES
    ),
    "run": "Fill free pairs in eligibility order while a single writer checks combinations. Probe before coding and in fresh checkouts. Match the approved preview options and token. A changed base needs fresh approval. " + BOUNDARIES,
    "resume": "Wait for driver exit. After the readiness remedy, resume the interrupted step without spending a correction round. Use each open question’s status ID once. Only an owner-authorized in-scope answer to the final open question continues work. Never overwrite a decision or bypass a hold. For plan changes use milestone replan. " + BOUNDARIES,
    "replan": REVIEW + (
        "Pause and wait for driver exit. Commit planning inputs only on a separate branch "
        "from the recorded base. Keep map, roadmap, milestone ID and providers fixed. "
        "Reuse answers. Resolve questions in the plan with --reason question:ID TEXT. For removed "
        "integrated tasks use cleanup TASK JUSTIFICATION | verify METHOD or retain "
        "JUSTIFICATION | verify METHOD. Verify retention manually. After explicit "
        "revision and continuation approval repeat all options with --approve TOKEN, "
        "then resume. " + BOUNDARIES
    ),
    "verify": BOUNDARIES,
    "repair": BOUNDARIES,
}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if sys.argv[1:2] in (["wait"], ["delegate"]):
            message = "Invalid observation arguments. See milestone wait --help or milestone delegate --help."
        super().error(message)


def cli():
    p = Parser(
        prog="milestone", description="Foreman · local milestones with owner approval and independent audit"
    )
    version = Path(__file__).with_name("VERSION").read_text(encoding="ascii").strip()
    p.add_argument("--version", action="version", version=f"Foreman {version}")
    sub = p.add_subparsers(dest="command", required=True)
    for name, description in {
        "init": "Create only the capability map",
        "map": "Review capabilities",
        "roadmap": "Review milestone dependencies after map approval",
        "approve": "Record an explicit owner decision on the displayed draft",
        "interview": "Open Q&A for one milestone after roadmap approval",
        "preview": "Review goal coverage and readiness without running commands",
        "replan": "Preview or approve a committed revision of the active milestone",
        "run": "Run approved work to a candidate branch",
        "status": "Show progress, coverage, readiness and one next action",
        "wait": "Block for a decision or driver exit without polling",
        "delegate": "Prepare a scoped native assignment without dispatch",
        "report": "Summarize observed performance and the next safe action",
        "pause": "Stop new admissions and drain active work, including publication unless held",
        "abandon": "Record explicit owner abandonment of a settled run, preserving refs and evidence",
        "resume": "Retry blocked work and continue",
        "verify": "Rerun all checks and the independent final audit",
        "repair": "Assign a final audit finding to a new pair",
    }.items():
        s = sub.add_parser(name, help=description, description=description, epilog=HELP.get(name))
        if name in ("wait", "delegate"):
            s.allow_abbrev = False
            s.add_argument("--json", action="store_true", help="Show a sanitized observation")
        if name == "wait":
            s.add_argument("--exit", action="store_true", help="Wait through holds until driver release")
        if name == "delegate":
            s.add_argument("role", choices=tuple(delegation.ROLES))
        if name == "approve":
            s.add_argument("stage", choices=("map", "roadmap"))
            s.add_argument("token")
        if name == "interview":
            s.add_argument("id")
        if name in ("preview", "run"):
            s.add_argument("--coder", default="codex")
            s.add_argument("--reviewer", default="claude")
            s.add_argument("--pairs", type=int, default=1)
            s.add_argument("--rounds", type=int, default=3)
            s.add_argument(
                "--timeout",
                type=int,
                help="Explicit worker limit in seconds (default unlimited). Also limits checks unless overridden",
            )
            s.add_argument("--check-timeout", type=int,
                           help="Seconds per check (default 900 or explicit --timeout)")
        if name == "repair":
            s.add_argument("--owns", required=True, action="append", metavar="PATH",
                           help="Exact approved repair file (repeatable)")
        if name in ("preview", "replan"):
            group = s.add_mutually_exclusive_group()
            group.add_argument("--review-design", action="store_true",
                               help="Request independent read-only review before owner approval")
        if name == "replan":
            group.add_argument("--approve", metavar="TOKEN")
            s.add_argument("--check-file", action="append", default=[], metavar="PATH",
                           help="Identify a changed check file (repeatable)")
            s.add_argument("--recheck", action="append", nargs=2, default=[],
                           metavar=("TASK", "REASON"), help="Add a conservative recheck")
            s.add_argument("--reason", action="append", nargs=2, default=[],
                           metavar=("KEY", "TEXT"), help="Explain a change using a preview key")
        if name in ("preview", "status", "replan"):
            s.add_argument("--json", action="store_true", help="Private coordinator data including approval receipts")
        if name == "report":
            s.add_argument("--json", action="store_true", help="Aggregate measurements and guidance")
        if name == "abandon":
            s.add_argument("--token", required=True, help="Run selected explicitly by its owner")
        if name == "resume":
            s.add_argument("--answer", nargs=2, metavar=("TASK", "CLARIFICATION"),
                           help="Save one owner-authorized in-scope reply for an open ID from milestone status. Only answering the final open question continues work.")
        if name == "run":
            s.add_argument("--approve", required=True, metavar="TOKEN")
        if name in ("status", "report", "resume", "pause", "verify", "repair"):
            s.add_argument("--token", help="Select a previous run")
    return p.parse_args()


def next_action(state):
    if state.get("active"):
        return "Wait for active operations to finish."
    if state["phase"] == "stale" and state.get("questions"):
        return "Resolve the owner hold and checkout divergence before continuing."
    if state["phase"] == "stale":
        return "Inspect the divergence before continuing."
    if state.get("questions"):
        return e.hold_action(state)
    if state["phase"] == "ready":
        if not all(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", state[k]) for k in ("base", "tip")):
            return "Inspect the audited checkpoint before owner review."
        return f"Request owner review of git diff {state['base']} {state['tip']} locally."
    if state.get("rejected") == state["tip"] and state.get("finding"):
        return "Use milestone repair --owns PATH to address the audit finding."
    if state["phase"] == "blocked":
        kinds = {t.get("failure_kind") for t in state["tasks"].values() if t["status"] == "blocked"}
        kinds.add(state.get("failure_kind"))
        if "readiness" in kinds:
            return "After the remedy, use milestone resume to retry this step without spending a correction round."
        if "infrastructure" in kinds:
            return "Resolve the execution failure before retrying with milestone resume."
        if "defect" in kinds:
            return "Review the failing checks or findings before retrying with milestone resume."
        return "Inspect the failure before retrying with milestone resume."
    if state["phase"] in ("running", "initializing", "auditing", "paused"):
        return handoff.RESUME_ACTION
    return "Inspect milestone status before continuing."


def status(root, path, raw, compact=False):
    directory = path.parent.parent
    state = json.loads(path.read_text())
    e.clear_initial_handoff(state)
    for field in ("active", "design_review", "landed", "verification", "reason"):
        state.pop(field, None)
    if state["phase"] == "landed" or (state["phase"] == "ready" and not handoff.passed(state)):
        state.update(phase="stale", reason="Expected a ready checkpoint with independent audit evidence.")
    delivered = set()
    landed = handoff.history(root, directory, path, state, delivered)
    retained = handoff.dispositions(directory, path, state, root, delivered)
    if retained:
        state["retained_runs"] = retained
    if state["phase"] not in ("landed", "abandoned"):
        try:
            if state["phase"] == "initializing" and not e.git(
                    root, "for-each-ref", "--format=%(refname)", state["ref"]):
                e.validate_inputs(root, state)
                actual = state["base"]
            else:
                actual = e.validate(root, state)
            if actual != state["tip"] and actual != state.get("pending", {}).get("tip"):
                raise e.Stop("Branch tip differs from recorded tip")
        except (RuntimeError, OSError) as exc:
            state.update(phase="stale", reason=str(exc))
            if state["disposition"] == "pending owner review":
                try:
                    if e.git(root, "rev-parse", state["ref"]) != state["tip"]:
                        state["disposition"] = "pending work"
                except e.Stop:
                    state["disposition"] = "pending work"
    active = []
    markers = (marker for pattern in ("*/.active*.json", "*/*/.active*.json", "*/*/checks/.active*.json")
               for marker in path.parent.glob(pattern))
    for marker in markers:
        try:
            with marker.open() as stream:
                try:
                    fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    item = json.load(stream)
                    if not isinstance(item["step"], str) or not isinstance(item["folder"], str):
                        continue
                    item["elapsed"] = max(0, int(time.time() - item["started"]))
                else:
                    continue  # Unlocked marker from an interrupted coordinator.
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
        active.append(item)
    current = not (directory / "active.json").exists() or path == e.load_state(directory)
    # Only operation markers establish activity. Even a shared probe of
    # the coordinator lock can prevent a concurrent command from starting.
    if active:
        state["active"] = active
    lines, action = handoff.describe(root, directory, state, landed)
    if state["phase"] == "abandoned":
        action = "Keep the evidence and obtain fresh design and owner approval for new work."
    elif state["disposition"] == "pending owner review" and state["phase"] == "stale":
        action = "Inspect the divergence and request owner review of the audited candidate."
    elif not current:
        action = "Inspect milestone status without --token for the active run."
    elif state["phase"] != "landed" and not state.get("design_context"):
        action = design.UNREVIEWED
    elif active or (state["phase"] != "landed" and not state.get("design_review")):
        action = next_action(state)
    if compact:
        return report.show(path, state, action, raw)
    summary = runner.report(path.parent)
    try:
        stats = report.measure(state, path)
    except Exception:
        stats = {}
    # A newly approved revision must still match its activation snapshot exactly.
    if (summary["checks"] or summary["live_seconds"] or state.get("scheduler_events")
            or stats.get("possible_interruption") or active or stats.get("estimates")):
        summary.update(live_seconds=stats.get("live"), recovery_gap_seconds=stats.get("gap"),
                       incomplete=stats.get("incomplete", True))
        for key in ("interruptions", "confirmed_interruptions", "possible_interruption", "estimates"):
            if key in stats:
                summary[key] = stats[key]
        state["verification"] = summary
    if raw:
        state["next_action"] = action
        state.setdefault("scheduler_events", [])
        if landed:
            state["landed"] = landed
        print(json.dumps(state, indent=2))
    else:
        print("Foreman ·", state["id"], state["phase"], state["tip"][:10])
        print(report.hint(path, stats))
        if state.get("disposition") == "pending work":
            label = report.outcome_label(handoff.outcome(state))
            if stats.get("possible_interruption"):
                label += " · " + report.interruption_label(stats)
            print("Current outcome ·", label)
        for line in lines:
            print(line)
        if state["phase"] == "landed":
            print("Next:", action)
            return 0
        receipt = state.get("revision", state)
        outcome = receipt.get("outcome")
        if outcome:
            print("Approved goal:", outcome["approved_goal"])
            print("Coverage:", outcome["coverage"])
            ready = (receipt["changes"].get("readiness", {}).get("new")
                     if "revision" in state else state.get("readiness"))
            print("Readiness:", "probe and optional setup" if ready and "setup" in ready
                  else "probe only" if ready else "no probe declared")
        else:
            print("Coverage and readiness unverified for this checkpoint.")
        print(f"Checks {summary['executed']} executed, {summary['reused']} reused")
        if state.get("pending"):
            print("Integration pending. Resume will check the recorded publication.")
        for item in active:
            print(item["step"], item["elapsed"], "seconds elapsed")
        for key, question in state.get("questions", {}).items():
            print("Owner question", key, question["role"], question["message"])
        for k, r in state["tasks"].items():
            if k not in state.get("questions", {}):
                print(k, r["status"], r.get("failure_kind", ""), display.setup_wait(r), display.finding(r))
            if r.get("draft"):
                for draft in (r["draft"], *r.get("earlier_drafts", [])):
                    print("Untrusted draft", draft)
        audit = state.get("audit")
        detail = state.get("reason") or display.finding(state)
        if not detail and isinstance(audit, dict):
            detail = audit.get("message")
        if detail and (state.get("reason") or not state.get("questions")):
            print(detail)
        print("Next:", action)
    return 0


def design_action(data):
    result = data["design_review"]
    if result:
        print("Independent design review", result["verdict"], result["message"])
    print("Next:", data["next_action"])


def main():
    a = cli()
    observing = a.command in ("wait", "delegate")
    if observing or a.command == "report":
        # Avoid even an optional Git index refresh during checkout validation.
        os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        root = Path(e.git(Path.cwd(), "rev-parse", "--show-toplevel"))
        if observing:
            data = waiting.observe(root, e.common(root), wait=a.command == "wait",
                                   exit_only=getattr(a, "exit", False))
            delegation.show(data, getattr(a, "role", None), a.json)
            return 0
        if a.command == "init":
            plan.init(root)
            print(
                "Edit .milestone/capabilities.toml only. Review with milestone map."
            )
            return 0
        if a.command in ("status", "pause", "report"):
            directory = e.common(root)
            try:
                path = e.load_state(directory, a.token)
            except FileNotFoundError:
                if a.command == "pause" or a.token is not None:
                    raise
                state = {"phase": "empty"}
                landed = handoff.history(root, directory, None, state)
                lines, action = handoff.describe(root, directory, state, landed)
                if a.command == "report":
                    return report.show(None, state, action, a.json)
                message = "\n".join(["No active milestone.", *lines, "Next: " + action])
                if a.json:
                    print(json.dumps(dict(state, message=message, landed=landed, next_action=action)))
                else:
                    print("Performance unavailable · See milestone report.")
                    print(message)
                return 0
            if a.command in ("status", "report"):
                return status(root, path, a.json, compact=a.command == "report")
            (path.parent / "pause").touch()
            print("Pause requested. Wait for active work to drain.")
            return 0
        with e.lock(root) as directory:
            if a.command == "abandon":
                handoff.abandon(root, directory, a.token)
                return 0
            if a.command == "replan":
                def revision():
                    return replan.proposal(root, directory, a)

                data = design.preview(root, directory, revision, a.review_design)
                if a.approve is not None:
                    state = replan.apply(root, directory, data, a.approve)
                    print(json.dumps(state, indent=2) if a.json else
                          "Revision prepared. Next: use milestone resume to continue.")
                else:
                    if a.json:
                        print(json.dumps(data, indent=2))
                    else:
                        print(replan.summary(data), SCOPE, BOUNDARIES, sep="\n")
                        design_action(data)
                return 0
            if a.command in ("map", "roadmap", "approve", "interview"):
                stages.stage(root, directory, a)
                return 0
            fresh = a.command in ("preview", "run")
            if fresh:
                row = stages.stage(root, directory, a)
            else:
                path = e.load_state(directory, a.token)
                replan.ensure_current(root, directory, path)
                row, _ = stages.applicable(root, directory, json.loads(path.read_text())["id"])
            spec = plan.load(root)
            spec["outcome"] = plan.outcome(spec, row)
            if fresh:
                options = {
                    k: getattr(a, k)
                    for k in ("pairs", "rounds", "timeout", "coder", "reviewer")
                }
                options["check_timeout"] = a.check_timeout if a.check_timeout is not None else (a.timeout or 900)
                if (min(a.pairs, a.rounds, options["check_timeout"]) < 1 or a.pairs > 16
                        or (a.timeout is not None and a.timeout < 1)):
                    raise e.Stop("Use 1–16 pairs and positive rounds and timeout.")
                for provider in [a.coder, a.reviewer]:
                    if (
                        provider not in ("codex", "claude")
                        and not Path(provider).is_absolute()
                    ):
                        raise e.Stop(
                            "Provide codex, claude or an absolute executable path."
                        )
                if a.command == "preview":
                    data = design.preview(root, directory, lambda: design.fresh(root, directory, options),
                                          a.review_design)
                    if a.json:
                        print(json.dumps(data, indent=2))
                    else:
                        print(*display.preview(data), SCOPE, BOUNDARIES, sep="\n")
                        design_action(data)
                    return 0
                path = e.start(root, directory, spec, options, a.approve)
            try:
                result = e.drive(
                    root,
                    path,
                    spec,
                    retry=a.command == "resume",
                    verify=a.command == "verify",
                    repair=getattr(a, "owns", False),
                    answer=getattr(a, "answer", None),
                )
            finally:
                print(report.hint(path))
            if result:
                print("Next:", next_action(json.loads(path.read_text())), file=sys.stderr)
            return result
    except Exception as exc:
        if observing:
            print("Observation unavailable. Confirm driver exit and inspect checkpoint integrity privately.",
                  file=sys.stderr)
            return 2
        if a.command == "report":
            action = "Inspect milestone status before continuing."
            if a.json:
                print(json.dumps(dict(outcome="unavailable", activity={}, checks={}, next_action=action)))
            else:
                print("Report unavailable.\nNext:", action)
            return 2
        if not isinstance(exc, (OSError, ValueError, RuntimeError)):
            raise
        print("milestone:", exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Inspect milestone status before resuming.", file=sys.stderr)
        return 130
