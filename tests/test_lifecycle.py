"""Installed driver boundaries, using only private local archives and scripted workers."""
from contextlib import chdir, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit import launcher, lifecycle, managed
from tests import test_pilot
from tools import release


class Lifecycle(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "client home"
        self.home.mkdir()
        self.feed = base / "feed"
        self.feed.mkdir()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                                     GIT_CONFIG_NOSYSTEM="1"))
        source = Path(__file__).resolve().parents[1]
        self.entry = managed.install(source, "managed", True, self.feed)
        self.store = launcher.store_path(self.home)
        self.version, self.files = managed.source_files(source)
        prefix, patch_number = self.version.rsplit(".", 1)
        self.next = f"{prefix}.{int(patch_number) + 1}"
        self.skill = "skills/milestone-map/SKILL.md"
        self.link = self.home / ".agents" / self.skill

    def publish(self, **changes):
        version = self.next
        files = {**self.files, "kit/VERSION": (version + "\n").encode(),
                 "CHANGELOG.md": f"## {version}\n".encode(), self.skill: b"next release", **changes}
        payload = release.archive(files, version)
        name = f"foreman-{version}.tar.gz"
        (self.feed / name).write_bytes(payload)
        url = f"https://github.com/El3ssar/foreman/releases/download/v{version}/{name}"
        asset = dict(name=name, browser_download_url=url, size=len(payload),
                     digest="sha256:" + hashlib.sha256(payload).hexdigest())
        (self.feed / "latest.json").write_text(json.dumps(
            dict(tag_name="v" + version, draft=False, prerelease=False, assets=[asset])))

    def invoke(self, *args, cwd=None, ok=True):
        result = subprocess.run([self.entry, *args], cwd=cwd or self.home, capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout.strip()

    def pilot(self):
        pilot = test_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        self.enterContext(patch.multiple(test_pilot, CLI=self.entry, CANDIDATE=self.entry))
        return pilot

    def unchanged(self):
        self.assertEqual(self.invoke("--version"), "Foreman " + self.version)
        self.assertEqual(self.link.read_bytes(), self.files[self.skill])

    def test_group_writable_project_can_run_but_cannot_be_forgotten(self):
        previous = os.umask(0o002)
        try:
            p = self.pilot()
            for path in (p.root, p.root / ".git"):
                self.assertTrue(path.stat().st_mode & 0o020)
            p.root.parent.chmod(0o2775)
            # prepare drives installed init, map and roadmap approvals and review.
            p.cli(*p.prepare("one"))
            state = p.status()
            self.assertEqual(p.git("show", state["ref"] + ":one"), "initial")
            self.assertEqual(p.log.read_text().splitlines().count("coder one"), 1)
            p.git("merge", "--ff-only", state["ref"])
            p.cli("init")
        finally:
            os.umask(previous)
        self.publish()
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)
        # Restoring the parent alone cannot confer trust on deleted Git metadata.
        p.root.parent.chmod(0o700)
        shutil.rmtree(p.root)
        row, = self.listing()
        self.assertIn("group-write", row["reason"])
        code, output, sent = self.confirm(row["id"])
        self.assertNotEqual(code, 0)
        self.assertFalse(sent, output)
        self.assertEqual(self.listing(), [row])
        self.invoke("uninstall", ok=False)

    def test_group_writable_parent_after_consent_blocks_forget(self):
        p = self.pilot()
        p.cli("init")
        row, = self.listing()
        shutil.rmtree(p.root)
        code, output, sent = self.confirm(row["id"], during=lambda _: p.root.parent.chmod(0o2775))
        self.assertTrue(sent, output)
        self.assertNotEqual(code, 0)
        self.assertIn("group-writable ancestor", self.listing()[0]["reason"])

    def test_interview_requires_approved_successor_and_actual_landing(self):
        p = self.pilot()
        original = p.cli

        def two_rows(*args, **kwargs):
            if args == ("roadmap",):
                with (p.root / ".milestone/roadmap.toml").open("a") as out:
                    out.write('\n[[milestones]]\nid="next"\ngoal="Continue"\nareas=["example"]\n')
                self.publish()
                original("interview", "next", ok=False)
                self.unchanged()
            return original(*args, **kwargs)

        with patch.object(p, "cli", two_rows):
            run = p.prepare("one")
        self.unchanged()
        self.invoke("update", ok=False)
        p.cli(*run)
        state = p.status()
        self.assertEqual(p.git("show", state["ref"] + ":one"), "initial")
        self.invoke("update", ok=False)
        calls = p.log.read_bytes()
        p.git("merge", "--ff-only", state["ref"])
        p.cli("interview", "pilot")
        p.cli("interview", "unknown", ok=False)
        self.unchanged()
        p.cli("interview", "next")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)
        self.assertEqual(self.link.read_bytes(), b"next release")
        self.assertEqual(p.log.read_bytes(), calls)
        self.invoke("rollback", ok=False)

    def test_offline_observation_and_moved_project(self):
        p = self.pilot()
        p.cli("init")
        self.publish()
        before = {f: f.read_bytes() for f in self.store.glob("*.json")}
        for args in (["status", "--json"], ["report", "--json"], ["wait", "--json"],
                     ["delegate", "testing", "--json"], ["interview", "--help"]):
            p.cli(*args)
        self.unchanged()
        self.assertEqual(before, {f: f.read_bytes() for f in self.store.glob("*.json")})
        moved = p.root.rename(p.root.with_name("moved"))
        self.invoke("update", ok=False)
        moved.rename(p.root)
        (self.store / "registry.json").write_bytes(b"{}\n")
        self.invoke("update", ok=False)
        self.invoke("uninstall", ok=False)
        self.unchanged()

    def test_removed_linked_tree_needs_verified_surviving_checkout(self):
        p = self.pilot()
        p.git("commit", "--allow-empty", "-qm", "Base")
        sibling = p.root.parent / "temporary tree"
        p.git("worktree", "add", "-q", "--detach", sibling)
        self.invoke("init", cwd=sibling)
        p.git("worktree", "remove", "--force", sibling)
        self.publish()
        self.invoke("update", ok=False)
        self.unchanged()
        p.cli("init")
        self.invoke("update")
        records = launcher.unseal(self.store / "registry.json")
        self.assertEqual(list(next(iter(records.values()))["roots"]), [str(p.root)])
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)

    def test_moved_linked_tree_is_not_retired(self):
        p = self.pilot()
        p.cli("init")
        p.git("add", ".")
        p.git("commit", "-qm", "Map")
        sibling = p.root.parent / "temporary tree"
        p.git("worktree", "add", "-q", "--detach", sibling)
        self.invoke("init", cwd=sibling)
        p.git("worktree", "move", sibling, p.root.parent / "moved")
        self.publish()
        self.invoke("update", ok=False)
        self.invoke("uninstall", ok=False)
        self.unchanged()
        p.git("worktree", "move", p.root.parent / "moved", sibling)
        self.invoke("update")

    def test_driver_error_keeps_traceback(self):
        driver = self.files["kit/cli.py"] + b"""
_original = main
def main():
    if "status" in __import__("sys").argv:
        raise KeyError("driver failure")
    return _original()
"""
        self.publish(**{"kit/cli.py": driver})
        self.invoke("update")
        result = subprocess.run([self.entry, "status"], cwd=self.home, capture_output=True,
                                text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Traceback", result.stderr)
        self.assertIn("KeyError: 'driver failure'", result.stderr)
        self.assertNotIn("restore from backup", result.stderr)

    def test_killed_during_staging_then_retry(self):
        self.publish()
        script = """
import os
from kit import launcher, lifecycle, managed
home = launcher.home_directory()
with launcher.guard(home, exclusive=True):
    root, config = launcher.verify(home, managed.FILES, managed.assets.SKILLS)
    lifecycle.self_test = lambda *_: os._exit(73)
    lifecycle.change(home, root, config)
"""
        result = subprocess.run([sys.executable, "-B", "-c", script],
                                cwd=Path(__file__).resolve().parents[1], timeout=60)
        self.assertEqual(result.returncode, 73)
        self.unchanged()
        self.assertTrue(list((self.store / "versions").glob(".stage-*")))
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)
        self.assertFalse(list(self.store.rglob(".stage-*")))
        self.invoke("uninstall")

    def test_two_generations_and_exact_uninstall(self):
        p = self.pilot()
        p.cli("init")
        evidence = p.root / ".git/milestone-kit"
        note = p.root / ".milestone/capabilities.toml"
        before = note.read_bytes()
        foreign = self.link.parent.parent / "external"
        foreign.write_text("owner")
        links = launcher.links(self.home, "managed", managed.assets.SKILLS)
        self.publish()
        self.invoke("update")
        previous = self.next
        prefix, number = previous.rsplit(".", 1)
        self.next = f"{prefix}.{int(number) + 1}"
        self.publish()
        self.invoke("update")
        self.assertEqual(set(os.listdir(self.store / "versions")), {previous, self.next})
        self.invoke("rollback")
        self.assertEqual(self.invoke("--version"), "Foreman " + previous)
        self.invoke("uninstall")
        for path in [*links, self.store, self.entry]:
            self.assertFalse(os.path.lexists(path), path)
        self.assertEqual(foreign.read_text(), "owner")
        self.assertTrue(evidence.is_dir())
        self.assertEqual(note.read_bytes(), before)

    def test_interrupted_pruning_resumes_before_rollback(self):
        self.publish()
        self.invoke("update")
        previous = self.next
        prefix, number = previous.rsplit(".", 1)
        self.next = f"{prefix}.{int(number) + 1}"
        self.publish()
        retired = launcher.version_path(self.store, self.version)
        unlink = Path.unlink

        def interrupt(path):
            unlink(path)
            if path.is_relative_to(retired):
                raise KeyboardInterrupt

        with launcher.guard(self.home, exclusive=True), patch.object(Path, "unlink", interrupt):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with self.assertRaises(KeyboardInterrupt):
                lifecycle.change(self.home, root, config)
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)
        self.invoke("rollback")
        self.assertEqual(self.invoke("--version"), "Foreman " + previous)
        self.assertFalse(retired.exists())

    def test_unrecorded_scratch_named_and_preserved(self):
        scratch = self.store / (".record-" + "0" * 32)
        scratch.write_text("owner")
        result = subprocess.run([self.entry, "uninstall"], cwd=self.home, capture_output=True,
                                text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(scratch), result.stderr)
        self.assertEqual(scratch.read_text(), "owner")
        self.unchanged()

    def test_late_uninstall_edit_survives_without_recovery_marker(self):
        unlink = Path.unlink
        with launcher.guard(self.home, exclusive=True):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            edited = root / self.skill

            def late_edit(path):
                unlink(path)
                if path == self.entry:
                    edited.chmod(0o600)
                    edited.write_text("owner")
                    edited.chmod(0o400)

            with patch.object(Path, "unlink", late_edit), self.assertRaisesRegex(ValueError, "move"):
                lifecycle.uninstall(self.home, root, config)
        self.assertEqual(edited.read_text(), "owner")
        self.assertFalse((self.store / "removing.json").exists())

    def test_sealed_release_rename_and_retry(self):
        self.publish()
        target = launcher.version_path(self.store, self.next)
        rename = os.rename
        attempts = []

        def publish(source, destination):
            self.assertEqual(destination, target)
            self.assertEqual(source.parent, target.parent)
            self.assertEqual(source.stat().st_mode & 0o777, 0o500)
            attempts.append(source)
            if len(attempts) == 1:
                raise PermissionError("publication interrupted")
            return rename(source, destination)

        with launcher.guard(self.home, exclusive=True):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with patch.object(os, "rename", publish):
                with self.assertRaisesRegex(PermissionError, "publication interrupted"):
                    lifecycle.change(self.home, root, config)
                self.assertEqual(list(target.parent.iterdir()), [root])
                self.assertEqual(launcher.selected(self.store), root)
                lifecycle.change(self.home, root, config)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)
        self.assertEqual(self.link.read_bytes(), b"next release")

    def test_validation_switch_failure_and_previous_integrity(self):
        self.publish(**{"kit/cli.py": b"raise RuntimeError()"})
        self.invoke("update", ok=False)
        self.unchanged()
        self.publish()
        original = os.replace

        def fail_switch(source, target):
            if target == self.store / "current":
                raise OSError("interrupted switch")
            original(source, target)

        with launcher.guard(self.home, exclusive=True), patch.object(os, "replace", fail_switch):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with self.assertRaisesRegex(OSError, "interrupted switch"):
                lifecycle.change(self.home, root, config)
        self.unchanged()
        self.invoke("update")
        old = root / self.skill
        old.chmod(0o600)
        old.write_bytes(b"preserve me")
        old.chmod(0o400)
        self.invoke("rollback", ok=False)
        self.invoke("uninstall", ok=False)
        self.assertEqual(old.read_bytes(), b"preserve me")
        self.assertEqual(self.link.read_bytes(), b"next release")

    def test_interrupted_uninstall_and_foreign_link(self):
        link = self.link.parent
        owner = launcher.record(self.store / "owner.json")
        with managed.changes() as changes:
            changes.write(self.store / "removing.json",
                          launcher.encode(dict(owner=launcher.digest(launcher.encode(owner)))))
        link.unlink()
        self.unchanged()
        link.unlink()
        link.symlink_to(self.feed)
        self.invoke("uninstall", ok=False)
        self.assertEqual(link.readlink(), self.feed)

    def test_retarget_during_uninstall_restores_only_missing_links(self):
        unlink = Path.unlink
        with launcher.guard(self.home, exclusive=True):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            links = launcher.links(self.home, config["mode"], managed.assets.SKILLS)
            first, second, *_ = links

            def retarget(path):
                unlink(path)
                if path == first:
                    unlink(second)
                    second.symlink_to(self.feed)

            with patch.object(Path, "unlink", retarget), self.assertRaisesRegex(ValueError, "link"):
                lifecycle.uninstall(self.home, root, config)
        self.assertEqual(first.readlink(), links[first])
        self.assertEqual(second.readlink(), self.feed)
        self.assertFalse((self.store / "removing.json").exists())
        self.invoke("--version", ok=False)
        second.unlink()
        second.symlink_to(links[second])
        self.unchanged()

    @contextmanager
    def held_review(self, p):
        with socket.socket(socket.AF_UNIX) as barrier:
            with chdir(p.root.parent):
                barrier.bind("gate")
            barrier.settimeout(45)
            barrier.listen()
            restore = p.script_reviewer(f"""
if name == 'one':
    import os, socket
    os.chdir({str(p.root.parent)!r})
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(60)
        client.connect("gate")
        client.recv(1)
""")
            run = p.prepare("one")
            with subprocess.Popen([self.entry, *run], cwd=p.root, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as driver:
                try:
                    with barrier.accept()[0] as peer:
                        yield driver, peer
                finally:
                    restore()
                    if driver.poll() is None:
                        driver.kill()

    def test_pause_concurrent_init_and_resume(self):
        p = self.pilot()
        with self.held_review(p) as (driver, peer):
            self.publish()
            other = self.home / "other"
            subprocess.run(["git", "init", "-q", other], check=True)
            self.invoke("init", cwd=other)
            self.invoke("update", ok=False)
            p.cli("pause")
            peer.sendall(b"G")
            driver.wait(timeout=60)
        self.assertEqual(p.status()["phase"], "paused")
        self.assert_pin_survives_disconnect(p)
        self.invoke("update", ok=False)
        self.unchanged()
        p.cli("resume")
        self.assertEqual(p.git("show", p.status()["ref"] + ":one"), "initial")
        self.assertEqual(p.log.read_text().splitlines().count("coder one"), 1)

    def test_dead_driver_releases_guard_but_retains_pin(self):
        p = self.pilot()
        with self.held_review(p) as (driver, peer):
            driver.kill()
            driver.wait(timeout=10)
            with launcher.guard(self.home, exclusive=True):
                pass
            self.publish()
            self.invoke("update", ok=False)
            self.invoke("uninstall", ok=False)
            self.assert_pin_survives_disconnect(p)
            peer.sendall(b"G")
        self.invoke("update", ok=False)
        self.unchanged()

    def test_map_approval_survives_worktree_and_crash_boundary(self):
        p = self.pilot()
        p.cli("init")
        (p.root / ".milestone/capabilities.toml").write_text('[areas]\na="First"\n')
        p.git("add", ".")
        p.git("commit", "-qm", "Map")
        sibling = p.root.parent / "sibling"
        p.git("worktree", "add", "-q", "--detach", sibling)
        token = self.invoke("map", cwd=sibling).split()[-1]
        self.invoke("approve", "map", token, cwd=sibling)
        self.publish()
        self.invoke("update", ok=False)
        self.invoke("uninstall", ok=False)
        receipt = p.root / ".git/milestone-kit/approvals.json"
        receipt.unlink()
        self.invoke("update", ok=False)
        p.cli("init", ok=False)
        self.unchanged()

    def test_idleness_rechecked_after_retrieval(self):
        p = self.pilot()
        p.cli("init")
        self.publish()
        fetch = lifecycle.feed.fetch

        def while_downloading(*args):
            result = fetch(*args)
            (p.root / ".git/milestone-kit/child-123").touch()
            return result

        with launcher.guard(self.home, exclusive=True), patch.object(lifecycle.feed, "fetch", while_downloading):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with self.assertRaisesRegex(ValueError, "idleness"):
                lifecycle.change(self.home, root, config)
        self.unchanged()

    def test_crash_after_rollback_commit_keeps_pin(self):
        self.publish()
        self.invoke("update")
        original = os.replace

        def interrupt(source, target):
            original(source, target)
            if target == self.store / "current":
                raise KeyboardInterrupt

        with launcher.guard(self.home, exclusive=True), patch.object(os, "replace", interrupt):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with self.assertRaises(KeyboardInterrupt):
                lifecycle.change(self.home, root, config, rollback=True)
        self.pilot().cli("init")
        self.unchanged()
        self.invoke("update")
        self.assertEqual(self.link.read_bytes(), b"next release")

    def test_production_failure_rate_limit_and_disable_are_offline(self):
        other = self.home.parent / "empty home"
        other.mkdir()
        source = Path(__file__).resolve().parents[1]
        p = self.pilot()
        with patch.dict(os.environ, HOME=str(other)), chdir(p.root):
            managed.install(source, "managed", True)
            with launcher.guard(other, exclusive=True), patch.object(
                    lifecycle.feed, "fetch", side_effect=lifecycle.feed.Unavailable()) as fetch:
                root, config = launcher.verify(other, managed.FILES, managed.assets.SKILLS)
                for _ in range(2):
                    lifecycle.automatic(other, root, config, ["init"])
                lifecycle.manual(other, root, config, ["update", "--disable-auto"])
                fetch.assert_called_once_with(self.version, None)
                self.assertFalse(launcher.record(launcher.store_path(other) / "owner.json")["auto_update"])

    def listing(self):
        return json.loads(self.invoke("forget", "--list", "--json"))["projects"]

    def confirm(self, key, *, command=None, during=None):
        from tools.forget_contract import terminal
        phrase = "FORGET " + key
        return terminal(command or [self.entry, "forget", key], self.home, phrase, phrase, during)

    def assert_pin_survives_disconnect(self, p):
        row = next(r for r in self.listing() if r["path"] == str(p.root))
        saved = (self.store / "registry.json").read_bytes()
        with tempfile.TemporaryDirectory(dir=p.root.parent) as tmp:
            parked = p.root.rename(Path(tmp) / "saved")
            try:
                code, output, sent = self.confirm(row["id"])
                self.assertNotEqual(code, 0)
                self.assertFalse(sent, output)
                self.assertEqual(saved, (self.store / "registry.json").read_bytes())
            finally:
                parked.rename(p.root)

    def test_held_work_requires_resolution_before_retirement(self):
        p = self.pilot()
        restore = p.script_reviewer("if name == 'ask': verdict = 'blocked'")
        p.cli(*p.prepare("ask"), ok=False)
        restore()
        self.assertIn("ask", p.status()["questions"])
        self.assert_pin_survives_disconnect(p)
        p.cli("resume", "--answer", "ask", "Keep initial")
        self.assertEqual(p.log.read_text().splitlines().count("coder ask"), 1)
        self.assert_pin_survives_disconnect(p)

    def test_terminal_escaping_atomic_failure_and_retry(self):
        p = self.pilot()
        root = p.root.rename(p.root.with_name("FORGET pretend\x1b[2J"))
        self.invoke("init", cwd=root)
        row, = self.listing()
        self.assertEqual(row["path"], str(root))
        shutil.rmtree(root)
        path = self.store / "registry.json"
        saved = path.read_bytes()
        script = """
import os, sys
sys.path.insert(0, sys.argv.pop(1))
from kit import launcher, assets
replace = os.replace
def fail(source, target):
    if target.name == "registry.json":
        raise OSError("disk full")
    replace(source, target)
os.replace = fail
sys.exit(launcher.launch(assets.RUNTIME_FILES, assets.SKILLS))
"""
        command = [sys.executable, "-IBS", "-c", script, launcher.selected(self.store),
                   self.entry, "forget", row["id"]]
        code, output, sent = self.confirm(row["id"], command=command)
        self.assertTrue(sent, output)
        self.assertNotEqual(code, 0)
        self.assertNotIn("\x1b", output)
        self.assertNotIn("FORGET pretend", output)
        self.assertEqual(path.read_bytes(), saved)
        self.assertFalse(list(self.store.glob(".record-*")))
        self.assertEqual(self.confirm(row["id"])[0], 0)
        self.assertEqual(self.listing(), [])
        subprocess.run(["git", "init", "-q", root], check=True)
        self.invoke("init", cwd=root)
        self.assertNotEqual(self.listing()[0]["id"], row["id"])
        shutil.rmtree(root)
        self.assertNotEqual(self.confirm(row["id"])[0], 0)

    def test_confirmation_does_not_exclude_a_start_or_erase_it(self):
        p = self.pilot()
        p.cli("init")
        row, = self.listing()
        other = self.home / "other"
        subprocess.run(["git", "init", "-q", other], check=True)
        shutil.rmtree(p.root)
        code, output, sent = self.confirm(row["id"], during=lambda _: self.invoke("init", cwd=other))
        self.assertTrue(sent, output)
        self.assertNotEqual(code, 0)
        self.assertEqual({r["path"] for r in self.listing()}, {str(other), str(p.root)})
        self.assertEqual(self.confirm(row["id"])[0], 0)
        self.assertEqual([r["path"] for r in self.listing()], [str(other)])

    def test_duplicate_untrusted_and_replayed_receipts(self):
        p = self.pilot()
        p.cli("init")
        row, = self.listing()
        path = self.store / "registry.json"
        idle = path.read_bytes()
        (p.root / ".milestone/capabilities.toml").write_text('[areas]\na="First"\n')
        p.cli("approve", "map", p.cli("map").split()[-1])
        shutil.rmtree(p.root)
        approved = path.read_bytes()
        self.assertNotEqual(self.confirm(row["id"])[0], 0)
        forged = launcher.unseal(path)
        key = next(iter(forged))
        forged[key]["proof"] = "initialized"
        forged[key]["evidence"] = {}
        forged[key + "-duplicate"] = forged[key]
        for data in (idle, launcher.encode(managed.sealed(forged)), approved[:-2]):
            path.write_bytes(data)
            self.assertNotEqual(self.confirm(row["id"])[0], 0)
            self.assertEqual(path.read_bytes(), data)
        path.write_bytes(approved)
        self.invoke("uninstall", ok=False)

    def test_disconnected_parent_substitute_and_pending_switch(self):
        p = self.pilot()
        p.cli("init")
        row, = self.listing()
        moved = p.root.rename(p.root.with_name("parked"))
        p.root.symlink_to(moved)
        self.assertNotEqual(self.confirm(row["id"])[0], 0)
        p.root.unlink()
        self.assertNotEqual(self.confirm(row["id"])[0], 0)
        shutil.rmtree(moved)
        parent = p.root.parent
        saved = parent.rename(parent.with_name(parent.name + "-saved"))
        try:
            parent.mkdir()
            self.assertNotEqual(self.confirm(row["id"])[0], 0)
        finally:
            parent.rmdir()
            saved.rename(parent)
        history = self.store / "history.json"
        original = history.read_bytes()
        state = launcher.unseal(history)
        state["cleanup"] = dict(version=self.next)
        history.write_bytes(launcher.encode(managed.sealed(state)))
        self.assertNotEqual(self.confirm(row["id"])[0], 0)
        self.assertEqual(history.read_bytes(), launcher.encode(managed.sealed(state)))
        history.write_bytes(original)
        self.assertEqual(self.confirm(row["id"])[0], 0)

    def test_interrupted_invocation_cannot_be_settled_by_another_init(self):
        from types import SimpleNamespace
        from kit import registry
        p = self.pilot()
        p.cli("init")
        with chdir(p.root), launcher.guard(self.home):
            with self.assertRaises(KeyboardInterrupt):
                with registry.participate(launcher.selected(self.store), SimpleNamespace(command="init")):
                    p.cli("init")
                    raise KeyboardInterrupt
        row, = self.listing()
        self.assertEqual(len(next(iter(launcher.unseal(self.store / "registry.json").values()))["pending"]), 1)
        shutil.rmtree(p.root)
        self.assertNotEqual(self.confirm(row["id"])[0], 0)

    def test_registration_is_private_after_delivery(self):
        p = self.pilot()
        capture = p.root.parent / "prompts"
        for script in map(Path, p.providers[1::2]):
            script.write_text(script.read_text().replace(
                "prompt = sys.stdin.read()",
                f"prompt = sys.stdin.read()\nwith open({str(capture)!r}, 'a') as out: out.write(prompt)"))
        p.cli(*p.prepare("one"))
        row, = self.listing()
        state = p.status()
        self.assertEqual(p.git("show", state["ref"] + ":one"), "initial")
        logs = list((p.root / ".git/milestone-kit").rglob("*.log"))
        for text in [p.cli("report"), p.cli("report", "--json"), capture.read_text(),
                     p.log.read_text(), *(path.read_text() for path in logs)]:
            self.assertNotIn(row["id"], text)
            self.assertNotIn(row["path"], text)
        p.git("merge", "--ff-only", state["ref"])
        p.cli("init")
        shutil.rmtree(p.root)
        self.assertEqual(self.confirm(row["id"])[0], 0)

    def test_return_after_temporary_registry_write_cancels_consent(self):
        p = self.pilot()
        p.cli("init")
        row, = self.listing()
        shutil.rmtree(p.root)
        saved = (self.store / "registry.json").read_bytes()
        script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
project = Path(sys.argv.pop(1))
from kit import launcher, assets, managed
write = managed.Changes.write
def restore(self, path, *args):
    write(self, path, *args)
    if path.name.startswith(".record-"):
        project.mkdir()
managed.Changes.write = restore
sys.exit(launcher.launch(assets.RUNTIME_FILES, assets.SKILLS))
"""
        command = [sys.executable, "-IBS", "-c", script, launcher.selected(self.store),
                   p.root, self.entry, "forget", row["id"]]
        code, output, sent = self.confirm(row["id"], command=command)
        self.assertTrue(sent, output)
        self.assertNotEqual(code, 0)
        self.assertTrue(p.root.is_dir())
        self.assertEqual((self.store / "registry.json").read_bytes(), saved)
        self.assertFalse(list(self.store.glob(".record-*")))

    def test_crash_inside_extraction_recovers_only_recorded_files(self):
        self.publish()
        script = """
import os
from kit import launcher, lifecycle, managed
home = launcher.home_directory()
def interrupt(archive, version, destination):
    destination.mkdir(mode=0o700)
    (destination / managed.assets.package_name(version)).mkdir(mode=0o700)
    os._exit(73)
with launcher.guard(home, exclusive=True):
    root, config = launcher.verify(home, managed.FILES, managed.assets.SKILLS)
    managed.assets.stage = interrupt
    lifecycle.change(home, root, config)
"""
        result = subprocess.run([sys.executable, "-B", "-c", script],
                                cwd=Path(__file__).resolve().parents[1], timeout=60)
        self.assertEqual(result.returncode, 73)
        self.unchanged()
        scratch, = self.store.glob(".stage-*")
        extra = scratch / "owner"
        extra.write_text("untouched")
        self.invoke("update", ok=False)
        self.assertEqual(extra.read_text(), "untouched")
        extra.unlink()
        self.invoke("update")
        self.assertFalse(scratch.exists())
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)

    def test_crash_after_approval_write_retains_invocation_and_version(self):
        p = self.pilot()
        p.cli("init")
        (p.root / ".milestone/capabilities.toml").write_text('[areas]\na="First"\n')
        token = p.cli("map").split()[-1]
        script = """
import os, sys
sys.path.insert(0, sys.argv.pop(1))
from kit import assets, engine, launcher
save = engine.save
def interrupt(path, data):
    save(path, data)
    if path.name == "approvals.json":
        os._exit(73)
engine.save = interrupt
sys.exit(launcher.launch(assets.RUNTIME_FILES, assets.SKILLS))
"""
        result = subprocess.run([sys.executable, "-IBS", "-c", script, launcher.selected(self.store),
                                 self.entry, "approve", "map", token], cwd=p.root, timeout=60)
        self.assertEqual(result.returncode, 73)
        self.assertEqual(json.loads((p.root / ".git/milestone-kit/approvals.json").read_text())["map"], token)
        p.cli("init")
        self.publish()
        self.invoke("update", ok=False)
        self.unchanged()
        self.assert_pin_survives_disconnect(p)
        item, = launcher.unseal(self.store / "registry.json").values()
        pending, = item["pending"].values()
        self.assertEqual(pending["command"], "approve")
        self.assertEqual(item["version"], self.version)
        p.cli("reconcile")
        reconciled, = launcher.unseal(self.store / "registry.json").values()
        self.assertEqual(reconciled["pending"], {})
        self.assertEqual(reconciled["evidence"], item["evidence"])
        self.invoke("update", ok=False)
        self.unchanged()
        p.cli(*p.prepare("one"))
        p.git("merge", "--ff-only", p.status()["ref"])
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)

    def test_dead_init_needs_explicit_reconciliation_before_update(self):
        p = self.pilot()
        # Automatic admission reloads kit under the shared lifetime guard.
        # Inject the crash into the runtime that actually executes init.
        script = """
import os, sys
sys.path.insert(0, sys.argv.pop(1))
from kit import assets, launcher
runtime = launcher.runtime
def instrument(*args):
    lifecycle, root, config = runtime(*args)
    init = lifecycle.cli.plan.init
    def interrupt(project):
        init(project)
        os._exit(73)
    lifecycle.cli.plan.init = interrupt
    return lifecycle, root, config
launcher.runtime = instrument
sys.exit(launcher.launch(assets.RUNTIME_FILES, assets.SKILLS))
"""
        result = subprocess.run([sys.executable, "-IBS", "-c", script, launcher.selected(self.store),
                                 self.entry, "init"], cwd=p.root, timeout=60)
        self.assertEqual(result.returncode, 73)
        self.assertTrue((p.root / ".milestone/capabilities.toml").is_file())
        row, = launcher.unseal(self.store / "registry.json").values()
        pending, = row["pending"].values()
        self.assertEqual(pending["command"], "init")
        self.assertIsNone(row["proof"])
        p.cli("init")
        self.publish()
        self.invoke("update", ok=False)
        self.unchanged()
        p.cli("reconcile")
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)

    def test_reconcile_refuses_live_pid_and_changed_evidence(self):
        from types import SimpleNamespace
        from kit import registry
        p = self.pilot()
        p.cli("init")
        with chdir(p.root), launcher.guard(self.home):
            with registry.participate(launcher.selected(self.store), SimpleNamespace(command="init")) as result:
                result.append(130)
        saved = (self.store / "registry.json").read_bytes()
        p.cli("reconcile", ok=False)
        with chdir(p.root), launcher.guard(self.home, exclusive=True), patch.object(
                registry.os, "kill", side_effect=ProcessLookupError):
            path = p.root / ".git/milestone-kit/approvals.json"
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Evidence changed"):
                registry.reconcile(launcher.selected(self.store))
        self.assertEqual((self.store / "registry.json").read_bytes(), saved)

    def test_preview_rejected_before_review_leaves_empty_init_idle(self):
        p = self.pilot()
        p.cli("init")
        p.cli("preview", "--review-design", ok=False)
        self.publish()
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)

    def test_decline_exact_unstarted_review_preserves_evidence(self):
        p = self.pilot()
        token = p.prepare("one")[-1]
        self.publish()
        self.invoke("update", ok=False)
        directory = p.root / ".git/milestone-kit"
        saved = {path: path.read_bytes() for path in directory.rglob("*.json")}
        reviews = p.root.parent / "design-events"
        calls = reviews.read_bytes()
        p.cli("reconcile", "--decline-review", "0" * 16, ok=False)
        self.invoke("update", ok=False)
        p.cli("reconcile", "--decline-review", token)
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)
        self.assertEqual(reviews.read_bytes(), calls)
        self.assertFalse(p.log.exists())
        self.assertEqual(saved, {path: path.read_bytes() for path in directory.rglob("*.json")})

    def test_busy_registry_and_interrupted_key_rotation(self):
        from kit import registry
        p = self.pilot()
        p.cli("init")
        with registry.exclusion(self.store):
            with self.assertRaisesRegex(ValueError, "busy"):
                registry.idle(self.store)
        state = launcher.unseal(self.store / "history.json")
        state["keys"].append(os.urandom(32).hex())
        lifecycle.save(self.store, state)
        self.publish()
        self.invoke("update")
        self.assertEqual(self.invoke("--version"), "Foreman " + self.next)

    def test_rate_limit_skips_registry_scan(self):
        with launcher.guard(self.home, exclusive=True):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with patch.object(lifecycle.registry, "idle") as idle, patch.object(
                    lifecycle.feed, "fetch", return_value=None) as fetch:
                for _ in range(2):
                    lifecycle.change(self.home, root, dict(config, feed=None), trigger=["init"])
                idle.assert_called_once_with(self.store, ["init"])
                fetch.assert_called_once_with(self.version, None)

    def test_clock_rollback_allows_one_new_check(self):
        with launcher.guard(self.home, exclusive=True):
            root, config = launcher.verify(self.home, managed.FILES, managed.assets.SKILLS)
            with patch.object(lifecycle.registry, "idle"), patch.object(
                    lifecycle.feed, "fetch", return_value=None) as fetch, patch.object(
                    lifecycle.time, "time", side_effect=[200000, 100000, 100001]):
                for _ in range(3):
                    lifecycle.change(self.home, root, dict(config, feed=None), trigger=["init"])
                self.assertEqual(fetch.call_count, 2)

    def test_abandonment_allows_retirement_preserving_rollback_pin(self):
        self.publish()
        self.invoke("update")
        self.invoke("rollback")
        p = self.pilot()
        p.cli(*p.prepare("one"))
        state = p.status()
        self.assert_pin_survives_disconnect(p)
        p.cli("abandon", "--token", state["token"])
        row, = self.listing()
        shutil.rmtree(p.root)
        history = self.store / "history.json"
        saved = history.read_bytes()
        code, output, sent = self.confirm(row["id"])
        self.assertTrue(sent, output)
        self.assertEqual(code, 0, output)
        self.assertEqual(history.read_bytes(), saved)
        self.unchanged()
