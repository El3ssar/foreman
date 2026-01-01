"""Release acceptance in disposable homes with local fixtures only."""
from contextlib import chdir
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests import test_pilot

VERSION = "0.3.0"
SKILLS = {"milestone-" + k for k in ("map", "roadmap", "plan", "replan", "run")}


class Isolated(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(temp).resolve()
        self.home = self.base / "client home"
        self.home.mkdir()
        self.bin = self.home / ".local/bin"
        self.cli = self.bin / "milestone"
        self.clients = [self.home / k / "skills" for k in (".agents", ".claude")]
        self.feed = self.base / "offline"
        self.feed.mkdir()
        # Set the entire environment, including Git identity and provider config,
        # before creating any repositories or launching any installer.
        stubs = self.base / "stubs"
        stubs.mkdir()
        for name in ("codex", "claude"):
            stub = stubs / name
            stub.write_text('#!/bin/sh\ntouch "$HOME/provider-called"\nexit 91\n')
            stub.chmod(0o700)
        env = dict(HOME=str(self.home), PATH=os.pathsep.join(map(str, (self.bin, stubs, os.environ["PATH"]))),
                   CLAUDE_CONFIG_DIR=str(self.home / ".claude"), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1",
                   HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.source = self.base / "work"
        self.cmd(self.base, "git", "clone", "--quiet", "--no-local", "--no-checkout", ROOT, self.source)
        self.git("checkout", "-q", "--detach", self.cmd(ROOT, "git", "rev-parse", "HEAD"))
        self.git("remote", "remove", "origin")
        self.git("config", "user.name", "Private Fixture")
        self.git("config", "user.email", "fixture@private.invalid")

    def tearDown(self):
        self.assertFalse((self.home / "provider-called").exists())

    def cmd(self, cwd, *args, ok=True):
        result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=120)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode == 0, ok, f"{args}: {output[-1800:]}")
        return result.stdout.strip()

    def git(self, *args):
        return self.cmd(self.source, "git", *args)

    def commit(self, message="Private fixture"):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def release(self, action, out):
        self.cmd(self.source, sys.executable, "-B", "tools/release.py", action, "--output", out)

    def build(self, version=VERSION):
        out = self.base / uuid.uuid4().hex
        self.release("build", out)
        asset = out / f"foreman-{version}.tar.gz"
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        self.assertIn(f"{digest}  {asset.name}", (out / "SHA256SUMS").read_text().splitlines())
        return asset

    def extract(self, asset):
        root = self.base / uuid.uuid4().hex
        with tarfile.open(asset) as tar:
            paths = [entry.name for entry in tar]
            self.assertEqual(len(set(paths)), len(paths))
            self.assertTrue(all(entry.isfile() or entry.isdir() for entry in tar))
            self.assertTrue(all(Path(n).parts[0] == asset.name[:-7] and ".." not in Path(n).parts
                                for n in paths))
            tar.extractall(root, filter="data")
        return root / asset.name[:-7]

    def version(self, expected=VERSION):
        text = self.cmd(self.home, self.cli, "--version")
        self.assertIn("Foreman", text)
        self.assertEqual(re.findall(r"(?<![\d.])\d+\.\d+\.\d+(?:[-+]\S+)?", text), [expected])

    def skills(self, path, source=ROOT):
        self.assertEqual({p.name for p in path.glob("milestone-*")}, SKILLS)
        count = 0
        for name in SKILLS:
            file = path / name / "SKILL.md"
            body = file.read_text()
            self.assertEqual(body, (source / "skills" / name / "SKILL.md").read_text())
            self.assertIn("name: " + name, body)
            self.assertIn("description:", body)
            self.assertIn("$" + name, (file.parent / "agents/openai.yaml").read_text())
            if name != "milestone-run":
                self.assertIn("../milestone-run/SKILL.md#coordination", body)
                self.assertIn("## Coordination", (file.parent / "../milestone-run/SKILL.md").read_text())
            count += len(body.split())
        self.assertLessEqual(count, 377)

    def project(self):
        repo = self.base / uuid.uuid4().hex
        self.cmd(self.base, "git", "init", "-qb", "main", repo)
        self.cmd(repo, "git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-qm", "Start")
        self.cmd(repo, self.cli, "init")
        self.cmd(repo, self.cli, "status")
        (repo / ".milestone/capabilities.toml").write_text('[areas]\nexample="Demo"\n')
        self.cmd(repo, self.cli, "map")
        return repo


class Packaging(Isolated):
    def test_release_identity_and_reproducibility(self):
        first = self.build()
        previous = os.umask(0o077)
        try:
            second = self.build()
        finally:
            os.umask(previous)
        self.assertEqual(first.read_bytes(), second.read_bytes(), "non-reproducible archive")
        root = self.extract(first)
        self.assertEqual((root / "kit/VERSION").read_text().strip(), VERSION)
        self.assertIn(VERSION, self.cmd(self.home, root / "milestone", "--version"))
        self.assertTrue(os.access(root / "install", os.X_OK))
        self.skills(root / "skills")
        for file in ("CHANGELOG.md", "LICENSE"):
            self.assertEqual((root / file).read_bytes(), (ROOT / file).read_bytes())
        license = (root / "LICENSE").read_text()
        for phrase in ("El3ssar", "Permission is hereby granted", "WITHOUT WARRANTY"):
            self.assertIn(phrase, license)
        self.assertIn("## " + VERSION, (root / "CHANGELOG.md").read_text())
        self.assertFalse(set(p.name for p in root.iterdir()) & {".git", ".milestone", "tests", "tools"})
        self.assertFalse(list(root.rglob("__pycache__")))


class Installed(Isolated):
    def install(self, *flags, repeat=False, ok=True):
        package = self.extract(self.build())
        for _ in range(2 if repeat else 1):
            self.cmd(self.home, package / "install", *flags, "--feed", self.feed, ok=ok)
        shutil.rmtree(package)
        if ok:
            self.assertTrue(self.cli.resolve(strict=True).is_relative_to(self.home))
            self.version()

    def publish_fixture(self, version="0.3.1"):
        (self.source / "kit/VERSION").write_text(version + "\n")
        log = self.source / "CHANGELOG.md"
        log.write_text(f"# Changelog\n\n## {version}\n\nFixture.\n\n" + log.read_text())
        self.commit()
        asset = self.build(version)
        target = self.feed / asset.name
        shutil.copyfile(asset, target)
        self.manifest(target, version)
        return target

    def manifest(self, target, version):
        url = f"https://github.com/El3ssar/foreman/releases/download/v{version}/{target.name}"
        metadata = dict(name=target.name, size=target.stat().st_size, browser_download_url=url,
                        digest="sha256:" + hashlib.sha256(target.read_bytes()).hexdigest())
        latest = dict(tag_name="v" + version, draft=False, prerelease=False, assets=[metadata])
        (self.feed / "latest.json").write_text(json.dumps(latest))


class Install(Installed):
    def test_self_contained_repeat_and_removal_of_source(self):
        self.install("--managed", repeat=True)
        shutil.rmtree(self.source)
        for directory in self.clients:
            self.skills(directory)
            for name in SKILLS:
                self.assertTrue((directory / name / "SKILL.md").resolve(strict=True).is_relative_to(self.home))
        self.project()

    def test_existing_skill_prevents_partial_install(self):
        conflict = self.clients[-1] / "milestone-replan"
        conflict.mkdir(parents=True)
        (conflict / "SKILL.md").write_text("owner skill")
        self.install("--managed", ok=False)
        self.assertEqual((conflict / "SKILL.md").read_text(), "owner skill")
        self.assertFalse(os.path.lexists(self.cli))
        self.assertFalse(any(self.clients[0].glob("milestone-*")))
        self.assertEqual(list(self.clients[-1].iterdir()), [conflict])

    def test_cli_only_leaves_external_skills_alone(self):
        self.install("--cli-only")
        self.project()
        for directory in self.clients:
            self.assertFalse(any(directory.glob("milestone-*")))


class Lifecycle(Installed):
    def test_automatic_manual_and_rollback(self):
        self.install("--managed", "--auto-update")
        repo = self.project()
        self.publish_fixture()
        for command in (["status"], ["report"], ["wait"], ["delegate", "testing"]):
            self.cmd(repo, self.cli, *command)
            self.version()
        self.project()
        self.version("0.3.1")
        for directory in self.clients:
            self.skills(directory)
        self.cmd(self.home, self.cli, "rollback")
        self.version()
        self.project()
        self.version()
        self.cmd(self.home, self.cli, "update")
        self.version("0.3.1")
        self.cmd(self.home, self.cli, "update", "--disable-auto")
        self.publish_fixture("0.3.2")
        self.project()
        self.version("0.3.1")

    def test_corrupt_mismatched_and_incompatible_assets(self):
        self.install("--managed", "--auto-update")
        asset = self.publish_fixture()
        original = asset.read_bytes()
        manifest = self.feed / "latest.json"
        latest = manifest.read_text()
        # A same-size corruption must be caught before a valid package can activate.
        asset.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        self.cmd(self.home, self.cli, "update", ok=False)
        self.project()
        self.version()
        # A matching transport digest does not guarantee a usable installation.
        asset.write_bytes(b"not a release")
        self.manifest(asset, "0.3.1")
        self.cmd(self.home, self.cli, "update", ok=False)
        self.version()
        asset.write_bytes(original)
        for change in (dict(tag_name="v0.3.2"), dict(prerelease=True), dict(draft=True)):
            manifest.write_text(json.dumps(dict(json.loads(latest), **change)))
            self.project()
            self.version()
        for key in ("digest", "browser_download_url"):
            metadata = json.loads(latest)
            asset_info = metadata["assets"][0]
            if key == "digest":
                del asset_info[key]
            else:
                asset_info[key] = asset_info[key].replace("github.com", "wrong.invalid")
            manifest.write_text(json.dumps(metadata))
            self.project()
            self.version()
        manifest.write_text(latest)
        self.cmd(self.home, self.cli, "update")
        self.version("0.3.1")
        self.publish_fixture("1.0.0")
        self.project()
        self.version("0.3.1")

    def test_no_silent_opt_in_or_downgrade(self):
        self.install("--managed")
        prior = self.publish_fixture()
        self.project()
        self.version()
        self.cmd(self.home, self.cli, "update")
        self.version("0.3.1")
        self.publish_fixture("0.3.2")
        self.cmd(self.home, self.cli, "update")
        self.version("0.3.2")
        self.manifest(prior, "0.3.1")
        subprocess.run([self.cli, "update"], cwd=self.home, capture_output=True, timeout=60)
        self.version("0.3.2")

    def test_no_same_version_replacement(self):
        self.install("--managed", "--auto-update")
        skill = self.source / "skills/milestone-map/SKILL.md"
        skill.write_text(skill.read_text() + "\n")
        self.commit()
        asset = self.build()
        target = self.feed / asset.name
        shutil.copyfile(asset, target)
        self.manifest(target, VERSION)
        self.project()
        for directory in self.clients:
            self.skills(directory)

    def test_external_channel_updates_only_explicitly(self):
        self.install("--cli-only")
        self.publish_fixture()
        self.project()
        self.version()
        self.cmd(self.home, self.cli, "update")
        self.version("0.3.1")
        for directory in self.clients:
            self.assertFalse(any(directory.glob("milestone-*")))

    def test_uninstall_preserves_owner_files_and_evidence(self):
        self.install("--managed")
        repo = self.project()
        note = repo / ".milestone/capabilities.toml"
        before = note.read_bytes()
        owned = self.clients[0] / "unrelated" / "SKILL.md"
        owned.parent.mkdir()
        owned.write_text("owner")
        self.cmd(self.home, self.cli, "uninstall")
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual(owned.read_text(), "owner")
        self.assertFalse(os.path.lexists(self.cli))
        for base in self.clients:
            for name in SKILLS:
                self.assertFalse(os.path.lexists(base / name))

    def test_user_edits_are_never_destroyed(self):
        self.install("--managed")
        skill = self.clients[1] / "milestone-map"
        if skill.is_symlink():
            skill.unlink()
            skill.mkdir()
        file = skill / "SKILL.md"
        file.write_text("private work")
        link = self.clients[0] / "milestone-run"
        target = self.home / "other"
        target.mkdir()
        (target / "mine").write_text("owner")
        if link.is_symlink():
            link.unlink()
        else:
            link.rename(self.home / "old")
        link.symlink_to(target, target_is_directory=True)
        subprocess.run([self.cli, "uninstall"], cwd=self.home, capture_output=True, timeout=60)
        self.assertEqual(file.read_text(), "private work")
        self.assertEqual(link.readlink(), target)
        self.assertEqual((target / "mine").read_text(), "owner")

    def test_active_then_suspended_elsewhere(self):
        self.install("--managed", "--auto-update")
        pilot = test_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        with patch.object(test_pilot, "CLI", self.cli), patch.object(test_pilot, "CANDIDATE", self.cli), \
                socket.socket(socket.AF_UNIX) as gate:
            address = pilot.root.parent / "gate"
            with chdir(address.parent):
                gate.bind(address.name)
            gate.settimeout(45)
            gate.listen()
            restore = pilot.script_reviewer(f"""
if name == 'ask':
    import socket
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(60)
        from contextlib import chdir
        with chdir({str(address.parent)!r}):
            client.connect({address.name!r})
        assert client.recv(1) == b'G'
    verdict = 'blocked'
""")
            args = pilot.prepare("ask")
            with subprocess.Popen([self.cli, *args], cwd=pilot.root, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True) as driver:
                with gate.accept()[0] as peer:
                    try:
                        self.publish_fixture()
                        self.project()
                        self.version()
                    finally:
                        peer.sendall(b"G")
                output, _ = driver.communicate(timeout=60)
                self.assertEqual(driver.returncode, 2, output)
            restore()
            held = pilot.status()
            self.assertEqual(list(held["questions"]), ["ask"])
            checkpoint = pilot.root / ".git/milestone-kit" / held["token"] / "state.json"
            saved = checkpoint.read_bytes()
            calls = pilot.log.read_bytes()
            self.project()
            for verb in ("update", "uninstall"):
                self.cmd(self.home, self.cli, verb, ok=False)
            self.version()
            self.assertEqual(checkpoint.read_bytes(), saved)
            self.assertEqual(pilot.log.read_bytes(), calls)
            pilot.cli("resume", "--answer", "ask", "Keep initial")
            self.assertEqual(pilot.status()["answers"], [["ask", "Keep initial"]])
            self.assertEqual(pilot.log.read_text().splitlines().count("coder ask"), 1)


class Channels(Installed):
    def test_external_layouts_work_without_checkout(self):
        # Exercise the documented local layouts. No registry access or provider.
        self.install("--cli-only")
        readme = (self.source / "README.md").read_text()
        for term in ("El3ssar/foreman", "npx skills", "plugin marketplace", "--cli-only"):
            self.assertIn(term, readme)
        plugin = self.source / ".claude-plugin"
        catalog = json.loads((plugin / "marketplace.json").read_text())
        self.assertTrue(catalog["name"] and catalog["owner"]["name"])
        entry, = catalog["plugins"]
        self.assertEqual((entry["name"], entry["source"]), ("foreman", "./"))
        manifest = json.loads((plugin / "plugin.json").read_text())
        self.assertEqual((manifest["name"], manifest["version"]), ("foreman", VERSION))
        self.assertEqual(entry.get("version", VERSION), VERSION)
        self.assertEqual({p.parent.name for p in (self.source / "skills").rglob("SKILL.md")}, SKILLS)
        # Simulate skills add --copy for each client and a separate Claude plugin cache.
        cache = self.home / ".claude/plugins/cache" / catalog["name"] / "foreman" / VERSION
        self.assertTrue(cache.resolve().is_relative_to(self.home))
        shutil.copytree(plugin, cache / ".claude-plugin")
        for path in [*self.clients, cache / "skills"]:
            shutil.copytree(self.source / "skills", path, dirs_exist_ok=True)
        shutil.rmtree(self.source)
        for directory in [*self.clients, cache / "skills"]:
            self.skills(directory)
        self.version()
        self.project()




if __name__ == "__main__":
    unittest.main()
