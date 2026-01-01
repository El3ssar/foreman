"""Exercise the installer with disposable Claude and Codex homes."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("milestone-map", "milestone-roadmap", "milestone-plan",
          "milestone-replan", "milestone-run")


class ReplanSkill(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.env = dict(os.environ, HOME=str(self.home))
        self.env.pop("CODEX_HOME", None)

    def install(self):
        return subprocess.run(
            [sys.executable, str(ROOT / "install")],
            cwd=self.home, env=self.env, capture_output=True, text=True,
        )

    def test_default_homes_and_repeat_install(self):
        entry = self.home / ".local/bin/milestone"
        store = self.home / ".local/share/foreman"
        version = (ROOT / "kit/VERSION").read_text().strip()
        for _ in range(2):
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(entry.is_symlink())
            self.assertEqual(subprocess.check_output([entry, "--version"], env=self.env,
                                                     cwd=self.home, text=True).strip(), "Foreman " + version)
            self.assertEqual((store / "current").resolve(strict=True), store / "versions" / version)
            for host in (".claude", ".agents"):
                for name in SKILLS:
                    link = self.home / host / "skills" / name
                    self.assertEqual(link.readlink(), store / "current/skills" / name)
                    for file in ("SKILL.md", "agents/openai.yaml"):
                        self.assertEqual((link / file).read_bytes(), (ROOT / "skills" / name / file).read_bytes())
        skill = self.home / ".agents/skills/milestone-replan"
        self.assertIn("name: milestone-replan", (skill / "SKILL.md").read_text())
        self.assertIn("$milestone-replan", (skill / "agents/openai.yaml").read_text())

    def test_custom_codex_home(self):
        custom = self.home / "custom codex"
        self.env["CODEX_HOME"] = str(custom)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(custom.exists())
        self.assertFalse((self.home / ".codex").exists())
        for base in (self.home / ".agents", self.home / ".claude"):
            link = base / "skills/milestone-replan"
            self.assertEqual(link.readlink(), self.home / ".local/share/foreman/current/skills/milestone-replan")
            self.assertTrue(link.is_dir())

    def test_conflict_prevents_partial_install(self):
        conflict = self.home / ".claude/skills/milestone-replan"
        conflict.mkdir(parents=True)
        existing = conflict / "SKILL.md"
        existing.write_text("owner skill")
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(conflict), result.stderr)
        self.assertEqual(existing.read_text(), "owner skill")
        self.assertFalse((self.home / ".local").exists())
        self.assertFalse((self.home / ".agents").exists())
        self.assertEqual(list(conflict.parent.iterdir()), [conflict])

    def test_conflicting_codex_link_is_preserved(self):
        link = self.home / ".agents/skills/milestone-replan"
        link.parent.mkdir(parents=True)
        other = self.home / "other-install"
        link.symlink_to(other)
        result = self.install()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(link), result.stderr)
        self.assertEqual(link.readlink(), other)
        self.assertFalse((self.home / ".claude").exists())
