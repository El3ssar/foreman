"""Compare and transition between an active checkpoint and a committed planning revision."""

from collections import defaultdict, deque
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from types import SimpleNamespace

from . import design, display, engine as e, handoff, plan, stages


PLAN = ".milestone/plan.toml"
STAGES = {".milestone/capabilities.toml", ".milestone/roadmap.toml"}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _protected(spec):
    return set(spec["protected"]) | set(plan.setup_inputs(spec))


def _contexts(spec):
    return {p for task in spec["tasks"] for p in task["context"]}


def _evidence(spec):
    return {path for paths in spec.get("prerequisites", {}).values() for path in paths}


def _blob(root, commit, name):
    entry = e.git(root, "ls-tree", "-z", commit, "--", name)
    info, _, path = entry.partition("\t")
    if path != name + "\0" or not info.startswith(("100644 blob ", "100755 blob ")):
        raise e.Stop(f"Expected a committed regular file: {name}")
    return info.split()[-1]


def _original(root, state):
    # Only the plan needs contents. Represent its file references with empty
    # files so the normal parser can validate deleted inputs without checkout.
    base = state["base"]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / ".milestone").mkdir()
        blob = _blob(root, base, PLAN)
        content = subprocess.run(["git", "cat-file", "blob", blob], cwd=root, capture_output=True)
        if content.returncode:
            raise e.Stop("Cannot read original plan.")
        (folder / PLAN).write_bytes(content.stdout)
        if e.fingerprint(folder) != state["plan"]:
            raise e.Stop("Original plan does not match checkpoint.")
        raw = plan._read(folder, "plan")
        names = set(raw.get("protected", [])) | set(plan.setup_inputs(raw))
        for task in raw["tasks"]:
            names.update(task.get("context", []))
        owned = {path for task in raw["tasks"] for path in task["owns"]}
        for paths in raw.get("execution", {}).get("sources", {}).values():
            names.update(set(paths) - owned)
        for name in names:
            _blob(root, base, name)
            path = plan._path(folder, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        return plan.load(folder, repository=root, revision=base)


def _validate_identity(state, token):
    if not state.get("design_context"):
        raise e.Stop(design.UNREVIEWED)
    identity = {k: state[k] for k in e.IDENTITY}
    if "revision" in state:
        receipt = state["revision"]
        if (receipt["new"]["id"] != state["id"]
                or receipt["new"].get("design_context") != state.get("design_context")
                or any(receipt["new"][k] != v for k, v in identity.items())):
            raise e.Stop("Revision identity differs from approval.")
        identity = receipt
    if (state["token"] != token or _digest(identity)[:16] != token
            or state["ref"] != f"refs/heads/codex/milestone-{state['id']}-{token}"):
        raise e.Stop("Invalid checkpoint identity.")


def _checkpoint(root, directory):
    path = e.load_state(directory)
    state = json.loads(path.read_text())
    _validate_identity(state, path.parent.name)
    if (state["phase"] not in ("ready", "paused", "blocked")
            or "pending" in state or not isinstance(state["tasks"], dict)
            or not isinstance(state["events"], list)):
        raise e.Stop("Invalid or unsettled checkpoint. Recover before replanning.")
    base, tip, ref = state["base"], state["tip"], state["ref"]
    for sha in (base, tip):
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise e.Stop("Invalid checkpoint commit.")
    if (e.git(root, "show-ref", "--verify", "--hash", ref) != tip
            or f"branch {ref}" in e.git(root, "worktree", "list", "--porcelain").splitlines()):
        raise e.Stop("Candidate moved or is checked out.")
    e.git(root, "merge-base", "--is-ancestor", base, tip)
    return state


def _validate_edits(root, state, old, known):
    """Walk back to the last approved boundary using only rights in force then."""
    prior = state.get("revision", {})
    carried = prior.get("previous_edits", [])
    edits = state.get("edits", [])
    if edits[:len(carried)] != carried:
        raise e.Stop("Missing retained ownership evidence")
    tip = state["tip"]
    for edit in reversed(edits[len(carried):]):
        task = known[edit["task"]]
        parent = edit["parent"]
        if (edit["tip"] != tip or edit["owns"] != task["owns"]
                or e.git(root, "rev-parse", tip + "^1") != parent
                or edit["files"] != sorted(e.changed(root, parent, tip))):
            raise e.Stop("Inconsistent ownership evidence for " + task["id"])
        e.guard(root, old, parent, tip, task)
        tip = parent
    if prior:
        parents = [state["base"]]
        if prior["old"]["tip"] != state["base"]:
            parents.append(prior["old"]["tip"])
        if (e.git(root, "show", "-s", "--format=%P", tip).split() != parents
                or sorted(e.changed(root, state["base"], tip)) != prior["retained_files"]):
            raise e.Stop("Retained work differs from the approved revision")
    elif tip != state["base"]:
        raise e.Stop("Unaccounted changes before revision")


def _validate_progress(state, old, root):
    known = {t["id"]: t for t in old["tasks"]}
    for repair in [*state.get("prior_repairs", []), *([state["repair"]] if "repair" in state else [])]:
        e.validate_repair(old, repair)
        if repair["id"] in known:
            raise e.Stop("Ambiguous repair task.")
        known[repair["id"]] = repair
    _validate_edits(root, state, old, known)
    if state["tasks"].keys() - known.keys():
        raise e.Stop("Unknown task in checkpoint.")
    done = set()
    for key, task in known.items():
        result = state["tasks"].get(key, {})
        if result.get("status") == "integrated":
            sha = result["integrated"]
            if (not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", sha)
                    or sha == state["base"] or not done.issuperset(task["after"])):
                raise e.Stop(f"Invalid integration for {key}")
            e.git(root, "merge-base", "--is-ancestor", sha, state["tip"])
            done.add(key)
        elif state["phase"] == "ready" or (key in state["tasks"] and result["status"] not in
                ("running", "blocked", "reviewed", "retry", "recheck")):
            raise e.Stop(f"Invalid checkpoint progress for {key}")
    if state["phase"] == "ready" and state["audit"]["head"] != state["tip"]:
        raise e.Stop("Ready checkpoint has stale audit evidence.")
    return known, done


def _files(root, base, head, old, new, declared):
    changed = e.changed(root, base, head)
    contexts = _contexts(old) | _contexts(new)
    protected = _protected(old) | _protected(new)
    checks = set(declared)
    if changed & STAGES:
        raise e.Stop("Map and roadmap must remain unchanged. Return scope changes to map approval "
                     "and order or commitment changes to roadmap approval.")
    if len(checks) != len(declared) or checks - changed or PLAN in checks:
        raise e.Stop("Identify each changed check file once, using its project path.")
    unknown = changed - {PLAN} - contexts - protected - checks
    if unknown:
        raise e.Stop("Unexpected planning changes (identify checks with --check-file): "
                     + ", ".join(sorted(unknown)))
    # A declared context or fixture may also be invoked as a check. Never
    # narrow its impact to context readers when a command names it directly.
    for spec in (old, new):
        for argv in spec["checks"].values():
            checks.update(changed.intersection(arg.removeprefix("./") for arg in argv))
    checks.discard(PLAN)
    replaced = set()
    for name in checks - _protected(old):
        if e.git(root, "ls-tree", "-z", base, "--", name):
            _blob(root, base, name)
            replaced.add(name)
    needed = STAGES | {PLAN} | _contexts(new) | _protected(new)
    for name in sorted(changed | needed):
        plan._path(root, name)
        if name in needed or e.git(root, "ls-tree", "-z", head, "--", name):
            blob = _blob(root, head, name)
            if e.git(root, "hash-object", "--no-filters", "--", name) != blob:
                raise e.Stop(f"Working file differs from commit: {name}")
        else:
            _blob(root, base, name)
    return changed, checks, replaced


def _pairs(items, allowed):
    result = {}
    for key, text in items:
        if key not in allowed or key in result or not text.strip():
            raise e.Stop(f"Unknown, duplicate or empty explanation for {key!r}")
        result[key] = text.strip()
    return result


def _delta(before, after):
    return {k: {"old": before.get(k), "new": after.get(k)}
            for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)}


def _analysis(old, new, before, done, pending, files, check_files, replaced, args, questions,
              edited=()):
    integrated = done | pending.keys()
    prior_work = integrated | (set(edited) & before.keys())
    after = {t["id"]: t for t in new["tasks"]}
    tasks = _delta(before, after)
    commands = _delta(old["checks"], new["checks"])
    previous, current = old["execution"], new["execution"]
    affected = set(previous["reusable"]) ^ set(current["reusable"])
    affected.update(_delta(previous.get("sources", {}), current.get("sources", {})))
    independent = set(previous["independent"])
    # Weighted checks share capacity with serial work across all task pairs.
    revised_independent = set(current["independent"])
    resized = previous["parallel"] != current["parallel"]
    if (previous.get("weights") != current.get("weights")
            or ("weights" in current and (resized or independent != revised_independent))):
        affected.update(old["checks"].keys() | new["checks"].keys())
    elif resized:
        affected.update(independent | revised_independent)
    else:
        affected.update(independent ^ revised_independent)
    frozen, revised = _protected(old), _protected(new)
    protected = {
        "added": sorted(revised - frozen),
        "removed": sorted(frozen - revised),
        "modified": sorted(files & frozen & revised),
    }
    changes = {
        "tasks": tasks, "commands": commands, "protected": protected,
        "coverage": _delta(old.get("coverage", {}), new.get("coverage", {})),
        "prerequisites": _delta(old.get("prerequisites", {}), new.get("prerequisites", {})),
        "execution": {"old": previous, "new": current},
        "acceptance": {"old": old["acceptance"], "new": new["acceptance"]},
        "goal": {"old": old["goal"], "new": new["goal"]},
        "files": sorted(files), "check_files": sorted(check_files),
        "context": sorted(files & (_contexts(old) | _contexts(new))),
    }
    required = {
        "question:" + key: "Explain the owner-approved resolution in the revised plan for " + q["message"]
        for key, q in questions.items()
    }
    impact = {}
    superseded = set(questions) | (before.keys() - after.keys())
    why = defaultdict(list)

    def mark(key, action, message):
        if impact.get(key, "keep") == "keep" or action != "recheck":
            impact[key] = action
        why[key].append(message)

    for key in sorted(before.keys() | after.keys()):
        if key not in after:
            mark(key, "remove", "Removed integrated task" if key in prior_work else "Removed task")
            required["task:" + key] = (
                "retain JUSTIFICATION | verify METHOD  or  cleanup TASK JUSTIFICATION | verify METHOD"
                if key in prior_work else "Explain removal"
            )
            continue
        if key not in before:
            mark(key, "schedule", "New task")
            continue
        a, b = before[key], after[key]
        if a["goal"] != b["goal"]:
            superseded.add(key)
        if a["goal"] != b["goal"] or set(a["after"]) != set(b["after"]):
            mark(key, "reopen", "Goal or prerequisites changed")
            if set(a["after"]) - set(b["after"]):
                required["task:" + key] = "Explain removed or replaced prerequisites"
        elif key in pending:
            mark(key, pending[key], "Prior approval still needs verification")
        elif key not in done:
            mark(key, "schedule", "Incomplete task")
        if set(a["owns"]) != set(b["owns"]):
            superseded.add(key)
            mark(key, "reopen", "File ownership changed. Verify retained edits and scope.")
            required["owns:" + key] = (
                "retain JUSTIFICATION | verify METHOD  or  cleanup TASK JUSTIFICATION | verify METHOD"
                if key in prior_work and set(a["owns"]) - set(b["owns"])
                else "Explain changed file ownership")
        if a["checks"] != b["checks"]:
            mark(key, "recheck", "Assigned checks changed")
            if set(a["checks"]) - set(b["checks"]):
                required["checks:" + key] = "Explain removed or replaced task checks"
        if a["context"] != b["context"] or files.intersection(a["context"] + b["context"]):
            mark(key, "recheck", "Task context changed")
        assigned = set(a["checks"] + b["checks"])
        for name in sorted(affected & assigned):
            mark(key, "recheck", "Execution policy changed: " + name)
        for name in sorted(commands.keys() & assigned):
            mark(key, "recheck", "Command changed: " + name)

    if "readiness" in old or "readiness" in new:
        changes["readiness"] = {"old": old.get("readiness"), "new": new.get("readiness"),
                                "notice": plan.READINESS_NOTICE}
        if old.get("readiness") != new.get("readiness") or files.intersection(plan.setup_inputs(new)):
            for key in after:
                if key in integrated:
                    mark(key, "recheck", "Readiness commands or inputs changed")

    for commitment, delta in changes["coverage"].items():
        previous_tasks = (delta["old"] or {}).get("tasks", [])
        current_tasks = (delta["new"] or {}).get("tasks", [])
        for key in sorted(set(previous_tasks + current_tasks) & after.keys()):
            if key in integrated:
                mark(key, "recheck", "Commitment links changed: " + commitment)
    if changes["prerequisites"] or files & _evidence(new):
        for key in after:
            if key in integrated:
                mark(key, "recheck", "Prerequisite evidence changed")

    for name in sorted(commands.keys() & old["checks"].keys()):
        required["check:" + name] = "Explain removal or replacement of the command"
    for name in protected["removed"] + protected["modified"]:
        required["protected:" + name] = "Explain the changed or removed protected input"
    for name in sorted(replaced):
        required["check-file:" + name] = "Explain the changed or removed check file"
    if set(old["acceptance"]) - set(new["acceptance"]):
        required["acceptance"] = "Explain removed or replaced acceptance checks"
    if old["goal"] != new["goal"]:
        required["goal"] = "Explain the revised milestone goal within approved scope"
        for key in after:
            mark(key, "reopen", "Milestone goal changed")

    # A fixture or check can be imported indirectly, including by discovery.
    # Without a file-to-command manifest no task can safely be ruled out.
    uncertain = check_files | (files & (frozen | revised)) | (frozen ^ revised)
    for name in sorted(uncertain):
        for key in after:
            mark(key, "recheck", "Possible check input: " + name)

    reasons = _pairs(args.reason, required)
    rechecks = _pairs(args.recheck, after)
    for key, text in rechecks.items():
        mark(key, "recheck", "Coordinator: " + text)
    dispositions = {"task:" + key for key in prior_work - after.keys()}
    dispositions.update("owns:" + key for key in prior_work & after.keys()
                        if set(before[key]["owns"]) - set(after[key]["owns"]))
    for reason in sorted(dispositions):
        key = reason.split(":", 1)[1]
        value = reasons.get(reason)
        if value is None:
            continue
        action, _, method = value.partition("| verify ")
        mode, _, detail = action.strip().partition(" ")
        if mode == "cleanup":
            owner, _, detail = detail.partition(" ")
            if owner not in after:
                raise e.Stop("Cleanup must name a remaining task.")
            mark(owner, "reopen", f"Cleanup and verify prior work for {key}: {value}")
        if mode not in ("cleanup", "retain") or not detail.strip() or not method.strip():
            raise e.Stop(f"Invalid disposition for {key}. Use " + required[reason])

    consumers = defaultdict(set)
    for task in [*before.values(), *after.values()]:
        for parent in task["after"]:
            consumers[parent].add(task["id"])
    queue = deque(sorted(impact))
    while queue:
        parent = queue.popleft()
        for key in sorted(consumers[parent]):
            if key not in impact:
                queue.append(key)
            mark(key, "recheck", "Affected prerequisite: " + parent)
    for key in after:
        if key not in impact:
            mark(key, "keep", "Unaffected integrated approval")
    return dict(impact=impact, explanations=dict(why), changes=changes,
                superseded=sorted(superseded),
                required_reasons=required, missing_reasons=sorted(required.keys() - reasons.keys()),
                reasons=reasons, rechecks=rechecks)


def proposal(root, directory, args):
    """Compute under the coordinator lock. Approval must reject missing_reasons."""
    e.clean(root)
    if e.git(root, "rev-parse", "--path-format=absolute", "--git-dir") != str(directory.parent):
        raise e.Stop("Use the original checkout.")
    branch = e.git(root, "symbolic-ref", "HEAD")
    if branch in ("refs/heads/main", "refs/heads/master") or branch.startswith("refs/heads/codex/milestone-"):
        raise e.Stop("Use a separate planning branch.")
    try:
        state = _checkpoint(root, directory)
        base = state["base"]
        head = e.head(root)
        e.git(root, "merge-base", "--is-ancestor", base, head)
        old = _original(root, state)
        before, done = _validate_progress(state, old, root)
    except (KeyError, TypeError, AttributeError) as exc:
        raise e.Stop("Malformed checkpoint or original plan.") from exc
    row, _ = stages.applicable(root, directory, state["id"])
    new = plan.load(root)
    if not (old["id"] == state["id"] == row["id"] == new["id"]):
        raise e.Stop("Milestone ID must remain unchanged.")
    outcome = plan.outcome(new, row)
    _, identity = e.approved(root, new, state["options"])
    files, checks, replaced = _files(root, base, head, old, new, args.check_file)
    if plan.setup_inputs(new):
        overlap = set(plan.setup_inputs(new)) & e.changed(root, base, state["tip"])
        if overlap:
            raise e.Stop("Integrated work changed readiness inputs: " + ", ".join(sorted(overlap)))
    if new.get("prerequisites"):
        overlap = _evidence(new) & e.changed(root, base, state["tip"])
        if overlap:
            raise e.Stop("Integrated work changed prerequisite evidence: " + ", ".join(sorted(overlap)))
    # Pending work may already have code in the candidate from a prior
    # revision. Preserve its disposition requirements without granting approval.
    pending = {
        key: "recheck" if (state["tasks"].get(key, {}).get("status") == "recheck"
                           or state["tasks"].get(key, {}).get("step") == "recheck") else "reopen"
        for key in state.get("revision", {}).get("carried", []) if key not in done
    }
    result = _analysis(old, new, before, done, pending, files, checks, replaced, args,
                       state.get("questions", {}), {edit["task"] for edit in state.get("edits", [])})
    if "readiness" in new:
        result["changes"]["readiness"]["input_blobs"] = e.bound_inputs(root, new, head)
    result["outcome"] = outcome
    result["roadmap"] = row
    result["previous_plan"] = old
    result["proposed_plan"] = new
    result["previous_answers"] = state.get("answers", [])
    prior = state.get("revision", {})
    result["previous_reasons"] = prior.get("reasons", {})
    result["disposition_history"] = prior.get("disposition_history", []) + [
        {k: v for k, v in result["previous_reasons"].items()
         if k.startswith(("task:", "owns:"))}
    ] if prior else []
    result["previous_questions"] = state.get("questions", {})
    result["retained_files"] = sorted(e.changed(root, base, state["tip"]))
    result["previous_edits"] = state.get("edits", [])
    result["progress"] = {k: v["status"] for k, v in state["tasks"].items()}
    result["discarded_answers"] = sorted({key for key, _ in state.get("answers", [])
                                          if key in result["superseded"] or key not in before})
    result["carried"] = sorted((done | pending.keys()) & {t["id"] for t in new["tasks"]})
    result["declared_checks"] = sorted(args.check_file)
    result["old"] = {k: state[k] for k in ("id", "base", "plan", "options", "ref", "tip", "phase", "token")}
    result["old"]["checkpoint"] = _digest(state)
    result["new"] = dict(identity, id=new["id"], branch=branch)
    e.clean(root)
    if (identity["base"] != head or e.head(root) != head
            or e.git(root, "symbolic-ref", "HEAD") != branch
            or _checkpoint(root, directory) != state):
        raise e.Stop("Revision changed during preview. Retry.")
    return result


def summary(data):
    lines = [f"{data['old']['id']}  {data['old']['base']} -> {data['new']['base']}"]
    for key, action in data["impact"].items():
        lines.append(f"{key}  {action}  " + "; ".join(data["explanations"][key]))
    if data["discarded_answers"]:
        lines.append("Answers kept only in the old checkpoint for " + ", ".join(data["discarded_answers"]))
    if data["retained_files"]:
        lines.append("Retained edits: " + display.describe(data["retained_files"]))
    lines.extend(display.goals(data["outcome"]))
    lines.extend(display.revision(data["changes"]))
    lines.append("Run options: " + display.describe(data["new"]["options"]))
    for key, hint in data["required_reasons"].items():
        lines.append(f"--reason {key} " + data["reasons"].get(key, "REQUIRED: " + hint))
    return "\n".join(lines)


def ensure_current(root, directory, path):
    """Keep historical checkpoints inspectable without reviving old approvals."""
    active = e.load_state(directory)
    selected = json.loads(path.read_text())
    if selected["phase"] == "abandoned":
        raise e.Stop("This run was abandoned. Keep its evidence and review a fresh plan.")
    if active != path:
        if path in handoff.superseded(directory, active):
            raise e.Stop("Use the active revision to continue.")
        current = json.loads(active.read_text())
        if current.get("questions"):
            raise e.Stop(e.hold_action(current))
        if selected.get("questions") or "revision" in selected or ("revision" in current and current["id"] == selected["id"]):
            raise e.Stop("Use the active revision to continue.")
    try:
        _validate_identity(selected, path.parent.name)
        if "revision" in selected:
            branch = selected["revision"]["new"]["branch"]
            if e.git(root, "symbolic-ref", "HEAD") != branch:
                raise e.Stop("Return to the approved planning branch.")
    except (KeyError, TypeError) as exc:
        raise e.Stop("Invalid checkpoint.") from exc


def _combine(root, data):
    old, new = data["old"], data["new"]
    base, prior, head = old["base"], old["tip"], new["base"]
    code = e.changed(root, base, prior)
    revised = set(data["changes"]["files"])
    if code & revised or any(p == ".milestone" or p.startswith(".milestone/") for p in code):
        raise e.Stop("Integrated code overlaps revised inputs. Resolve before approval.")

    # Use the recorded common base and a private index. Refuse unmerged
    # entries instead of running merge drivers or resolving conflicts.
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))

        def index(*args):
            result = subprocess.run(["git", *args], cwd=root, env=env,
                                    capture_output=True, text=True)
            if result.returncode:
                raise e.Stop("Unsafe revision merge: " + result.stderr.strip())
            return result.stdout.strip()

        index("read-tree", "-i", "-m", "--aggressive", base, head, prior)
        tree = index("write-tree")
    if e.changed(root, head, tree) != code or e.changed(root, prior, tree) != revised:
        raise e.Stop("Revision merge would change integrated work.")
    parents = ["-p", head]
    if prior != head:
        parents.extend(["-p", prior])
    return e.git(root, "commit-tree", tree, *parents, "-m", "Apply revision " + data["token"])


def apply(root, directory, data, token):
    args = SimpleNamespace(reason=list(data["reasons"].items()), recheck=list(data["rechecks"].items()),
                           check_file=data["declared_checks"])
    current = proposal(root, directory, args)
    design.require(root, directory, current)
    if current != {k: v for k, v in data.items() if k not in ("token", "design_review", "next_action")}:
        raise e.Stop("Proposal changed. Review again.")
    if not token or _digest(current)[:16] != token:
        raise e.Stop("Stale revision token. Review the current proposal.")
    if data["missing_reasons"]:
        raise e.Stop("Missing reasons: " + ", ".join(data["missing_reasons"]))
    data = dict(current, token=token)
    old = _checkpoint(root, directory)
    if _digest(old) != data["old"]["checkpoint"]:
        raise e.Stop("Checkpoint changed during approval.")
    new = data["new"]
    tip = _combine(root, data)
    ref = f"refs/heads/codex/milestone-{new['id']}-{token}"
    tasks = {}
    for key, action in data["impact"].items():
        if action == "keep":
            tasks[key] = old["tasks"][key]
        elif action == "recheck":
            tasks[key] = {"status": "recheck"}
    receipt = {k: v for k, v in data.items() if k != "token"}
    state = dict(id=new["id"], base=new["base"], plan=new["plan"], options=new["options"],
                 token=token, ref=ref, tip=tip, tasks=tasks, phase="paused",
                 revision=receipt, design_context=new["design_context"], events=[],
                 edits=old.get("edits", []))
    answers = [[key, reply] for key, reply in old.get("answers", [])
               if key not in data["discarded_answers"]]
    if answers:
        state["answers"] = answers
    # The activation handoff depends only on the approved predecessor.
    # Status recomputes the full inventory, including unrelated retained runs.
    legacy = state
    predecessor = {key: old[key] for key in ("id", "tip", "token")}
    state = dict(legacy, scheduler_events=[], next_action=handoff.RESUME_ACTION,
                 disposition="pending work",
                 retained_runs=[dict(predecessor, disposition="superseded")])
    path = e.load_state(directory, token)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    # A crash after preparation can leave an unpublished checkpoint. Only
    # reuse it if its entire initial state and candidate match this approval.
    existing = e.git(root, "for-each-ref", "--format=%(refname)", ref)
    if path.exists():
        prepared = json.loads(path.read_text())
        previous = prepared.get("tip") if isinstance(prepared, dict) else None
        # Accept only complete initial formats, including preparations from
        # before scheduler recording and before the activation handoff.
        formats = (state, legacy, dict(legacy, scheduler_events=[]))
        if (not isinstance(previous, str) or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", previous)
                or not any(prepared == dict(initial, tip=previous) for initial in formats)
                or e.git(root, "rev-parse", previous + "^{tree}") != e.git(root, "rev-parse", tip + "^{tree}")
                or e.git(root, "show", "-s", "--format=%P", previous) != e.git(root, "show", "-s", "--format=%P", tip)):
            raise e.Stop("Revision checkpoint already exists.")
        state = prepared
    else:
        if existing:
            raise e.Stop("Revision candidate already exists.")
        e.save(path, state)

    e.validate_inputs(root, state)
    if e.git(root, "symbolic-ref", "HEAD") != new["branch"] or _checkpoint(root, directory) != old:
        raise e.Stop("Revision changed during preparation.")
    design.require(root, directory, current)
    operation = "verify" if existing else "create"
    commands = (f"verify {old['ref']} {old['tip']}\n"
                f"verify {new['branch']} {new['base']}\n"
                f"{operation} {ref} {state['tip']}\n")
    result = subprocess.run(["git", "update-ref", "--no-deref", "--stdin"], cwd=root,
                            text=True, input=commands, capture_output=True)
    if result.returncode:
        raise e.Stop("Could not publish revision: " + result.stderr.strip())
    if (e.validate(root, state) != state["tip"] or _checkpoint(root, directory) != old
            or e.git(root, "symbolic-ref", "HEAD") != new["branch"]
            or json.loads(path.read_text()) != state):
        raise e.Stop("Revision changed before activation.")
    e.save(directory / "active.json", token)
    return state
