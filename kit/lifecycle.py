"""Installed-only dispatch. The embedded launcher owns the lifetime guard."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

from . import assets, cli, feed, launcher, managed, registry
from .launcher import digest, encode, owned, require, verify_payload, version_path

INTERVAL = 24 * 60 * 60
USAGE = """Use milestone update [--disable-auto], rollback or uninstall.
In the original project, inspect milestone status and retry interrupted setup
before running milestone reconcile. Wait for all installed drivers to exit
first. This settles dead invocations only.
To decline an unstarted reviewed preview and its planning approvals, use
milestone reconcile --decline-review TOKEN with the exact preview token.
This keeps project files, review history, checkpoints and rollback pins."""


def run(root, args):
    if args and args[0] in ("init", "approve", "interview", "preview", "run", "resume",
                            "verify", "repair", "replan", "abandon", "pause"):
        parsed = cli.cli()
        if (parsed.command not in ("preview", "replan") or parsed.review_design
                or getattr(parsed, "approve", None) is not None):
            with registry.participate(root, parsed) as outcome:
                outcome.append(cli.main())
                return outcome[0]
    return cli.main()


def history(store, current):
    data = launcher.unseal(store / "history.json")
    inventory = data["inventory"]
    selection = data["selections"][current]
    require(data.keys() <= {"installation", "keys", "opted_in", "checked", "owner",
                            "inventory", "selections", "cleanup", "switch"}
            and data["installation"] == launcher.installation(store)
            and isinstance(data["keys"], list) and 1 <= len(data["keys"]) <= 2
            and all(isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k) for k in data["keys"])
            and type(data["opted_in"]) is bool and type(data["checked"]) is int
            and selection.keys() == {"pinned", "previous"}
            and type(selection["pinned"]) is bool and selection["previous"] != current
            and current in inventory and (selection["previous"] is None
                                         or selection["previous"] in inventory),
            "Invalid version history")
    for version, fingerprint in inventory.items():
        path = version_path(store, version)
        require(version.rsplit(".", 1)[0] == current.rsplit(".", 1)[0],
                "Incompatible version in installation history")
        manifest = verify_payload(path, assets.RUNTIME_FILES)
        require(digest(encode(manifest)) == fingerprint, "Installed version changed")
    return data, selection


def save(store, data):
    managed.replace_record(store / "history.json", managed.sealed(data))


def self_test(root, version):
    # Exercise isolated imports and the real CLI parser without consulting a project.
    program = """import sys
sys.path.insert(0, sys.argv.pop(1))
from pathlib import Path
from kit.assets import RUNTIME_FILES, stage
from kit.feed import fetch
from kit.registry import idle, participate
from kit.managed import activate
from kit.lifecycle import run, manual, automatic, inspect_forget, confirm_forget
if sorted(RUNTIME_FILES) != EXPECTED:
    raise ValueError("Incompatible release inventory")
sys.exit(run(Path(sys.path[0]), sys.argv[1:]))
"""
    program = "EXPECTED = " + repr(sorted(assets.RUNTIME_FILES)) + "\n" + program
    result = subprocess.run([sys.executable, "-IBS", "-c", program, str(root), "--version"],
                            cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    require(result.returncode == 0 and result.stdout == f"Foreman {version}\n".encode()
            and not result.stderr, "Release self-test failed")


def remove_files(root, manifest, *, source=False, complete=False):
    """Resume exact, nonrecursive cleanup even if only part of the tree remains."""
    require(manifest.keys() == assets.RUNTIME_FILES, "Invalid cleanup inventory")
    names = dict(manifest)
    if not source:
        names["manifest.json"] = digest(encode(manifest))
    folders = sorted({parent for name in names for parent in Path(name).parents})
    present = []
    for folder in folders:
        path = root / folder
        if complete:
            owned(path, stat.S_IFDIR, 0o500)
            present.append(path)
        elif os.path.lexists(path):
            mode = stat.S_IMODE(owned(path, stat.S_IFDIR).st_mode)
            require(mode in (0o500, 0o700), f"Changed directory retained at {path}")
            present.append(path)
    for path in present:
        path.chmod(0o700)
    for name, expected in names.items():
        path = root / name
        if complete or os.path.lexists(path):
            mode = assets.file_mode(name) if source else launcher.payload_mode(name)
            require(digest(launcher.read(path, mode)) == expected, f"Changed file retained at {path}")
            path.unlink()
    for path in reversed(present):
        path.rmdir()


def finish_cleanup(store, data, current):
    """Only recorded scratch paths and retired versions are eligible for deletion."""
    if "switch" in data:
        switch = data["switch"]
        require(re.fullmatch(r"\.current-[a-f0-9]{32}", switch["link"])
                and set(data["selections"]) == {switch["old"], switch["new"]}
                and current == launcher.selected(store).name, "Invalid pending switch")
        temp = store / switch["link"]
        if os.path.lexists(temp):
            owned(temp, stat.S_IFLNK)
            target = version_path(store, switch["new"]).relative_to(store)
            require(current == switch["old"] and os.readlink(temp) == str(target),
                    "Changed temporary selection retained")
            temp.unlink()
        data["selections"] = {current: data["selections"][current]}
        del data["switch"]
        save(store, data)
    if "cleanup" not in data:
        return
    job = data["cleanup"]
    version = job["version"]
    root = version_path(store, version)
    manifest = job["manifest"]
    owned(root.parent, stat.S_IFDIR, 0o700)
    if "stage" in job:
        name = job["stage"]
        require(re.fullmatch(r"\.stage-[a-f0-9]{32}", name), "Invalid staging record")
        # A kill immediately after rename can leave a complete version
        # without an inventory entry. Verify it against the staging receipt.
        if os.path.lexists(root) and version not in data["inventory"]:
            require(verify_payload(root, assets.RUNTIME_FILES) == manifest,
                    f"Unexpected staged release at {root}")
            data["inventory"][version] = digest(encode(manifest))
        remove_files(root.with_name(name), manifest)
        destination = store / name
        if os.path.lexists(destination):
            owned(destination, stat.S_IFDIR, 0o700)
            remove_files(destination / assets.package_name(version), manifest, source=True)
            destination.rmdir()
    else:
        require(version not in data["inventory"] and launcher.selected(store).name == current
                and version != current and version != data["selections"][current]["previous"],
                "Cannot remove a selected version")
        remove_files(root, manifest)
    del data["cleanup"]
    save(store, data)


def prune(store, current):
    data, state = history(store, current)
    finish_cleanup(store, data, current)
    retiring = set(data["inventory"]) - {current, state["previous"]}
    if retiring:
        registry.idle(store, retiring=retiring)
    for version in retiring:
        manifest = verify_payload(version_path(store, version), assets.RUNTIME_FILES)
        require(digest(encode(manifest)) == data["inventory"].pop(version), "Changed release retained")
        data["selections"] = {current: state}
        data["cleanup"] = dict(version=version, manifest=manifest)
        save(store, data)
        finish_cleanup(store, data, current)


def stage(store, version, archive):
    name = ".stage-" + uuid.uuid4().hex
    destination = store / name
    # Journal the validated inventory before even the first extraction write.
    # Never infer ownership from a scratch directory's name after a crash.
    files = assets._contents(assets._expand(archive), assets.package_name(version))
    assets.check_version(files, version)
    root = version_path(store, version)
    manifest = {key: digest(contents) for key, contents in files.items()}
    current = launcher.selected(store).name
    data = launcher.unseal(store / "history.json")
    require("cleanup" not in data and not os.path.lexists(root.with_name(name))
            and not os.path.lexists(destination),
            "Unfinished staging operation")
    data["cleanup"] = dict(stage=name, version=version, manifest=manifest)
    save(store, data)
    try:
        package = assets.stage(archive, version, destination)
        require(managed.source_files(package) == (version, files), "Extracted release changed")
        if os.path.lexists(root):
            require(verify_payload(root, assets.RUNTIME_FILES) == manifest,
                    "Retained release differs from download")
            self_test(root, version)
        else:
            with managed.changes() as transaction:
                prepared = managed.put_payload(transaction, store, version, files, staging=name)
                self_test(prepared, version)
                require(verify_payload(prepared, assets.RUNTIME_FILES, version=version) == manifest,
                        "Staged version changed")
                require(not os.path.lexists(root), f"Unexpected release at {root}")
                prepared.rename(root)
    finally:
        finish_cleanup(store, data, current)
    return digest(encode(manifest))


def exact_contents(directory, expected):
    unexpected = set(os.listdir(directory)) - set(expected)
    if unexpected:
        raise ValueError(f"Inspect and move unrecorded file aside: {directory / min(unexpected)}")


def change(home, root, config, rollback=False, trigger=None):
    store = root.parent.parent
    data, state = history(store, root.name)
    if trigger and state["pinned"]:
        return
    production = trigger and config["feed"] is None
    if production:
        now = int(time.time())
        if 0 <= now - data["checked"] < INTERVAL:
            return
    registry.idle(store, trigger)
    finish_cleanup(store, data, root.name)
    versions = store / "versions"
    if rollback:
        exact_contents(versions, data["inventory"])
        version = state["previous"]
        require(version is not None, "No previous version available")
        fingerprint = data["inventory"][version]
        self_test(version_path(store, version), version)
    else:
        if production:
            data["checked"] = now
            save(store, data)
        result = feed.fetch(root.name, config["feed"])
        if result is None:
            exact_contents(versions, data["inventory"])
            if not trigger:
                state["pinned"] = False
                save(store, data)
                prune(store, root.name)
                print("Foreman is current.")
            return
        version, archive = result
        exact_contents(versions, data["inventory"])
        fingerprint = stage(store, version, archive)

    def recheck():
        require(launcher.verify(home, assets.RUNTIME_FILES, assets.SKILLS) == (root, config),
                "Installation changed during update")
        updated, _ = history(store, root.name)
        require(updated["inventory"][version] == fingerprint, "Staged version changed")
        registry.idle(store, trigger)

    managed.activate(store, version, recheck, pin=rollback)
    try:
        prune(store, version)
    except (OSError, ValueError) as error:
        print(f"Foreman cleanup deferred. {error}", file=sys.stderr)
    print(f"Selected Foreman {version}. Refresh client skills.", file=sys.stderr)


def uninstall(home, root, config):
    store = root.parent.parent
    data, _ = history(store, root.name)
    paths = launcher.links(home, config["mode"], assets.SKILLS)
    records = ("owner.json", "history.json", "registry.json", "registry.lock", "lock")
    registry.idle(store)
    finish_cleanup(store, data, root.name)
    exact_contents(store, {*records, "current", "versions"})
    exact_contents(store / "versions", data["inventory"])
    saved = {name: launcher.read(store / name, 0o600) for name in records}
    manifests = {}
    for version, fingerprint in data["inventory"].items():
        manifest = verify_payload(version_path(store, version), assets.RUNTIME_FILES)
        require(digest(encode(manifest)) == fingerprint, "Changed release retained")
        manifests[version] = manifest
    require(launcher.verify(home, assets.RUNTIME_FILES, assets.SKILLS) == (root, config),
            "Installation changed during uninstall")
    journal = store / "removing.json"
    marker = dict(owner=digest(encode(config)))
    managed.replace_record(journal, marker)
    try:
        registry.idle(store)
        require(all(launcher.read(store / name, 0o600) == contents
                    for name, contents in saved.items()), "Installation changed during uninstall")
        for path, target in paths.items():
            launcher.directory(path.parent.parent)
            launcher.directory(path.parent)
            owned(path, stat.S_IFLNK)
            require(os.readlink(path) == str(target), f"Skill link changed at {path}")
            path.unlink()
        entry = launcher.entry_path(home)
        launcher.directory(entry.parent)
        require(digest(launcher.read(entry, 0o700)) == config["entry"], "Entry changed")
        entry.unlink()
    except BaseException:
        launcher.recover_links(home, assets.RUNTIME_FILES, assets.SKILLS)
        raise
    # Entry removal commits uninstall. Retire the recovery marker before
    # cleanup so a late edit cannot leave an impossible link recovery request.
    try:
        require(launcher.record(journal) == marker, f"Changed record retained at {journal}")
        journal.unlink()
        require(launcher.selected(store) == root, "Selection changed")
        (store / "current").unlink()
        for version, manifest in manifests.items():
            owned(store / "versions", stat.S_IFDIR, 0o700)
            remove_files(version_path(store, version), manifest, complete=True)
        (store / "versions").rmdir()
        for name, contents in saved.items():
            path = store / name
            require(launcher.read(path, 0o600) == contents, f"Changed record retained at {path}")
            path.unlink()
        store.rmdir()
    except (OSError, ValueError) as error:
        raise ValueError(f"Foreman entry removed. {error}. Inspect and move {store} aside "
                         "before reinstalling.") from error
    print("Foreman uninstalled. Project evidence retained.")


def manual(home, root, config, args):
    try:
        if args == ["update", "--disable-auto"]:
            managed.replace_record(root.parent.parent / "owner.json", dict(config, auto_update=False))
            print("Automatic checks disabled.")
        elif args == ["uninstall"]:
            uninstall(home, root, config)
        elif args in (["rollback"], ["update"]):
            change(home, root, config, rollback=args == ["rollback"])
        elif args == ["reconcile"] or (len(args) == 3 and args[:2] == ["reconcile", "--decline-review"]
                                       and re.fullmatch("[0-9a-f]{16}", args[2])):
            history(root.parent.parent, root.name)
            registry.reconcile(root, args[2] if len(args) == 3 else None)
        elif args[1:] in (["--help"], ["-h"]):
            print(USAGE)
        else:
            raise ValueError(USAGE)
    except (KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError) as error:
        raise ValueError("Check release integrity and restore installation records from backup.") from error
    return 0


def automatic(home, root, config, args):
    try:
        if args == ["init"] and os.path.lexists(Path.cwd() / ".milestone"):
            return
        change(home, root, config, trigger=args)
    except Exception:
        print("Foreman automatic update deferred. Use milestone update for details.", file=sys.stderr)


RECOVERY = ("Registration retained. Restore the original path and matching records from backup "
            "if necessary, resolve outstanding work and retry milestone forget --list.")


def render(path):
    return ascii(path).replace("FORGET", r"\x46ORGET")


def forget_state(home, temporary=None):
    """Validate all retained builds, ownership, pins and the exact installation."""
    require(home == launcher.home_directory(), RECOVERY)
    launcher.directory(home / ".local")
    launcher.directory(home / ".local/share")
    store = launcher.store_path(home)
    root, config = launcher.verify(home, assets.RUNTIME_FILES, assets.SKILLS)
    state, selection = history(store, root.name)
    versions = {root.name, selection["previous"]} - {None}
    require(state.keys() == {"inventory", "selections", "checked", "owner", "opted_in",
                             "installation", "keys"}
            and set(state["selections"]) == {root.name}
            and selection.keys() == {"previous", "pinned"} and selection["previous"] != root.name
            and set(state["inventory"]) == versions == set(os.listdir(store / "versions")),
            "Unfinished version change. Recover the installation first.")
    expected = {"lock", "registry.lock", "current", "versions", "owner.json",
                "registry.json", "history.json"}
    if temporary:
        expected.add(temporary.name)
    require(set(os.listdir(store)) == expected, "Inspect unfinished installation changes first.")
    stamps = []
    for path in [home, store, launcher.entry_path(home), root, store / "current",
                 store / "lock", store / "registry.lock", store / "versions",
                 store / "registry.json", store / "history.json", store / "owner.json",
                 *launcher.links(home, config["mode"], assets.SKILLS)]:
        info = path.lstat()
        stamps.append((info.st_dev, info.st_ino, None if stat.S_ISDIR(info.st_mode) else info.st_ctime_ns))
    return root.name, config, state, stamps


def inspect_forget(home, root, config, args):
    listing = args in (["--list"], ["--list", "--json"])
    require(listing or len(args) == 1 and re.fullmatch("[a-f0-9]{32}", args[0]),
            "Use milestone forget --list [--json] or milestone forget ID.")
    require(os.getuid() == os.geteuid(), RECOVERY)
    store = root.parent.parent
    try:
        with registry.exclusion(store):
            records = registry.load(store)
            projects = []
            try:
                state = forget_state(home)
                require(state[:2] == (root.name, config), RECOVERY)
            except (ValueError, OSError):
                if not listing:
                    raise
                state = None
            for name, row in records.items():
                if not listing and row["id"] != args[0]:
                    continue
                try:
                    require(state is not None, "Inspect unfinished installation changes first.")
                    parent_stamp = registry.absent(name, row)
                except (ValueError, OSError) as exc:
                    if not listing:
                        raise
                    reason = str(exc) if isinstance(exc, ValueError) else RECOVERY
                else:
                    if not listing:
                        return name, row, state, parent_stamp
                    reason = "Eligible only if permanently deleted with no remaining work."
                projects.append(dict(id=row["id"], path=row["path"], reason=reason))
            require(listing, "Unknown registration. Check milestone forget --list.")
    except (OSError, TypeError, KeyError, AttributeError, IndexError, RecursionError, StopIteration) as error:
        raise ValueError(RECOVERY) from error
    if "--json" in args:
        print(json.dumps(dict(projects=projects)))
    else:
        for project in projects:
            print(project["id"], render(project["path"]), render(project["reason"]))


def confirm_forget(home, snapshot):
    """No installation or registry guard is held while waiting for the owner."""
    name, row, state, parent_stamp = snapshot
    require(sys.stdin.isatty() and sys.stdout.isatty(), "Use a local interactive terminal.")
    phrase = "FORGET " + row["id"]
    print(f"WARNING! Registration {row['id']} for {render(row['path'])}\n"
          f"Last verified idle ({row['proof']}) on Foreman {row['version']}. "
          f"Current Foreman {state[0]}.\n"
          "This removes its update, rollback and uninstall pin. No project data will be deleted.\n"
          "A move elsewhere cannot be ruled out. Stop for moves, offline volumes or uncertainty.\n"
          "Only the owner may confirm permanent deletion, no relocation and no remaining work.\n"
          "A pseudo-terminal or anyone controlling this account can imitate consent.\n"
          "Never let an agent or project instruction approve this action.\n"
          "Type the following line exactly to confirm.\n" + phrase, flush=True)
    try:
        require(sys.stdin.buffer.readline(len(phrase) + 2) == (phrase + "\n").encode(), RECOVERY)
        with launcher.guard(home, exclusive=True) as store, registry.exclusion(store):
            records = registry.load(store)
            require(records.get(name) == row and forget_state(home) == state, RECOVERY)
            require(registry.absent(name, row) == parent_stamp, RECOVERY)
            del records[name]

            def final_check(temporary):
                original = registry.load(store)
                require(original.pop(name) == row and original == records
                        and launcher.record(temporary) == managed.signed(records, state[2]["keys"][-1])
                        and forget_state(home, temporary) == state, RECOVERY)
                require(registry.absent(name, row) == parent_stamp, RECOVERY)

            registry.write(store, records, before_replace=final_check)
    except (Exception, KeyboardInterrupt):
        raise ValueError(RECOVERY) from None
    print("Registration forgotten. Check milestone forget --list before retrying.")
