"""User installation. Lifecycle writers must hold guard(home, exclusive=True)."""
import argparse
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import shlex
import stat
import sys
import uuid

from . import assets
from .launcher import (digest, directory, encode, entry_path, guard, home_directory,
                       installation, links, payload_mode, signature, require, selected, store_path,
                       unseal, verify, verify_payload, version_path)

FILES = assets.RUNTIME_FILES


def command(files):
    bootstrap = files["kit/launcher.py"].decode()
    bootstrap += f"\nsys.exit(launch({sorted(files)!r}, {assets.SKILLS!r}))\n"
    return f"""#!/bin/sh
set -eu
for py in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$py" >/dev/null && "$py" -IBS -c 'import tomllib' 2>/dev/null; then
        exec "$py" -IBS -c {shlex.quote(bootstrap)} "$0" "$@"
    fi
done
echo 'Foreman needs Python 3.11 or newer.' >&2
exit 2
""".encode()


def source_files(source, names=assets.RUNTIME_FILES):
    files = {}
    for name in sorted(names):
        path = source / name
        for parent in Path(name).parents:
            require(stat.S_ISDIR((source / parent).lstat().st_mode), f"Invalid source directory for {name}")
        mode = path.lstat().st_mode
        require(stat.S_ISREG(mode) and bool(mode & 0o111) == (assets.file_mode(name) == 0o755),
                f"Invalid release file {name}")
        files[name] = path.read_bytes()
    version = files["kit/VERSION"].decode("ascii").strip()
    assets.check_version(files, version)
    return version, files


class Changes:
    """Track only newly created objects. Never recursively remove a tree."""
    def __init__(self):
        self.created = []

    def remember(self, path, expected=None):
        self.created.append((path, path.lstat(), expected))

    def mkdir(self, path):
        path.mkdir(mode=0o700)
        self.remember(path)
        path.chmod(0o700)

    def write(self, path, data, mode=0o600):
        with path.open("xb", buffering=0) as stream:
            info = os.fstat(stream.fileno())
            written = 0
            try:
                while written < len(data):
                    count = stream.write(memoryview(data)[written:])
                    if not count:
                        raise OSError("Incomplete installation write")
                    written += count
            finally:
                self.created.append((path, info, data[:written]))
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())

    def link(self, path, target):
        path.symlink_to(target, target_is_directory=True)
        self.remember(path, target)

    def rollback(self):
        for path, info, expected in self.created:
            if stat.S_ISDIR(info.st_mode):
                with suppress(OSError):
                    if os.path.samestat(info, path.lstat()):
                        path.chmod(0o700)
        for path, info, expected in reversed(self.created):
            with suppress(OSError):
                if not os.path.samestat(info, path.lstat()):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    path.rmdir()
                elif stat.S_ISLNK(info.st_mode):
                    if path.readlink() == expected:
                        path.unlink()
                elif path.read_bytes() == expected:
                    path.unlink()


@contextmanager
def changes():
    transaction = Changes()
    try:
        yield transaction
    except BaseException:
        transaction.rollback()
        raise


def put_payload(transaction, store, version, files, *, staging=None):
    """Create a fresh, sealed version without touching the current selection."""
    require(files.keys() == FILES, "Incomplete release inventory")
    assets.check_version(files, version)
    root = version_path(store, version)
    if staging:
        root = root.with_name(staging)
    directories = sorted({parent for name in files for parent in Path(name).parents})
    for parent in directories:
        transaction.mkdir(root / parent)
    for name, data in files.items():
        transaction.write(root / name, data, payload_mode(name))
    manifest = {name: digest(data) for name, data in files.items()}
    transaction.write(root / "manifest.json", encode(manifest), 0o400)
    for parent in reversed(directories):
        (root / parent).chmod(0o500)
    verify_payload(root, files, version=version)
    return root


def replace_record(path, data, before_replace=None):
    temporary = path.with_name(".record-" + uuid.uuid4().hex)
    with changes() as transaction:
        transaction.write(temporary, encode(data))
        if before_replace:
            before_replace(temporary)
        os.replace(temporary, path)


def sealed(data):
    return dict(data=data, checksum=digest(encode(data)))


def signed(records, key):
    return dict(sealed(records), signature=signature(records, key))


def activate(store, version, before_switch=lambda: None, *, pin=False):
    """Under exclusive guard, atomically switch both clients and command."""
    root = version_path(store, version)
    manifest = verify_payload(root, assets.RUNTIME_FILES)
    previous = selected(store)
    verify_payload(previous, assets.RUNTIME_FILES)
    # Prepare both interpretations before the atomic commit. Either side of
    # replace, current selects the corresponding complete rollback policy.
    path = store / "history.json"
    data = unseal(path)
    fingerprint = digest(encode(manifest))
    require(data["inventory"].setdefault(version, fingerprint) == fingerprint,
            "Retained release changed")
    state = data["selections"][previous.name]
    data["selections"] = {previous.name: state, version: dict(previous=previous.name, pinned=pin)}
    temp = store / (".current-" + uuid.uuid4().hex)
    require(not os.path.lexists(temp) and "switch" not in data and previous != root,
            "Resolve unfinished version change first")
    data["switch"] = dict(link=temp.name, old=previous.name, new=version)
    replace_record(path, sealed(data))
    with changes() as transaction:
        transaction.link(temp, root.relative_to(store))
        before_switch()
        require(os.readlink(temp) == str(root.relative_to(store)) and unseal(path) == data,
                "Pending selection changed")
        os.replace(temp, store / "current")
    # A crash before compaction is harmless. Never report a failed switch
    # once both clients and the runtime are already on the new release.
    del data["selections"][previous.name]
    del data["switch"]
    with suppress(OSError):
        replace_record(path, sealed(data))
    return previous.name


def preflight(home, destinations):
    missing = set()
    for path in destinations:
        for parent in reversed(path.relative_to(home).parents):
            base = home / parent
            if os.path.lexists(base):
                directory(base)
            else:
                missing.add(base)
        require(not os.path.lexists(path), f"Existing installation at {path} left intact. Resolve the name conflict first.")
    return sorted(missing)


def install(source, mode, auto_update=False, feed=None):
    home = home_directory()
    store = store_path(home)
    entry = entry_path(home)
    destinations = links(home, mode, assets.SKILLS)
    require(not auto_update or mode == "managed", "CLI-only installations cannot auto-update")
    if feed is not None:
        feed = Path(feed).resolve(strict=True)
        require(feed.is_dir(), "Expected an offline feed directory")
    version, files = source_files(source, FILES)
    script = command(files)
    config = dict(home=str(home), entry=digest(script), mode=mode, auto_update=auto_update,
                  feed=str(feed) if feed else None,
                  links={str(p): str(t) for p, t in destinations.items()})
    if os.path.lexists(store):
        with guard(home, exclusive=True):
            current, saved = verify(home, FILES, assets.SKILLS)
            unseal(store / "registry.json")
            require(saved == config and current.name == version,
                    "Existing installation differs. Use the installed lifecycle commands.")
            for path in (store / "versions").iterdir():
                if path != current:
                    verify_payload(version_path(store, path.name), FILES)
            require(verify_payload(current, FILES) == {n: digest(data) for n, data in files.items()},
                    "Existing release differs from source")
        return entry

    missing = preflight(home, [store, entry, *destinations])
    with changes() as setup:
        for parent in missing:
            setup.mkdir(parent)
        setup.mkdir(store)
        setup.write(store / "lock", b"")
        with guard(home, exclusive=True), changes() as transaction:
            transaction.mkdir(store / "versions")
            root = put_payload(transaction, store, version, files)
            transaction.write(store / "owner.json", encode(config))
            transaction.write(store / "registry.lock", b"")
            key = os.urandom(32).hex()
            transaction.write(store / "registry.json", encode(signed({}, key)))
            initial = dict(previous=None, pinned=False)
            inventory = {version: digest((root / "manifest.json").read_bytes())}
            state = dict(installation=installation(store), keys=[key],
                         inventory=inventory, selections={version: initial}, checked=0,
                         owner=digest(encode(dict(config, auto_update=False))), opted_in=auto_update)
            transaction.write(store / "history.json", encode(sealed(state)))
            transaction.link(store / "current", root.relative_to(store))
            for path, target in destinations.items():
                transaction.link(path, target)
            transaction.write(entry, script, 0o700)
            verify(home, FILES, assets.SKILLS)
    return entry


def main(source):
    parser = argparse.ArgumentParser(
        description="Install Foreman under ~/.local/share/foreman. Add ~/.local/bin to PATH to run milestone.",
        epilog="Managed skills use ~/.agents/skills and ~/.claude/skills. Use a real HOME "
               "directory with no symlink ancestors. Move conflicting legacy links aside "
               "after their active work finishes. Existing installations are never replaced.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--managed", dest="mode", action="store_const", const="managed",
                       help="install command and both clients' skills (default)")
    modes.add_argument("--cli-only", dest="mode", action="store_const", const="cli-only",
                       help="install only the command for externally managed skills")
    parser.add_argument("--feed", type=Path, help="use only this offline release directory")
    parser.add_argument("--auto-update", action="store_true", help="opt in to managed automatic updates")
    args = parser.parse_args()
    try:
        entry = install(source, args.mode or "managed", args.auto_update, args.feed)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Foreman: {error}\n")
    print(f"Installed {entry}. Add {entry.parent} to PATH.")
