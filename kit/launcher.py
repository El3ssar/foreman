"""Standalone bootstrap embedded in the installed command. Standard library only."""
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()


def owned(path, kind, mode=None):
    info = path.lstat()
    require(stat.S_IFMT(info.st_mode) == kind and info.st_uid == os.getuid()
            and (mode is None or stat.S_IMODE(info.st_mode) == mode)
            and (kind == stat.S_IFDIR or info.st_nlink == 1),
            f"Unexpected type, owner, links or permissions at {path}")
    return info


def read(path, mode):
    owned(path, stat.S_IFREG, mode)
    return path.read_bytes()


def record(path):
    data = read(path, 0o600)
    try:
        result = json.loads(data)
        require(isinstance(result, dict) and encode(result) == data, f"Invalid record at {path}")
    except (ValueError, RecursionError) as error:
        raise ValueError(f"Invalid record at {path}") from error
    return result


def home_directory():
    home = Path.home()
    require(home.is_absolute() and home != Path("/") and home.resolve(strict=True) == home,
            "Use an absolute HOME without symlinks")
    directory(home)
    return home


def directory(path):
    info = owned(path, stat.S_IFDIR)
    require(not info.st_mode & 0o022, f"Unsafe writable directory at {path}")


def store_path(home):
    return home / ".local/share/foreman"


def entry_path(home):
    return home / ".local/bin/milestone"


def links(home, mode, skills):
    if mode == "cli-only":
        return {}
    require(mode == "managed", "Unknown installation mode")
    return {home / client / "skills" / name: store_path(home) / "current/skills" / name
            for client in (".agents", ".claude") for name in skills}


@contextmanager
def guard(home, exclusive=False):
    """Call before selection. Mutations need fresh, nonblocking exclusion."""
    require(home == home_directory(), "Installation home changed")
    store = store_path(home)
    for path in (home / ".local", home / ".local/share"):
        directory(path)
    owned(store, stat.S_IFDIR, 0o700)
    lock = store / "lock"
    info = owned(lock, stat.S_IFREG, 0o600)
    require(info.st_size == 0, "Unexpected installation lock contents")
    with lock.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB if exclusive else fcntl.LOCK_SH)
        require(os.path.samestat(info, os.fstat(handle.fileno()))
                and os.path.samestat(info, lock.lstat()), "Installation lock changed")
        yield store


def version_path(store, version):
    require(isinstance(version, str) and re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version),
            "Invalid installed version")
    return store / "versions" / version


def selected(store):
    current = store / "current"
    owned(current, stat.S_IFLNK)
    target = os.readlink(current)
    root = version_path(store, Path(target).name)
    require(target == str(root.relative_to(store)), "Unexpected version selection")
    return root


def payload_mode(name):
    return 0o500 if name in ("milestone", "install") else 0o400


def verify_payload(root, names, *, version=None):
    """Check exact inventory before importing any installed Python code."""
    owned(root.parent, stat.S_IFDIR, 0o700)
    expected = {Path(name) for name in names} | {Path("manifest.json")}
    dirs = {parent for file in expected for parent in file.parents}
    children = {d: set() for d in dirs}
    for path in (expected | dirs) - {Path(".")}:
        children[path.parent].add(path.name)
    for d in sorted(dirs):
        owned(root / d, stat.S_IFDIR, 0o500)
        require(set(os.listdir(root / d)) == children[d], f"Unexpected contents at {root / d}")
    manifest = {name: digest(read(root / name, payload_mode(name))) for name in names}
    require(read(root / "manifest.json", 0o400) == encode(manifest)
            and (root / "kit/VERSION").read_bytes() == ((version or root.name) + "\n").encode(),
            "Invalid installed payload")
    return manifest


def verify(home, names, skills, *, recovering=False):
    store = store_path(home)
    config = record(store / "owner.json")
    directory(home / ".local/bin")
    entry = read(entry_path(home), 0o700)
    feed = config.get("feed")
    mode = config.get("mode")
    require(config.keys() == {"home", "entry", "mode", "auto_update", "feed", "links"}
            and config["home"] == str(home) and config["entry"] == digest(entry)
            and type(config["auto_update"]) is bool
            and (mode == "managed" or not config["auto_update"])
            and (feed is None or isinstance(feed, str) and Path(feed).is_absolute()),
            "Invalid installation ownership record")
    destinations = links(home, mode, skills)
    require(config["links"] == {str(p): str(t) for p, t in destinations.items()},
            "Invalid installed link inventory")
    for path, target in destinations.items():
        directory(path.parent.parent)
        directory(path.parent)
        # During recovery verify the recorded destinations and their parents
        # first. A foreign link must not prevent restoring other missing links.
        if recovering:
            continue
        owned(path, stat.S_IFLNK)
        require(os.readlink(path) == str(target), f"Changed skill link at {path}")
    root = selected(store)
    manifest = verify_payload(root, names)
    history = unseal(store / "history.json")
    require(history.get("owner") == digest(encode(dict(config, auto_update=False)))
            and (not config["auto_update"] or history.get("opted_in") is True)
            and isinstance(history.get("selections"), dict)
            and isinstance(history.get("inventory"), dict)
            and root.name in history["selections"]
            and history["inventory"].get(root.name) == digest(encode(manifest)),
            "Installation selection or configuration changed")
    return root, config


def installation(store):
    info = owned(store, stat.S_IFDIR, 0o700)
    result = [[info.st_dev, info.st_ino]]
    for path in (store / "lock", store / "registry.lock"):
        info = owned(path, stat.S_IFREG, 0o600)
        require(not info.st_size, "Invalid lock")
        result.append([info.st_dev, info.st_ino, info.st_ctime_ns])
    return [str(store), os.getuid(), *result]


def signature(data, key):
    return hmac.digest(bytes.fromhex(key), encode(data), "sha256").hex()


def unseal(path):
    item = record(path)
    if path.name == "registry.json":
        state = unseal(path.parent / "history.json")
        keys = state.get("keys")
        require(state.get("installation") == installation(path.parent)
                and isinstance(keys, list) and 1 <= len(keys) <= 2
                and all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k) for k in keys)
                and item.pop("signature", None) in [signature(item.get("data"), k) for k in keys],
                "Registry changed. Restore the matching installation records from backup.")
    require(item.keys() == {"data", "checksum"} and isinstance(item["data"], dict)
            and item["checksum"] == digest(encode(item["data"])), "Invalid installation record")
    return item["data"]


def runtime(home, names, skills):
    root, config = verify(home, names, skills)
    sys.path.insert(0, str(root))
    from kit import lifecycle
    return lifecycle, root, config


def launch(names, skills):
    sys.argv.pop(0)
    args = sys.argv[1:]
    manual = args[:1] in (["update"], ["rollback"], ["uninstall"], ["reconcile"])
    automatic = args == ["init"] or (len(args) == 2 and args[0] == "interview"
                                      and not args[1].startswith("-"))
    try:
        home = home_directory()
        require(Path(sys.argv[0]).absolute() == entry_path(home), "Unexpected Foreman entry")
        store = store_path(home)
        if args[:1] == ["forget"]:
            with guard(home):
                lifecycle, root, config = runtime(home, names, skills)
                snapshot = lifecycle.inspect_forget(home, root, config, args[1:])
            if snapshot is not None:
                lifecycle.confirm_forget(home, snapshot)
            return 0
        if manual or automatic or os.path.lexists(store / "removing.json"):
            try:
                with guard(home, exclusive=True):
                    recover_links(home, names, skills)
                    lifecycle, root, config = runtime(home, names, skills)
                    if manual:
                        return lifecycle.manual(home, root, config, args)
                    if automatic and config["auto_update"]:
                        lifecycle.automatic(home, root, config, args)
                    # Another writer can win before shared admission. Always
                    # import anew from the selection under the lifetime lock.
                    sys.path.pop(0)
                    for key in list(sys.modules):
                        if key == "kit" or key.startswith("kit."):
                            del sys.modules[key]
            except BlockingIOError:
                if manual:
                    raise ValueError("Installation busy. Wait for driver exit and retry.") from None
        with guard(home):
            lifecycle, root, config = runtime(home, names, skills)
            return lifecycle.run(root, args)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Foreman: {error}", file=sys.stderr)
        return 2


def recover_links(home, names, skills):
    """Until entry removal commits uninstall, restore any missing links."""
    store = store_path(home)
    journal = store / "removing.json"
    if not os.path.lexists(journal):
        return
    _, config = verify(home, names, skills, recovering=True)
    require(record(journal) == {"owner": digest(encode(config))},
            "Interrupted uninstall needs owner inspection")
    for path, target in links(home, config["mode"], skills).items():
        directory(path.parent.parent)
        directory(path.parent)
        if not os.path.lexists(path):
            path.symlink_to(target, target_is_directory=True)
    journal.unlink()
    # Never admit a command while a restored or pre-existing link is wrong.
    verify(home, names, skills)
