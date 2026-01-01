"""Read-only coordinator context. Delivery never authorizes execution."""
import json
import re
import tomllib

from . import design, engine as e, plan, stages


RESUME_ACTION = "After driver exit, use milestone resume to continue."


def recorded_input(root, state, name="plan"):
    # Older checkpoints predate outcome snapshots. Never borrow today's goal.
    base = state["base"]
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
        raise ValueError("Invalid base")
    return tomllib.loads(e.git(root, "--no-replace-objects", "show",
                              f"{base}:.milestone/{name}.toml"))


def passed(state):
    audit = state.get("audit")
    return (isinstance(audit, dict) and audit.get("verdict") == "pass"
            and audit.get("head") == state["tip"] and state["tip"] != state["base"]
            and not any(state.get(k) for k in ("pending", "questions", "rejected", "failed_step")))


def delivery(root, path, state, head):
    if state.get("phase") != "ready" or not passed(state):
        return None
    tip, base, key = state["tip"], state["base"], state["id"]
    audit = state["audit"]
    token = path.parent.name
    if (not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", tip)
            or not re.fullmatch("[a-f0-9]{16}", token) or state["token"] != token
            or state["ref"] != f"refs/heads/codex/milestone-{key}-{token}"):
        return None
    spec = recorded_input(root, state)
    roadmap = recorded_input(root, state, "roadmap")
    row, = (r for r in roadmap["milestones"] if r["id"] == key)
    tasks = state["tasks"]
    checks = set(spec["acceptance"])
    for task in spec["tasks"]:
        checks.update(task["checks"])
        if task["id"] not in tasks:
            return None
    if (spec["id"] != key or any(t["status"] != "integrated" for t in tasks.values())
            or not isinstance(audit.get("checks"), list)
            or not all(isinstance(name, str) for name in audit["checks"])
            or not checks <= set(audit["checks"])):
        return None
    # A retired branch is harmless. A surviving contradictory ref is not.
    ref = state["ref"]
    refs = e.git(root, "for-each-ref", "--format=%(refname) %(objectname)", ref)
    if refs and refs != f"{ref} {tip}":
        return None
    for earlier, later in ((base, tip), (tip, head)):
        e.git(root, "--no-replace-objects", "merge-base", "--is-ancestor", earlier, later)
    return dict(id=key, goal=spec["goal"], approved_goal=row["goal"],
                commitments=row.get("commitments", {}), tip=tip, checks=audit["checks"],
                answers=state.get("answers", []),
                reasons=state.get("revision", {}).get("reasons", {}))


def history(root, directory, current, state, delivered=None):
    try:
        branch = e.git(root, "symbolic-ref", "-q", "HEAD")
        if not branch.startswith("refs/heads/") or branch.startswith("refs/heads/codex/milestone-"):
            return []
        head = e.head(root)
    except e.Stop:
        return []
    landed = []
    for path in sorted(directory.glob("*/state.json")):
        try:
            run = state if path == current else json.loads(path.read_text())
            item = delivery(root, path, run, head)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
            continue  # Incomplete or inconsistent evidence cannot unlock a successor.
        if item:
            landed.append(item)
            if delivered is not None:
                delivered.add(path)
            if path == current:
                state["phase"] = "landed"
    return landed


def planning(root, directory, state, landed, lines):
    spec = None
    if (root / ".milestone/plan.toml").exists():
        try:
            spec = plan.load(root)
            changed = state.get("plan") and state["plan"] != e.fingerprint(root)
            if state["phase"] == "landed" and not changed:
                spec = None  # This is the delivered plan, not a new proposal.
            else:
                label = "Different plan on disk" if changed else "Current plan"
                lines.append(f"{label}: {spec['id']} · {spec['goal']}")
                for task in spec["tasks"]:
                    context = ", ".join(task["context"])
                    lines.append(f"Task {task['id']}: {task['goal']}" + (f" · {context}" if context else ""))
        except (OSError, ValueError):
            spec = None
            lines.append("Current plan is incomplete or invalid.")
    if state["phase"] not in ("landed", "empty", "abandoned"):
        return None  # The active checkpoint, including any hold, takes priority.
    if not (root / ".milestone/capabilities.toml").exists():
        return "Start planning with milestone init before preview."
    stage = "map"
    try:
        for name, token, _, _, groups, approvals in stages.reviews(root, directory):
            if approvals.get(name) != token:
                return f"Review milestone {name} for explicit owner approval."
            stage = "roadmap"
    except (OSError, RuntimeError, ValueError, AttributeError):
        return f"Complete and review the {stage} draft."
    rows = {r["id"]: r for group in groups for r in group}
    done = {item["id"] for item in landed
            if (row := rows.get(item["id"])) and row["goal"] == item["approved_goal"]
            and row.get("commitments", {}) == item["commitments"]}
    eligible = [k for k, row in rows.items() if k not in done and set(row["after"]) <= done]
    selected = approvals.get("interview")
    if eligible:
        lines.append("Eligible on approved roadmap: " + ", ".join(eligible))
    if selected in eligible:
        row = rows[selected]
        lines.append(f"Selected interview: {selected}" + (
            "" if spec and spec["goal"] == row["goal"] else f" · {row['goal']}"))
        if spec and spec["id"] == selected:
            try:
                plan.outcome(spec, row)
            except ValueError as exc:
                lines.append(str(exc))
                return "Resolve plan links before preview."
            return "Use milestone preview --review-design before requesting explicit run approval."
        return f"Complete the plan for {selected} before preview."
    if len(eligible) == 1:
        return f"Use milestone interview {eligible[0]} to plan the next milestone."
    if eligible:
        return "Ask the owner which eligible milestone to interview."
    return "Review delivered goals with the owner before further planning."


def describe(root, directory, state, landed):
    lines = []
    if state.get("disposition"):
        lines.append("Work status · " + state["disposition"])
    for item in state.get("retained_runs", []):
        lines.append(f"Prior {item['id']} at {item['tip'][:10]} · {item['disposition']}")
    for item in landed:
        lines.append(f"Landed {item['id']} at {item['tip'][:10]} · {item['goal']} · "
                     f"ancestor of HEAD, audit passed ({', '.join(item['checks'])})")
        if item["approved_goal"] != item["goal"]:
            lines.append("Original roadmap goal: " + item["approved_goal"])
    if landed:
        lines.append("Historical delivery alone establishes neither current correctness nor owner approval.")
    decisions = list(landed)
    if state["phase"] not in ("landed", "empty", "abandoned"):
        if not state.get("revision", state).get("outcome"):
            try:
                lines.append("Checkpoint goal: " + recorded_input(root, state)["goal"])
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                lines.append("Checkpoint goal unavailable.")
        decisions.append(dict(id=state["id"], answers=state.get("answers", []),
                              reasons=state.get("revision", {}).get("reasons", {})))
    for item in decisions:
        for key, answer in item["answers"]:
            lines.append(f"Decision {item['id']}/{key}: {answer}")
        for key, reason in item["reasons"].items():
            lines.append(f"Revision {item['id']}/{key}: {reason}")
    action = planning(root, directory, state, landed, lines)
    try:
        last = json.loads((directory / "latest-design.json").read_text())
        if re.fullmatch("[a-f0-9]{64}", last["key"]) and last["base"] == e.head(root):
            result = design.evidence(directory, last["key"])
            if result and result["verdict"] != "pass":
                lines.append(f"Last design finding: {result['message']}")
                if (not state.get("questions") and last.get("command") in ("preview", "replan")
                        and state["phase"] in ("empty", "landed", "paused", "blocked")):
                    action = f"Fix, commit and repeat milestone {last['command']} --review-design."
                    state.update(design_review=result, next_action=action)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass
    return lines, action


def superseded(directory, active):
    """Only an activated revision supersedes its source checkpoint."""
    prior, seen = set(), set()
    cursor = active
    while cursor and cursor not in seen:
        seen.add(cursor)
        try:
            run = json.loads(cursor.read_text())
            if "revision" in run:
                cursor = e.load_state(directory, run["revision"]["old"]["token"])
                prior.add(cursor)
            else:
                cursor = e.load_state(directory, run["previous_active"])
        except (KeyError, TypeError, ValueError, OSError, e.Stop):
            break
    return prior


def dispositions(directory, path, state, root=None, delivered=()):
    """Report retained work independently of checkout drift or branch delivery."""
    active = e.load_state(directory) if (directory / "active.json").exists() else None
    prior = superseded(directory, active)

    def label(source, run):
        if source == path and run["phase"] == "landed":
            return "landed"
        if run["phase"] == "abandoned":
            return "abandoned"
        if source in prior:
            return "superseded"
        if run["phase"] == "ready" and passed(run):
            if root is not None and source != path:
                try:
                    if e.git(root, "rev-parse", "--verify", "--end-of-options", run["ref"]) != run["tip"]:
                        return "stale"
                except e.Stop:
                    return "stale"
            return "pending owner review"
        if source != path:
            if run["phase"] in ("ready", "landed"):
                return "stale"
            return outcome(dict(run, active=[], disposition=None))
        return "pending work"

    state["disposition"] = label(path, state)
    retained = []
    for source in sorted(directory.glob("*/state.json")):
        if source in (path, active) or source in delivered:
            continue
        try:
            run = json.loads(source.read_text())
            retained.append(dict(id=run["id"], tip=run["tip"], token=source.parent.name,
                                 disposition=label(source, run)))
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return retained


def abandon(root, directory, token):
    e.require_lock(directory)
    path = e.load_state(directory, token)
    state = json.loads(path.read_text())
    if (state["phase"] not in ("paused", "blocked", "ready")
            or state.get("questions") or "pending" in state
            or any(t["status"] == "running" for t in state["tasks"].values())):
        raise e.Stop("Only settled runs without open questions can be abandoned.")
    history(root, directory, path, state)
    dispositions(directory, path, state)
    if state["disposition"] in ("landed", "superseded"):
        raise e.Stop("This run is already landed or superseded.")
    e.clear_initial_handoff(state)
    state["prior_phase"] = state["phase"]
    state["phase"] = "abandoned"
    e.record(state, path, "Owner abandoned this run. Branch and evidence retained.")


def outcome(state):
    """Describe live work separately from the durable phase and disposition."""
    phase = state["phase"]
    if phase == "empty":
        return "empty"
    disposition = state.get("disposition")
    if disposition in ("superseded", "abandoned", "landed"):
        return disposition
    if state.get("active"):
        return "active"
    if phase == "stale":
        return "stale"
    if state.get("questions"):
        return "held"
    if disposition == "pending owner review":
        return disposition
    if phase in ("running", "initializing", "auditing") or state.get("pending"):
        return "interrupted"
    return phase if phase in ("paused", "blocked") else "unknown"
