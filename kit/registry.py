"""Participation receipts live in the installation, never in the working tree."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat

from . import design, engine as e, handoff, launcher, managed, plan, replan, stages, workers
from .launcher import digest, owned, require, selected, unseal, version_path

RECONCILE = ("Cannot establish project idleness. Return moved checkouts to their original "
             "paths, restore missing evidence from backup and inspect milestone status. "
             "For a removed linked worktree, run milestone init in the original checkout "
             "and retry after resolving outstanding work. For interrupted setup or an "
             "unstarted preview see milestone reconcile --help. Only for permanent deletion, "
             "inspect milestone forget --list locally.")


def evidence(directory):
    """Fingerprint control files. Logs, check output and provider replies stay private."""
    paths = []
    for path in directory.iterdir():
        if path.name in ("active.json", "approvals.json", "latest-design.json"):
            paths.append(path)
        elif re.fullmatch("[0-9a-f]{16}", path.name):
            identity(path)
            paths.append(path / "state.json")
        elif path.name == "design":
            identity(path)
            for item in path.iterdir():
                if item.suffix != ".log":
                    require(re.fullmatch(r"[a-f0-9]{64}\.(?:json|finding)", item.name), RECONCILE)
                    paths.append(item)
    result = {}
    for path in paths:
        owned(path, stat.S_IFREG)
        result[str(path.relative_to(directory))] = digest(path.read_bytes())
    return result


def proposal_key(root, directory, args):
    """Bind the reviewed design to the exact execution being started."""
    options = {k: getattr(args, k) for k in ("pairs", "rounds", "timeout", "coder", "reviewer")}
    options["check_timeout"] = args.check_timeout if args.check_timeout is not None else (args.timeout or 900)
    try:
        data = design.fresh(root, directory, options)
        token = design.digest({k: data[k] for k in e.IDENTITY})[:16]
        key = design.binding(data)
        if (token == getattr(args, "approve", token)
                and (design.evidence(directory, key, data) or {}).get("verdict") == "pass"):
            return token, key, data["design_context"]["approvals"]
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        pass  # The driver reports invalid proposals.
    return None


def object_at(path):
    return workers._object(path.read_text())


def settled(root, directory, row):
    files = row["evidence"]
    require("review_pending" not in row, RECONCILE)
    if not files:
        require(not row["designs"] and not row["abandoned"]
                and not os.path.lexists(directory / "design"), RECONCILE)
        return None
    declined = row.get("declined") == design.digest(files)
    if declined and "active.json" not in files:
        require(not row["designs"] and not row["abandoned"]
                and not any(name.endswith("/state.json") for name in files), RECONCILE)
        return None
    active = e.load_state(directory)
    prior = handoff.superseded(directory, active)
    delivered = set()
    handoff.history(root, directory, None, {}, delivered)
    runs = {}
    for name in files:
        if not name.endswith("/state.json"):
            continue
        path = directory / name
        run = object_at(path)
        replan._validate_identity(run, path.parent.name)
        runs[path] = run
        abandoned = (run["phase"] == "abandoned" and run["prior_phase"] in ("paused", "blocked", "ready")
                     and not run.get("questions") and "pending" not in run
                     and row["abandoned"].get(path.parent.name) == files[name]
                     and all(t["status"] != "running" for t in run["tasks"].values()))
        require(path in prior or path in delivered or abandoned, RECONCILE)
        if path in delivered:
            require("pending" not in run and not run.get("questions"), RECONCILE)
    require(active in runs and active not in prior and prior <= runs.keys(), RECONCILE)
    current = runs[active]
    milestone = current["id"]
    _, receipt = stages.applicable(root, directory, milestone)
    approvals = object_at(directory / "approvals.json")
    require((declined or receipt == [approvals[k] for k in ("map", "roadmap", "interview")])
            and current["design_context"]["approvals"] == design.digest(receipt), RECONCILE)
    review = object_at(directory / "latest-design.json")
    if "revision" in current:
        slot = design.binding(current["revision"])
        command = "replan"
    else:
        slot = row["designs"][current["token"]]
        command = "preview"
    require((declined or review == dict(key=slot, command=command, base=current["base"]))
            and design.evidence(directory, slot)["verdict"] == "pass", RECONCILE)
    return milestone if active in delivered else None


def live_roots(directory, row):
    """Only retire absent linked trees after Git has also removed their admin entry."""
    live = []
    missing = []
    for name, saved in row["roots"].items():
        root = Path(name)
        try:
            root.lstat()
        except FileNotFoundError:
            admin = Path(row["linked"][name])
            require(admin.parent == directory.parent / "worktrees", RECONCILE)
            try:
                admin.lstat()
            except FileNotFoundError:
                missing.append(name)
                continue
            raise ValueError(RECONCILE)
        require(identity(root) == saved and e.common(root) == directory
                and e.git(root, "rev-parse", "--show-toplevel") == name, RECONCILE)
        owned(plan._path(root, ".milestone/capabilities.toml"), stat.S_IFREG)
        if name in row["linked"]:
            admin = Path(e.git(root, "rev-parse", "--absolute-git-dir"))
            require(str(admin) == row["linked"][name] and identity(admin) == row["admins"][name],
                    RECONCILE)
        live.append(root)
    require(live, RECONCILE)
    if missing:
        listing = e.git(live[0], "worktree", "list", "--porcelain", "-z")
        listed = {field.removeprefix("worktree ") for field in listing.split("\0")
                  if field.startswith("worktree ")}
        require(all(str(root) in listed for root in live) and listed.isdisjoint(missing), RECONCILE)
        for name in missing:
            del row["roots"][name]
            del row["linked"][name]
            del row["admins"][name]
    return live


def identity(path):
    require(path.is_absolute() and path.resolve(strict=True) == path, RECONCILE)
    info = owned(path, stat.S_IFDIR)
    require(not info.st_mode & 0o002, "World-writable project directory. Check its permissions.")
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)]


def ancestors(root, *, forgetting=False):
    """Include the full physical path, allowing system-owned sticky temp areas."""
    result = []
    for path in reversed(root.parents):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid in (0, os.getuid()), RECONCILE)
        if not info.st_mode & stat.S_ISVTX:
            require(not info.st_mode & 0o002, "World-writable project ancestor. Check its permissions.")
            if forgetting:
                require(not info.st_mode & 0o020, "Cannot forget under a group-writable ancestor.")
        result.append([info.st_dev, info.st_ino, info.st_uid, getattr(info, "st_birthtime", None)])
    return result[::-1]


def environment():
    require(not any(os.environ.get(k) for k in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_INDEX_FILE", "GIT_NAMESPACE")), RECONCILE)


def project():
    environment()
    root = Path(e.git(Path.cwd(), "rev-parse", "--show-toplevel"))
    require(Path.cwd().is_relative_to(root), RECONCILE)
    identity(root)
    directory = e.common(root)
    identity(directory.parent)
    return root, directory


def checkout(root, directory):
    listing = e.git(root, "worktree", "list", "--porcelain", "-z")
    names = [field[9:] for field in listing.split("\0") if field.startswith("worktree ")]
    admin = Path(e.git(root, "rev-parse", "--absolute-git-dir"))
    identity(admin)
    require(names and (str(root) in names or admin == directory.parent), RECONCILE)
    main = root if admin == directory.parent else Path(names[0])
    ordinary = (names == [str(root)] and admin == directory.parent == root / ".git"
                and standalone(root, admin))
    return main, admin, ordinary


def standalone(root, admin):
    """Only prove deletion eligibility for self-contained, readable Git metadata."""
    try:
        device = root.parent.stat().st_dev
        for path in (root, admin, admin / "objects", admin / "objects/info", admin / "refs"):
            if identity(path)[0] != device or path.is_mount():
                return False
        if {"commondir", "gitdir", "worktrees"} & set(os.listdir(admin)):
            return False
        if {"alternates", "http-alternates"} & set(os.listdir(admin / "objects/info")):
            return False
        return all(not (admin / name).is_symlink() for name in os.listdir(admin))
    except (OSError, ValueError):
        return False


def private_checkout(root, directory, row):
    """Group writes permit ordinary work but cannot establish deletion authority."""
    admin = directory.parent
    paths = {root, admin, admin / "objects", admin / "objects/info", admin / "refs", directory}
    paths.update((directory / name).parent for name in row["evidence"])
    try:
        return (ancestors(root, forgetting=True) == row["parents"]
                and all(not owned(path, stat.S_IFDIR).st_mode & 0o022 for path in paths))
    except (OSError, ValueError):
        return False


@contextmanager
def exclusion(store, *, wait=False):
    lock = store / "registry.lock"
    info = owned(lock, stat.S_IFREG, 0o600)
    with lock.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        require(not info.st_size and os.path.samestat(info, os.fstat(stream.fileno()))
                and os.path.samestat(info, lock.lstat()), RECONCILE)
        yield


def canonical(name):
    path = Path(name)
    return path.anchor == "/" and str(path) == name and ".." not in path.parts and bool(path.name)


def load(store):
    try:
        return validated_records(store)
    except (KeyError, AttributeError, IndexError, TypeError, RecursionError) as error:
        raise ValueError(RECONCILE) from error


def validated_records(store):
    records = unseal(store / "registry.json")
    versions = unseal(store / "history.json")["inventory"]
    seen = set()
    for name, row in records.items():
        key = row["id"]
        root = Path(row["path"])
        fields = {"id", "path", "main", "parents", "common", "identity", "roots", "linked",
                  "admins", "designs", "pending", "evidence", "abandoned", "version",
                  "ordinary", "proof"}
        require(row.keys() - {"review_pending", "preview", "declined", "private"} == fields
                and type(row.get("private", False)) is bool
                and re.fullmatch("[a-f0-9]{32}", key) and canonical(row["path"])
                and canonical(name) and Path(name).name == "milestone-kit"
                and row["version"] in versions and row["roots"]
                and len(row["parents"]) == len(root.parents)
                and all(isinstance(row[k], dict) for k in
                        ("roots", "linked", "admins", "designs", "pending", "evidence", "abandoned"))
                and row["linked"].keys() == row["admins"].keys() <= row["roots"].keys()
                and all(canonical(p) for p in row["roots"])
                and all(canonical(p) and Path(p).parent == Path(name).parent / "worktrees"
                        for p in row["linked"].values())
                and all(re.fullmatch(r"(?:active|approvals|latest-design)\.json|"
                                     r"[a-f0-9]{16}/state\.json|design/[a-f0-9]{64}\.(?:json|finding)", p)
                        and re.fullmatch("[a-f0-9]{64}", fingerprint)
                        for p, fingerprint in row["evidence"].items())
                and type(row["ordinary"]) is bool and isinstance(row["pending"], dict)
                and row["proof"] in (None, "initialized", "delivered", "abandoned"), RECONCILE)
        for value in (key, str(root), name, tuple(row["main"]), tuple(row["common"]), tuple(row["identity"])):
            require(value not in seen, RECONCILE)
            seen.add(value)
    return records


def write(store, records, *, starting=False, before_replace=None):
    """Invalidate replay of earlier idle receipts before admitting any mutation.

    During key rotation either complete registry remains readable. No driver
    may start until only the new key is accepted.
    """
    path = store / "history.json"
    state = unseal(path)
    if starting:
        old = launcher.record(store / "registry.json")
        key = next(k for k in state["keys"] if launcher.signature(old["data"], k) == old["signature"])
        state["keys"] = [key, os.urandom(32).hex()]
        managed.replace_record(path, managed.sealed(state))
    key = state["keys"][-1]
    managed.replace_record(store / "registry.json", managed.signed(records, key), before_replace)
    if starting:
        state["keys"] = [key]
        managed.replace_record(path, managed.sealed(state))


def verify_project(directory, row):
    main = Path(row["path"])
    require(identity(main) == row["main"] and ancestors(main) == row["parents"]
            and identity(directory.parent) == row["common"]
            and identity(directory) == row["identity"] and e.common(main) == directory, RECONCILE)


def check_checkout(directory, row):
    verify_project(directory, row)
    require(row["evidence"] == evidence(directory), RECONCILE)
    for path in directory.iterdir():
        require(path.name in ("lock", "approvals.json", "active.json", "design", "latest-design.json")
                or re.fullmatch("[0-9a-f]{16}", path.name), RECONCILE)

    def inaccessible(error):
        raise error

    markers = [directory / "lock"]
    for folder, _, files in os.walk(directory, onerror=inaccessible):
        markers.extend(Path(folder) / name for name in files
                       if name.startswith(".active") and name.endswith(".json"))
    for marker in markers:
        if os.path.lexists(marker):
            owned(marker, stat.S_IFREG)
            with marker.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return live_roots(directory, row)


def clear_unstarted_review(directory, row):
    # A rejected or interrupted preview may never reach the review stage.
    # Only an untouched initialization can prove there is nothing to decline.
    if (row.get("review_pending") == "" and not row["pending"] and not row["evidence"]
            and not row["designs"] and not row["abandoned"]
            and not os.path.lexists(directory / "design")):
        del row["review_pending"]


def observe(directory, row):
    """Return delivery by checkout only after accounting for every run and child."""
    require(not row["pending"], RECONCILE)
    roots = check_checkout(directory, row)
    landed = {root: settled(root, directory, row) for root in roots}
    require(evidence(directory) == row["evidence"], RECONCILE)
    main = Path(row["path"])
    if roots == [main] and checkout(main, directory)[2] and "declined" not in row:
        row["ordinary"] = True
        row["private"] = private_checkout(main, directory, row)
        row["proof"] = ("delivered" if landed[main] else
                        "abandoned" if row["evidence"] else "initialized")
    else:
        row.update(ordinary=False, proof=None)
    return landed


@contextmanager
def participate(payload, args):
    store = payload.parent.parent
    root, directory = project()
    key = str(directory)
    ticket = os.urandom(16).hex()
    with exclusion(store, wait=True):
        records = load(store)
        main, admin, ordinary = checkout(root, directory)
        for location, item in records.items():
            require(location == key or (str(root) not in item["roots"] and item["path"] != str(main)
                    and item["main"] != identity(main) and item["common"] != identity(directory.parent)),
                    RECONCILE)
        if key not in records:
            directory.mkdir(mode=0o700, exist_ok=True)
            records[key] = dict(id=os.urandom(16).hex(), path=str(main), main=identity(main),
                                parents=ancestors(main), common=identity(directory.parent),
                                identity=identity(directory), roots={}, linked={}, admins={}, designs={},
                                pending={}, evidence={}, abandoned={}, version=payload.name)
        row = records[key]
        verify_project(directory, row)
        require(row["path"] == str(main)
                and row["roots"].setdefault(str(root), identity(root)) == identity(root), RECONCILE)
        if admin.parent == directory.parent / "worktrees":
            require(row["admins"].setdefault(str(root), identity(admin)) == identity(admin), RECONCILE)
            require(row["linked"].setdefault(str(root), str(admin)) == str(admin), RECONCILE)
        for name in row["evidence"]:
            require((directory / name).is_file() or name.endswith(".finding"), RECONCILE)
        if row["version"] != payload.name:
            require(not row["pending"], RECONCILE)
        if not row["pending"] and (row["evidence"] or row.get("proof")):
            require(row["evidence"] == evidence(directory), RECONCILE)
        row.update(version=payload.name, proof=None, ordinary=ordinary)
        invocation = dict(command=args.command, pid=os.getpid())
        if args.command == "run" or (args.command == "replan" and args.approve):
            invocation["token"] = args.approve
        elif args.command in ("resume", "verify", "repair", "abandon"):
            try:
                invocation["token"] = e.load_state(directory, args.token).parent.name
            except (OSError, ValueError, RuntimeError):
                pass
        row["pending"][ticket] = invocation
        if getattr(args, "review_design", False):
            row.pop("preview", None)
            row.pop("declined", None)
            row["review_pending"] = row["evidence"].get("active.json", "")
        write(store, records, starting=True)
    if args.command == "run":
        binding = proposal_key(root, directory, args)
        if binding:
            with exclusion(store, wait=True):
                records = load(store)
                token, slot, _ = binding
                records[key]["designs"][token] = slot
                write(store, records)
    outcome = []
    yield outcome
    preview = proposal_key(root, directory, args) if args.command == "preview" and outcome == [0] else None
    with exclusion(store, wait=True):
        records = load(store)
        row = records[key]
        verify_project(directory, row)
        snapshot = evidence(directory)
        require(all(name in snapshot or name.endswith(".finding") for name in row["evidence"]), RECONCILE)
        row["evidence"] = snapshot
        if ("declined" in row and (row["declined"] != design.digest(snapshot)
                                   or outcome == [0] and args.command in ("approve", "interview"))):
            row.pop("declined", None)
        if preview and "review_pending" in row:
            token, slot, approvals = preview
            row["preview"] = dict(token=token, slot=slot, approvals=approvals, snapshot=design.digest(snapshot))
        if outcome == [0] and args.command == "abandon":
            row["abandoned"][args.token] = snapshot[args.token + "/state.json"]
        if outcome and outcome != [130]:
            del row["pending"][ticket]
            if args.command == "preview" and outcome != [0]:
                clear_unstarted_review(directory, row)
        activated = args.command in ("run", "replan") and invocation.get("token")
        if outcome == [0] and args.command in ("resume", "abandon") and "token" in invocation:
            # Only explicit checkpoint recovery can resolve a dead driver's
            # matching execution. A concurrent init or pause cannot do so.
            token = invocation["token"]
            run = object_at(directory / token / "state.json")
            replan._validate_identity(run, token)
            for other, pending in list(row["pending"].items()):
                if pending.get("token") == token:
                    try:
                        os.kill(pending["pid"], 0)
                    except ProcessLookupError:
                        if pending["command"] in ("run", "replan"):
                            activated = token
                        del row["pending"][other]
        if (activated and "active.json" in snapshot
                and snapshot["active.json"] != row.get("review_pending")
                and e.load_state(directory).parent.name == activated):
            row.pop("review_pending", None)
            row.pop("preview", None)
        if outcome == [0] and not row["pending"]:
            try:
                observe(directory, row)
            except Exception:
                row["proof"] = None
        write(store, records)


def reconcile(payload, decline=None):
    """Explicit local recovery under the launcher's exclusive installation guard."""
    store = payload.parent.parent
    root, directory = project()
    with exclusion(store):
        records = load(store)
        row = records.get(str(directory))
        require(row and row["version"] == payload.name and str(root) in row["roots"],
                "Use the registered checkout and its original installation.")
        require(row["pending"] or decline, "No interrupted invocation. See milestone reconcile --help.")
        verify_project(directory, row)
        require(row["evidence"] == evidence(directory),
                "Evidence changed. Inspect status and retry the interrupted command first.")
        check_checkout(directory, row)
        for invocation in row["pending"].values():
            require("token" not in invocation, "Resolve the interrupted checkpoint with resume or abandon.")
            pid = invocation["pid"]
            require(type(pid) is int and pid > 0, RECONCILE)
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            raise ValueError("Recorded process still present. Wait for exit and retry.")
        row["pending"].clear()
        clear_unstarted_review(directory, row)
        row["proof"] = None
        if decline:
            preview = row.get("preview")
            files = row["evidence"]
            require(preview and preview["token"] == decline
                    and preview["snapshot"] == design.digest(files)
                    and row.get("review_pending") == files.get("active.json", "")
                    and decline + "/state.json" not in files,
                    "Expected the exact unstarted reviewed preview. Review again if necessary.")
            review = object_at(directory / "latest-design.json")
            approvals = object_at(directory / "approvals.json")
            _, receipt = stages.applicable(root, directory, approvals["interview"])
            require(receipt == [approvals[k] for k in ("map", "roadmap", "interview")]
                    and design.digest(receipt) == preview["approvals"]
                    and review == dict(key=preview["slot"], command="preview", base=e.head(root))
                    and design.evidence(directory, preview["slot"])["verdict"] == "pass", RECONCILE)
            row["declined"] = preview["snapshot"]
            del row["review_pending"], row["preview"]
        # A dead invocation is distinct from an idle project. Approvals,
        # reviews and checkpoints still have to pass the normal observation.
        try:
            observe(directory, row)
        except (ValueError, KeyError, RuntimeError, FileNotFoundError):
            if decline:
                raise ValueError(RECONCILE) from None
            message = "Invocation reconciled. Outstanding work remains pinned."
        else:
            message = "Project reconciled. Project evidence retained."

        def recheck(temporary):
            require(root in check_checkout(directory, row), RECONCILE)

        write(store, records, before_replace=recheck)
        print(message)


def idle(store, trigger=None, *, retiring=()):
    """The exclusive installation guard prevents new admissions through selection."""
    try:
        environment()
        with exclusion(store):
            records = load(store)
            before = launcher.encode(records)
            requested = None
            if trigger:
                here, common = project()
                if trigger == ["init"]:
                    require(str(common) not in records and not os.path.lexists(here / ".milestone")
                            and not os.path.lexists(common), RECONCILE)
                else:
                    requested = trigger[1]
                    require(requested and str(here) in records[str(common)]["roots"], RECONCILE)
            for key, row in records.items():
                directory = Path(key)
                identity(version_path(store, row["version"]))
                try:
                    landed = observe(directory, row)
                except Exception:
                    # A positive observation of changed evidence, a worker or
                    # an unresolved checkout invalidates earlier idle proof.
                    # Mere absence cannot manufacture or erase that proof.
                    main = Path(row["path"])
                    if row["proof"] and os.path.lexists(main) and identity(main) == row["main"]:
                        original = load(store)
                        original[key]["proof"] = None
                        write(store, original, starting=True)
                    raise
                if requested and here in landed:
                    require(landed[here] and landed[here] != requested, RECONCILE)
                    groups = list(stages.reviews(here, directory))[-1][4]
                    require(any(item["id"] == requested for group in groups for item in group), RECONCILE)
                    requested = None
                if row["version"] in retiring:
                    row["version"] = selected(store).name
            require(requested is None, RECONCILE)
            if before != launcher.encode(records):
                write(store, records)
    except BlockingIOError:
        raise ValueError("Registry or project busy. Wait for exit and retry.") from None
    except Exception:
        raise ValueError(RECONCILE) from None


def absent(name, row):
    """Check only the recorded parent and immediate entries, never other trees."""
    root = Path(row["path"])
    reason = "Restore the original project and resolve outstanding work before retrying."
    require(row["ordinary"] and list(row["roots"]) == [str(root)] and not row["linked"]
            and row["roots"][str(root)] == row["main"]
            and Path(name) == root / ".git/milestone-kit",
            "A single ordinary checkout is required. Restore the original checkout.")
    require(not row["pending"] and "review_pending" not in row and row["proof"]
            and (row["proof"] == "initialized") == (not row["evidence"]), reason)
    require(row.get("private") is True,
            "Cannot forget without verified private permissions. Check group-write access "
            "on the original checkout, Git metadata and ancestors, then retry init there.")
    if row["proof"] == "initialized":
        require(not row["designs"] and not row["abandoned"], reason)
    else:
        files = row["evidence"]
        require({"approvals.json", "active.json", "latest-design.json"} <= files.keys(), reason)
        # The driver saves the active token as a JSON string without a newline.
        runs = [path.removesuffix("/state.json") for path in files if path.endswith("/state.json")]
        matches = [token for token in runs if design.digest(token) == files["active.json"]]
        require(len(matches) == 1, reason)
        active = matches[0]
        abandoned = row["abandoned"].get(active) == files[active + "/state.json"]
        require(abandoned == (row["proof"] == "abandoned"), reason)
    parent = root.parent
    unsafe = "Cannot verify the original parent. Restore its location and permissions."
    require(ancestors(root, forgetting=True) == row["parents"] and parent.resolve(strict=True) == parent
            and row["main"][0] == row["parents"][0][0] == row["common"][0] == row["identity"][0]
            and os.access(parent, os.R_OK | os.X_OK), unsafe)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(os.path.samestat(info, parent.lstat()) and info.st_mode & 0o444
                and info.st_mode & 0o111, unsafe)
        for child in os.listdir(fd):
            entry = os.stat(child, dir_fd=fd, follow_symlinks=False)
            require(not stat.S_ISDIR(entry.st_mode) or [entry.st_dev, entry.st_ino] != row["main"][:2],
                    "Project exists or may have moved. Restore the original path.")
        latest = parent.lstat()
        require(ancestors(root, forgetting=True) == row["parents"] and os.path.samestat(info, latest)
                and (info.st_ctime_ns, info.st_mtime_ns) == (latest.st_ctime_ns, latest.st_mtime_ns)
                and os.access(parent, os.R_OK | os.X_OK), unsafe)
        try:
            os.stat(root.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return info.st_ctime_ns, info.st_mtime_ns
        raise ValueError("Original path is occupied. Registration retained.")
    finally:
        os.close(fd)
