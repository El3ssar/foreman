"""Public observations are constructed from allowlisted fields only."""
import json
import re

from . import engine as e, handoff, plan, replan, waiting

ROLES = {
    "research": "Inspect scoped evidence read-only. Report options, constraints and uncertainty.",
    "planning": ("Prepare only designated planning inputs within approved scope. "
                 "Separate write rights from independent design review."),
    "coding": ("Route only the exact approved task or scoped repair through the driver "
               "with enforced ownership. Never edit the original checkout."),
    "testing": ("Design controls and run tests only within granted test rights. Preserve "
                "independent gates. Show intended failures and successful controls."),
    "troubleshooting": ("Read-only investigation of listed issues. Inspect relevant private evidence "
                        "locally within granted access. Return diagnosis, evidence, uncertainty, "
                        "safe remedy and escalation boundary. Never mutate, retry, approve or share logs."),
}

STAGES = {"coding", *e.RESUMABLE, "integration", "recheck", "recovery",
          "ancestry", "final checks", "final audit"}
KINDS = {"defect", "infrastructure", "readiness"}


def validate(root, path, state):
    token = path.parent.name
    key = plan._id(state["id"], "milestone")
    if (state["token"] != token or state["ref"] != f"refs/heads/codex/milestone-{key}-{token}"
            or state["phase"] not in ("initializing", "running", "auditing", "paused",
                                      "blocked", "ready", "abandoned")):
        raise ValueError
    if state.get("design_context"):
        replan._validate_identity(state, token)
    if "scheduler_attempt" in state:
        attempt = state["scheduler_attempt"]
        if (not re.fullmatch("[a-f0-9]{32}", attempt)
                or state["scheduler_events"][-1]["attempt"] != attempt):
            raise ValueError
    for sha in (state["base"], state["tip"], state.get("pending", {}).get("tip", state["tip"])):
        if not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", sha):
            raise ValueError
    spec = handoff.recorded_input(root, state)
    if spec["id"] != key:
        raise ValueError
    known = {task["id"] for task in spec["tasks"]}
    for task in state.get("prior_repairs", []) + ([state["repair"]] if "repair" in state else []):
        if not re.fullmatch("repair-[a-f0-9]{8}", task["id"]):
            raise ValueError
        known.add(task["id"])
    for name, result in state["tasks"].items():
        if (plan._id(name, "task") not in known or name == token
                or re.fullmatch(r"[a-fA-F0-9]{32,64}", name)
                or result["status"] not in ("running", "retry", "reviewed", "recheck",
                                           "blocked", "integrated")):
            raise ValueError
    audit = "@audit" if "audit" in state["tasks"] else "audit"
    for name, question in state.get("questions", {}).items():
        if (name not in state["tasks"] and name != audit
                or question["role"] not in ("coder", "reviewer")
                or not isinstance(question["message"], str)):
            raise ValueError
    if "pending" in state:
        pending = state["pending"]
        if not pending["tip"] or state["tasks"][pending["task"]]["status"] != "reviewed":
            raise ValueError


def issues(state):
    result = {}
    for key in waiting.failures(state):
        task = state["tasks"][key]
        stage = task.get("step")
        kind = task.get("failure_kind")
        # Integration can require restarting at coding. Report where it failed.
        for event in reversed(state.get("scheduler_events", [])):
            if event.get("task") == key and event["event"] == "failure":
                stage = event.get("stage", stage)
                break
        result[key] = dict(stage=stage if stage in STAGES else "unknown",
                           category=kind if kind in KINDS else "unknown")
    if (state.get("failed_step") and state.get("failure_kind") != "question"
            and (state.get("finding") or state.get("failure_kind"))):
        stage = state["failed_step"]
        if stage not in ("final checks", "final audit"):
            raise ValueError
        kind = state.get("failure_kind")
        result[stage] = dict(stage=stage, category=kind if kind in KINDS else "unknown")
    return result


def disposition(root, path, state, active, failures):
    if state["phase"] == "abandoned":
        return "abandoned"
    if active:
        if state.get("questions"):
            return "held"
        return "blocked" if failures else "active"
    try:
        if state["phase"] == "ready":
            # Use the same complete audit, coverage and ancestry proof as status.
            if not handoff.delivery(root, path, state, state["tip"]):
                return "stale"
            handoff.history(root, path.parent.parent, path, state)
            if state["phase"] == "landed":
                return "landed"
        if state["phase"] == "initializing" and not e.git(
                root, "for-each-ref", "--format=%(refname)", state["ref"]):
            e.validate_inputs(root, state)
        elif e.validate(root, state) not in (state["tip"], state.get("pending", {}).get("tip")):
            return "stale"
        e.git(root, "--no-replace-objects", "merge-base", "--is-ancestor", state["base"], state["tip"])
    except (OSError, RuntimeError):
        return "stale"
    if state.get("questions"):
        return "held"
    if failures:
        return "blocked"
    if state["phase"] == "ready":
        return "pending owner review"
    if state["phase"] == "paused":
        return "paused"
    return "interrupted"


def advice(outcome, state, active, uncertain):
    if active:
        return ("Owner decision required. " if state.get("questions") else "") + (
            "Await driver exit with milestone wait --exit before any mutation, then reconcile.")
    if outcome == "empty":
        return "Reconcile planning and assignments. Require independent design review and exact owner approval."
    if outcome == "abandoned":
        return "Preserve evidence. Require fresh review and owner approval for new work."
    if outcome == "landed":
        return "Confirm delivery with the owner. Never resume landed work."
    if outcome == "stale":
        return "Preserve any owner holds. Delegate read-only investigation of divergence before action."
    if outcome == "pending owner review":
        return "Request owner review of the audited candidate before proceeding. Publication is separate."
    guard = ("Driver or child activity uncertain. Confirm all exits and authority first. "
             if uncertain else "Confirm driver and child exit and reconcile approval first. ")
    if not state.get("design_context"):
        guard += "Confirm the original approved driver or seek a fresh reviewed plan. "
        if outcome != "held":
            return guard + "Preserve owner holds."
    if outcome == "held":
        key = next(iter(state["questions"]))
        return (guard + f"Owner decision required for {key}. Only an authorized delegate may record "
                f'an in-scope reply with milestone resume --answer {key} "TEXT". '
                "Only an authorized in-scope answer to the final open question continues work without overriding prior decisions or other holds.")
    if outcome == "blocked":
        if state.get("rejected") == state["tip"]:
            return guard + "Audit rejected. Delegate diagnosis and require an approved scoped repair."
        return guard + "Delegate read-only troubleshooting before any authorized recovery."
    return guard + "Delegate recovery of retained work through the approved driver only if authorized."


def view(root, directory, path, state, active, uncertain):
    if path:
        validate(root, path, state)
    else:
        state = dict(tasks={})
    failures = issues(state)
    outcome = disposition(root, path, state, active, failures) if path else "empty"
    if not active and (any(directory.glob("child-*")) or any(directory.glob("launch-*"))):
        uncertain = True
    uncertain = uncertain or bool(path and not state.get("design_context"))
    retained = {}
    for key, task in state["tasks"].items():
        retained[key] = task["status"]
        if not active and task["status"] == "running":
            retained[key] = "last recorded running"
        if task.get("draft"):
            retained[key] += " (untrusted draft)"
        elif task.get("evidence"):
            retained[key] += " (checkpoint)"
    history = handoff.dispositions(directory, path, state, root) if path else []
    action = advice(outcome, state, active, uncertain)
    if uncertain and not active and outcome in ("pending owner review", "landed", "abandoned", "stale"):
        action = "Confirm driver and child exit first. " + action
    return dict(outcome=outcome, driver_active=active, uncertain=uncertain,
                pending_integration="pending" in state, questions=list(state.get("questions", {})),
                failures=list(failures), failure_details=failures, retained=retained,
                prior_runs=[item["disposition"] for item in history],
                next_action=action)


def show(data, role, raw):
    if role:
        context = data["outcome"]
        if role == "troubleshooting":
            for key, issue in data["failure_details"].items():
                context += f' · {key} ({issue["stage"]}, {issue["category"]})'
            for key in data["questions"]:
                context += f" · owner hold {key}"
            if data["pending_integration"]:
                context += " · integration pending"
            for key, retained in data["retained"].items():
                context += f" · {key} {retained}"
        brief = (context + ". " + ROLES[role] + " This grants no permission. "
                 "Require a named owner, goal, scope, permitted actions, evidence and stopping point. "
                 "Reconcile assignments first. Return sanitized findings and one recommendation.")
        data.update(role=role, brief=brief)
    if raw:
        print(json.dumps(data))
        return
    live = "active" if data["driver_active"] else "uncertain" if data["uncertain"] else "inactive"
    print("Foreman ·", data["outcome"], "· driver", live)
    if data["uncertain"]:
        print("Activity uncertain. Confirm driver and child exit.")
    if data["pending_integration"]:
        print("Integration pending.")
    for key in data["questions"]:
        print("Owner question", key)
    for key, issue in data["failure_details"].items():
        print("Failure", key, issue["stage"], issue["category"])
    for key, detail in data["retained"].items():
        print("Retained", key, detail)
    for disposition in data["prior_runs"]:
        print("Prior run", disposition)
    if role:
        print(role, "·", brief)
    print("Next:", data["next_action"])
