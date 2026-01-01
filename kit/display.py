"""Plain-language views of approved inputs. Keep receipts in coordinator JSON."""
from shlex import join

from . import plan


def finding(record):
    message = record.get("finding", "")
    if record.get("failure_kind") == "readiness":
        # Status supplies the next action. The full log location stays in JSON.
        return message.partition(" Resume with milestone resume. Log:")[0]
    return message


def describe(value):
    if isinstance(value, dict):
        return ", ".join(f"{key}={describe(item)}" for key, item in value.items()) or "none"
    if isinstance(value, list):
        return join(value) or "none"
    return "none" if value is None else str(value)


def goals(outcome):
    yield f"Approved goal: {outcome['approved_goal']}"
    yield f"Proposed goal: {outcome['proposed_goal']}"
    for key, paths in outcome["prerequisites"].items():
        yield f"Prerequisite {key}: {join(paths)}"
    for key, link in outcome["commitments"].items():
        yield f"Commitment {key}: {link['approved']}"
        for task, goal in link["tasks"].items():
            yield f"  Task {task}: {goal}"
        for check, command in link["acceptance"].items():
            yield f"  Acceptance {check}: {join(command)}"
    yield "Coverage: " + outcome["coverage"]


def preparation(ready):
    if not ready:
        yield "Readiness: no probe declared."
        return
    yield "Probe before coding and in fresh checkouts: " + join(ready["probe"])
    if "setup" in ready:
        yield "On failure, set up once and probe again: " + join(ready["setup"])
        if ready.get("retry_setup"):
            yield ("retry_setup authorizes one retry per checkout preparation for idempotent, local, "
                   "nonbillable setup. On exit 75, probe again, retry only if unready and reprobe on success.")
        elif "retry_setup" in ready:
            yield "retry_setup is disabled."
    yield "Bound inputs: " + join(ready["inputs"])
    yield "Remedy: " + ready["remedy"]
    yield plan.READINESS_NOTICE


def preview(data):
    spec = data["milestone"]
    yield f"Foreman · {spec['id']} at {data['base']}"
    yield from goals(spec["outcome"])
    yield "Protected files: " + describe(spec["protected"])
    for task in spec["tasks"]:
        yield f"{task['id']}  {task['goal']} · owns {join(task['owns'])} · checks {join(task['checks'])}" + (
            " · after " + join(task["after"]) if task["after"] else ""
        ) + (" · context " + join(task["context"]) if task["context"] else "")
    for key, command in spec["checks"].items():
        yield f"Check {key}: {join(command)}"
    yield "Final acceptance: " + join(spec["acceptance"])
    yield "Execution: " + describe(spec["execution"])
    yield "Run options: " + describe(data["options"])
    yield from preparation(spec.get("readiness"))


def revision(changes):
    for group in ("tasks", "commands", "coverage", "prerequisites"):
        for key, delta in changes[group].items():
            yield f"{group} {key}: {describe(delta['old'])} → {describe(delta['new'])}"
    for key in ("goal", "acceptance", "execution"):
        delta = changes[key]
        if delta["old"] != delta["new"]:
            yield f"{key}: {describe(delta['old'])} → {describe(delta['new'])}"
    for kind, paths in changes["protected"].items():
        if paths:
            yield f"Protected files {kind}: {join(paths)}"
    for key in ("files", "check_files", "context"):
        if changes[key]:
            yield f"{key}: {join(changes[key])}"
    ready = changes.get("readiness", {})
    if ready.get("old") and ready["old"] != ready["new"]:
        yield "Previous readiness: " + describe(ready["old"])
    yield from preparation(ready.get("new"))


def setup_wait(record):
    if record.get("failure_kind") == "readiness":
        if record.get("step") == "bundle":
            return "Rejected bundle awaiting setup before correction. No approved bundle."
        if record.get("step") == "correction":
            return "Saved correction awaiting setup. Edits still required."
        return "Waiting for setup."
    return ""
