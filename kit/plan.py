"""Read the current milestone or the high-level roadmap without executing checks."""

import re
import tomllib
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from . import ownership

MAX_PARALLEL = 16


def _text(x, where):
    if not isinstance(x, str) or not x.strip() or "\0" in x:
        raise ValueError(f"{where} must be a nonempty string")
    return x


def _id(x, where):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", _text(x, where)):
        raise ValueError(f"{where} needs a short identifier (letters, digits, _ or -)")
    return x


def _fields(table, where, required, optional=()):
    if not isinstance(table, dict):
        raise ValueError(f"{where} must be a table")
    missing = set(required) - table.keys()
    extra = table.keys() - set(required) - set(optional)
    if missing:
        raise ValueError(f"{where} missing {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{where} unknown field {', '.join(sorted(extra))}")


def _mapping(data, key):
    table = data[key]
    if not isinstance(table, dict) or not table:
        raise ValueError(f"{key} must be a nonempty table")
    for name in table:
        _id(name, key)
    return table


def _names(items, where, choices=None, *, optional=False):
    if not isinstance(items, list) or not (items or optional):
        raise ValueError(f"{where} must be an array" + ("" if optional else " with at least one entry"))
    seen = set()
    for name in items:
        _text(name, where)
        if name in seen:
            raise ValueError(f"{where} duplicates {name!r}")
        if choices is not None and name not in choices:
            raise ValueError(f"{where} unknown reference {name!r}")
        seen.add(name)
    return items


def _path(root, name):
    parts = name.split("/")
    if "\\" in name or ":" in name or any(p.casefold() in {"", ".", "..", ".git"} for p in parts):
        raise ValueError(f"unsafe project path {name!r}")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlink in project path {name!r}")
    return path


def _files(root, table, key, *, optional=True):
    for name in _names(table.setdefault(key, []), key, optional=optional):
        if not _path(root, name).is_file():
            raise ValueError(f"{key} file not found: {name!r}")


def _read(root, name):
    try:
        with _path(root, f".milestone/{name}.toml").open("rb") as f:
            return tomllib.load(f)
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read .milestone/{name}.toml: {error}") from error


def _levels(data, key, required, optional=()):
    """Resolve references in a second pass so declaration order need not match execution."""
    rows = data[key]
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{key} must contain at least one task or milestone")
    by_id, seen = {}, set()
    for i, row in enumerate(rows):
        where = f"{key}[{i}]"
        _fields(row, where, {"id", "goal", *required}, {"after", *optional})
        name = _id(row["id"], where + ".id")
        _text(row["goal"], name + ".goal")
        if name.lower() in seen:
            raise ValueError(f"duplicate {key} id {name!r}")
        by_id[name] = row
        seen.add(name.lower())
    graph = TopologicalSorter()
    for name in by_id:
        graph.add(name)
    for name, row in by_id.items():
        graph.add(name, *_names(row.setdefault("after", []), name + ".after", by_id, optional=True))
    try:
        graph.prepare()
    except CycleError as error:
        raise ValueError(f"cycle in {key}: " + " -> ".join(error.args[1])) from error
    while graph.is_active():
        ready = graph.get_ready()
        yield [by_id[name] for name in ready]
        graph.done(*ready)


def can_reuse(spec, name, *, same_run=False, passed=False, equivalent_inputs=False):
    """The runner must prove equivalence of source, command, dependencies and environment."""
    return (name in spec["execution"]["reusable"]
            and same_run is True and passed is True and equivalent_inputs is True)


def _command(command, where):
    if not isinstance(command, list) or not command:
        raise ValueError(f"{where} needs a command argument array")
    _text(command[0], f"{where} executable")
    if not all(isinstance(arg, str) and "\0" not in arg for arg in command):
        raise ValueError(f"{where} arguments must be strings without NUL")


READINESS_NOTICE = (
    "Review the probe, optional setup and every script and dependency declaration in inputs. "
    "Commands run with local user access, inherited environment and possible network and "
    "filesystem side effects in each disposable checkout. No global installation or "
    "credential acquisition is authorized. Use ignored local outputs only. "
    "Checks run fresh after preparation."
)


def setup_inputs(spec):
    return spec.get("readiness", {}).get("inputs", [])


def load(root: Path, *, repository=None, revision="HEAD") -> dict:
    """Return a fully validated plan with tasks ordered by dependency level."""
    data = _read(root, "plan")
    _fields(data, "plan", {"id", "goal", "acceptance", "checks", "tasks"},
            {"protected", "execution", "coverage", "prerequisites", "readiness"})
    _id(data["id"], "plan.id")
    _text(data["goal"], "plan.goal")
    _files(root, data, "protected")
    checks = _mapping(data, "checks")
    for name, command in checks.items():
        _command(command, "checks." + name)
    if "readiness" in data:
        ready = data["readiness"]
        _fields(ready, "readiness", {"probe", "inputs", "remedy"}, {"setup", "retry_setup"})
        if "retry_setup" in ready and ("setup" not in ready or type(ready["retry_setup"]) is not bool):
            raise ValueError("readiness.retry_setup requires setup and a boolean")
        for key in ("probe", "setup"):
            if key in ready:
                _command(ready[key], "readiness." + key)
        _text(ready["remedy"], "readiness.remedy")
        _files(root, ready, "inputs", optional=False)
    _names(data["acceptance"], "acceptance", checks)
    policy = data.setdefault("execution", {})
    _fields(policy, "execution", (), {"parallel", "independent", "reusable", "sources", "weights"})
    limit = policy.setdefault("parallel", 1)
    if type(limit) is not int or not 1 <= limit <= MAX_PARALLEL:
        raise ValueError(f"execution.parallel must be an integer from 1 to {MAX_PARALLEL}")
    for key in ("independent", "reusable"):
        _names(policy.setdefault(key, []), "execution." + key, checks, optional=True)
    if "weights" in policy:
        for name, weight in _mapping(policy, "weights").items():
            if name not in policy["independent"] or type(weight) is not int or not 1 <= weight <= limit:
                raise ValueError(f"execution.weights.{name} needs an independent check and 1 to {limit} units")
    sources = set()
    if "sources" in policy:
        if "readiness" in data:
            raise ValueError("execution.sources cannot be combined with readiness")
        for name, paths in _mapping(policy, "sources").items():
            if name not in policy["independent"] or name not in policy["reusable"]:
                raise ValueError(f"execution.sources.{name} requires an independent reusable check")
            sources.update(_names(paths, "execution.sources." + name))
    ordered = []
    for group in _levels(data, "tasks", {"checks", "owns"}, {"context"}):
        for task in group:
            _names(task["checks"], task["id"] + ".checks", checks)
            _names(task["owns"], task["id"] + ".owns")
            _files(root, task, "context")
            ordered.append(task)
    ownership.validate(repository or root, ordered, data["protected"] + setup_inputs(data), revision)
    if sources:
        # Validate spelling and tree modes together with future task-created files.
        owned = {path for task in ordered for path in task["owns"]}
        combined = dict(id="sources", after=[], owns=sorted(sources | owned))
        ownership.validate(repository or root, [combined], [], revision)
        for name in sorted(sources):
            path = _path(root, name)
            if path.is_file():
                continue
            if name not in owned or path.exists():
                raise ValueError(f"Expected ordinary source file {name!r}")
            for part in Path(name).parents:
                parent = root / part
                if parent.exists() and not parent.is_dir():
                    raise ValueError(f"Invalid source parent for {name!r}")
    data["tasks"] = ordered
    if "coverage" in data:
        tasks = {task["id"] for task in ordered}
        for key, link in _mapping(data, "coverage").items():
            where = "coverage." + key
            _fields(link, where, {"tasks", "acceptance"})
            _names(link["tasks"], where + ".tasks", tasks)
            _names(link["acceptance"], where + ".acceptance", data["acceptance"])
    if "prerequisites" in data:
        for key, paths in _mapping(data, "prerequisites").items():
            _names(paths, "prerequisites." + key + " protected files", data["protected"])
    return data


def outcome(spec, row, *, strict=True):
    """Reject missing or invalid roadmap links by default. With strict=False, report gaps as unverified."""
    if spec["id"] != row["id"]:
        raise ValueError("Plan ID differs from the selected interview.")
    commitments = row.get("commitments", {})
    coverage = spec.get("coverage", {})
    evidence = spec.get("prerequisites", {})
    problems = []
    for label, keys in (
        ("Missing prerequisite evidence", set(row["after"]) - evidence.keys()),
        ("Unknown prerequisite", evidence.keys() - set(row["after"])),
        ("Uncovered commitments", commitments.keys() - coverage.keys()),
        ("Unapproved commitments", coverage.keys() - commitments.keys()),
    ):
        if keys:
            problems.append(label + ": " + ", ".join(sorted(keys)))
    goals = {t["id"]: t["goal"] for t in spec["tasks"]}
    assigned = {task for link in coverage.values() for task in link["tasks"]}
    if commitments and goals.keys() - assigned:
        problems.append("Unassigned tasks: " + ", ".join(sorted(goals.keys() - assigned)))
    if problems and strict:
        raise ValueError(". ".join(problems) + ". Resolve links in the plan. "
                         "Return scope changes to map approval and order or commitment changes to roadmap approval.")
    links = {}
    for key, wording in commitments.items():
        link = coverage.get(key, {})
        links[key] = {
            "approved": wording,
            "tasks": {name: goals[name] for name in link.get("tasks", [])},
            "acceptance": {name: spec["checks"][name] for name in link.get("acceptance", [])},
        }
    status = "Linked, meaning unverified" if links else "Unverified (no approved commitments)"
    if problems:
        status = "Unverified. " + ". ".join(problems)
    return {"approved_goal": row["goal"], "proposed_goal": spec["goal"],
            "commitments": links, "prerequisites": evidence,
            "coverage": status}


def capabilities(root):
    data = _read(root, "capabilities")
    _fields(data, "capabilities", {"areas"})
    areas = _mapping(data, "areas")
    return {key: _text(desc, key) for key, desc in areas.items()}


def levels(root):
    areas = capabilities(root)
    data = _read(root, "roadmap")
    _fields(data, "roadmap", {"milestones"}, {"areas"})
    if data.get("areas", areas) != areas:
        raise ValueError("Move the old roadmap areas into capabilities.toml and remove the duplicate table.")
    groups = list(_levels(data, "milestones", {"areas"}, {"commitments"}))
    for group in groups:
        for row in group:
            if "commitments" in row:
                for key, wording in _mapping(row, "commitments").items():
                    _text(wording, "commitments." + key)
            _names(row["areas"], row["id"] + ".areas", areas)
    return groups


def roadmap(root, groups=None):
    lines = []
    for i, group in enumerate(levels(root) if groups is None else groups, 1):
        lines.append(f"Level {i}")
        for row in group:
            deps = ", ".join(row["after"]) or "none"
            lines.append(f"  {row['id']}  {row['goal']}  [{', '.join(row['areas'])}]  after {deps}")
            for key, wording in row.get("commitments", {}).items():
                lines.append(f"    {key}  {wording}")
    return "\n".join(lines)


def init(root):
    """Only the capability map belongs to the initial conversation."""
    path = _path(root, ".milestone/capabilities.toml")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as f:
            f.write('[areas]\n# Add one entry per capability. Leave ordering for the roadmap.\n')
    except FileExistsError:
        if not path.is_file():
            raise ValueError(f"{path} exists and is not a file")
