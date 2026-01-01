"""Private temporary installations, without provider calls or network access."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from kit import assets, launcher, managed


ROOT = Path(__file__).resolve().parents[1]


class Managed(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "client home"
        self.home.mkdir(mode=0o700)
        self.store = launcher.store_path(self.home)
        self.entry = launcher.entry_path(self.home)
        self.source = base / "source tree"
        for name in managed.FILES:
            target = self.source / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
            target.chmod(assets.file_mode(name))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), PYTHONPATH=str(self.home),
                                     CODEX_HOME=str(base / "external")))
        self.version = (self.source / "kit/VERSION").read_text().strip()

    def invoke(self, *args, ok=True):
        result = subprocess.run(args, cwd=self.home, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def install(self, *args, ok=True):
        self.invoke(self.source / "install", *args, ok=ok)

    def test_default_and_repeat_without_source_or_project_imports(self):
        fake = self.home / "kit"
        fake.mkdir()
        (fake / "__init__.py").write_text("raise AssertionError()")
        self.install()
        original = self.entry.stat()
        self.install("--managed")
        self.assertTrue(os.path.samestat(original, self.entry.stat()))
        shutil.rmtree(self.source)
        self.assertEqual(self.invoke(self.entry, "--version"), "Foreman " + self.version)
        for link, target in launcher.links(self.home, "managed", assets.SKILLS).items():
            self.assertEqual(link.readlink(), target)
            self.assertEqual((link / "SKILL.md").read_bytes(),
                             (ROOT / "skills" / link.name / "SKILL.md").read_bytes())
            self.assertTrue((link / "agents/openai.yaml").is_file())
        self.assertFalse((self.home.parent / "external").exists())

    def test_cli_only_config_and_no_implicit_changes(self):
        self.install("--cli-only", "--auto-update", ok=False)
        self.assertFalse(self.store.exists())
        self.install("--cli-only", "--feed", ".")
        config = launcher.record(self.store / "owner.json")
        self.assertEqual(config["feed"], str(self.home))
        self.assertFalse(config["auto_update"])
        self.assertEqual(config["mode"], "cli-only")
        self.install("--managed", ok=False)
        self.install("--cli-only", ok=False)
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".agents").exists())
        self.assertEqual(launcher.record(self.store / "owner.json"), config)

    def test_legacy_and_symlink_ancestor_conflicts(self):
        self.entry.parent.mkdir(parents=True)
        self.entry.symlink_to(self.source / "milestone")
        self.install(ok=False)
        self.assertEqual(self.entry.readlink(), self.source / "milestone")
        self.entry.unlink()
        (self.home / ".claude").symlink_to(self.source)
        self.install(ok=False)
        self.assertFalse(self.store.exists())
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse(os.path.lexists(self.entry))

    def test_refuse_tampering_before_import(self):
        self.install()
        root = launcher.selected(self.store)
        module = root / "kit/__init__.py"
        module.chmod(0o600)
        self.install(ok=False)
        module.write_text("open('executed', 'w').close()")
        module.chmod(0o400)
        self.invoke(self.entry, "--version", ok=False)
        self.install(ok=False)
        self.assertFalse((self.home / "executed").exists())
        self.assertIn("executed", module.read_text())

    def test_interruption_unwinds_only_created_links(self):
        original = managed.Changes.link
        first = self.home / ".agents/skills" / assets.SKILLS[0]

        def interrupt(transaction, path, target):
            if path.name == assets.SKILLS[-1]:
                first.unlink()
                first.write_text("owner")
                raise KeyboardInterrupt
            original(transaction, path, target)

        with patch.object(managed.Changes, "link", interrupt), self.assertRaises(KeyboardInterrupt):
            managed.install(self.source, "managed")
        self.assertEqual(first.read_text(), "owner")
        self.assertEqual(list(first.parent.iterdir()), [first])
        self.assertFalse((self.home / ".local").exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_write_failure_allows_clean_retry(self):
        with patch.object(os, "fsync", side_effect=[None, None, OSError("disk full")]):
            with self.assertRaisesRegex(OSError, "disk full"):
                managed.install(self.source, "managed")
        self.assertEqual(list(self.home.iterdir()), [])
        self.install()

    def test_retargeted_link_and_changed_record_are_preserved(self):
        self.install()
        link = self.home / ".claude/skills/milestone-map"
        target = link.readlink()
        link.unlink()
        link.symlink_to(self.source)
        self.install(ok=False)
        self.assertEqual(link.readlink(), self.source)
        link.unlink()
        link.symlink_to(target)
        owner = self.store / "owner.json"
        owner.write_text("{}")
        self.install(ok=False)
        self.assertEqual(owner.read_text(), "{}")

    def test_guard_and_atomic_selection(self):
        # Supply complete synthetic payloads before all runtime modules land.
        for name in assets.RUNTIME_FILES - managed.FILES:
            (self.source / name).write_bytes(b"")
        with patch.object(managed, "FILES", assets.RUNTIME_FILES):
            managed.install(self.source, "managed")
        with managed.guard(self.home):
            self.invoke(self.entry, "--version")
            self.install(ok=False)
        with managed.guard(self.home, exclusive=True):
            version, files = managed.source_files(self.source)
            newer = version.rsplit(".", 1)[0] + "." + str(int(version.split(".")[-1]) + 1)
            files["kit/VERSION"] = (newer + "\n").encode()
            files["CHANGELOG.md"] = f"## {newer}\n".encode()
            skill = "skills/milestone-map/SKILL.md"
            files[skill] = b"updated"
            with patch.object(managed, "FILES", assets.RUNTIME_FILES), managed.changes() as transaction:
                managed.put_payload(transaction, self.store, newer, files)
            with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
                managed.activate(self.store, newer)
            self.assertEqual(launcher.selected(self.store).name, version)
            self.assertEqual(managed.activate(self.store, newer), version)
        self.assertEqual(self.invoke(self.entry, "--version"), "Foreman " + newer)
        self.assertEqual((self.home / ".agents" / skill).read_bytes(), b"updated")
        self.install(ok=False)
        self.assertEqual(launcher.selected(self.store).name, newer)
