"""Local receipts for the exact drafts shown to the owner."""
import hashlib
import json

from . import engine as e, plan, workers


def reviews(root, directory):
    path = directory / "approvals.json"
    state = workers._object(path.read_text()) if path.exists() else {}
    groups = None
    parent = ""
    for name, file in (("map", "capabilities"), ("roadmap", "roadmap")):
        source = plan._path(root, f".milestone/{file}.toml")
        original = source.read_bytes()
        if name == "map":
            display = "\n".join(f"{k}  {v}" for k, v in plan.capabilities(root).items())
        else:
            groups = plan.levels(root)
            display = plan.roadmap(root, groups)
        if source.read_bytes() != original:
            raise e.Stop(f"{name} changed during review. Retry.")
        token = hashlib.sha256((name + parent).encode() + original).hexdigest()[:20]
        yield name, token, parent, display, groups, state
        parent = token


def _remember(state):
    history = state.get("previous", [])
    if "interview" in state:
        receipt = [state["map"], state["roadmap"], state["interview"]]
        if receipt not in history:
            history.append(receipt)
    return history


def applicable(root, directory, milestone):
    """Match the exact approved stage chain for a checkpoint across interviews."""
    _, roadmap, parent, _, groups, state = list(reviews(root, directory))[-1]
    receipt = [parent, roadmap, milestone]
    current = [state.get(k) for k in ("map", "roadmap", "interview")]
    if current == receipt or receipt in state.get("previous", []):
        for group in groups:
            for row in group:
                if row["id"] == milestone:
                    return row, receipt
    raise e.Stop("Missing applicable map, roadmap or interview approval.")


def stage(root, directory, args):
    path = directory / "approvals.json"
    target = args.stage if args.command == "approve" else args.command
    for name, token, parent, display, groups, state in reviews(root, directory):
        if target == name:
            if args.command == "approve":
                if args.token != token:
                    raise e.Stop(f"Stale {name} token. Review milestone {name} again.")
                if state.get(name) != token:
                    state = {"previous": _remember(state)}
                    if name == "roadmap":
                        state["map"] = parent
                    state[name] = token
                    e.save(path, state)
                print("Recorded approval for", name, token)
            else:
                print(display)
                print("Approved" if state.get(name) == token else "Awaiting owner approval", token)
            return
        if state.get(name) != token:
            raise e.Stop(f"Owner approval required. Review milestone {name} first.")

    selected = args.id if target == "interview" else state.get("interview")
    for group in groups:
        for row in group:
            if row["id"] == selected:
                if target == "interview":
                    if state.get("interview") != selected:
                        state["previous"] = _remember(state)
                    state["interview"] = selected
                    e.save(path, state)
                    print(json.dumps(row, indent=2))
                return row
    raise e.Stop("Select a milestone from the approved roadmap with milestone interview ID.")
