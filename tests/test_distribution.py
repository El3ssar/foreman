"""Simulate local client copies offline, without invoking package managers."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILLS = {"milestone-" + stage for stage in ("map", "roadmap", "plan", "replan", "run")}


class Distribution(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = base / "client home"
        self.home.mkdir(mode=0o700)
        self.project = base / "project"
        self.project.mkdir()
        self.version = (ROOT / "kit/VERSION").read_text().strip()
        self.source = base / "release source"
        for name in ("kit", "skills", ".claude-plugin"):
            shutil.copytree(ROOT / name, self.source / name, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("install", "milestone", "LICENSE", "CHANGELOG.md"):
            shutil.copy2(ROOT / name, self.source / name)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join((str(self.home / ".local/bin"), os.environ["PATH"])),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def command(self, *args):
        result = subprocess.run(args, cwd=self.project, env=self.env, text=True,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout.strip()

    def test_marketplace_uses_default_skill_discovery(self):
        metadata = self.source / ".claude-plugin"
        catalog = json.loads((metadata / "marketplace.json").read_text())
        self.assertEqual(catalog["name"], "foreman")
        self.assertEqual(catalog["owner"]["name"], "El3ssar")
        entry, = catalog["plugins"]
        self.assertEqual(entry["source"], "./")
        manifest = json.loads((metadata / "plugin.json").read_text())
        self.assertEqual(manifest["version"], self.version)
        self.assertEqual(entry.get("version", self.version), self.version)
        for record in (entry, manifest):
            self.assertEqual(record["name"], "foreman")
            self.assertNotIn("skills", record)
        self.assertEqual({p.relative_to(self.source) for p in self.source.rglob("SKILL.md")},
                         {Path("skills", name, "SKILL.md") for name in SKILLS})

    def check_skills(self, destination):
        self.assertEqual({path.name for path in destination.iterdir()}, SKILLS)
        words = 0
        for name in SKILLS:
            skill = destination / name
            for filename in ("SKILL.md", "agents/openai.yaml"):
                file = skill / filename
                self.assertTrue(file.resolve(strict=True).is_relative_to(destination))
                self.assertEqual(file.read_bytes(), (ROOT / "skills" / name / filename).read_bytes())
            body = (skill / "SKILL.md").read_text()
            words += len(body.split())
            self.assertIn(f"name: {name}\n", body)
            self.assertIn("description:", body)
            self.assertIn("$" + name, (skill / "agents/openai.yaml").read_text())
            if name != "milestone-run":
                link = "../milestone-run/SKILL.md"
                self.assertIn(f"({link}#coordination)", body)
                self.assertIn("## Coordination", (skill / link).read_text())
        self.assertLessEqual(words, 377)

    def check_channel(self, destination, plugin=False):
        self.command(self.source / "install", "--cli-only")
        for client in (".agents", ".claude"):
            self.assertFalse(os.path.lexists(self.home / client))
        if plugin:
            shutil.copytree(self.source / ".claude-plugin", destination.parent / ".claude-plugin")
        shutil.copytree(self.source / "skills", destination, symlinks=True)
        shutil.rmtree(self.source)

        cli = self.home / ".local/bin/milestone"
        self.assertEqual(shutil.which("milestone", path=self.env["PATH"]), str(cli))
        self.assertTrue(cli.resolve(strict=True).is_relative_to(self.home))
        self.assertEqual(self.command("milestone", "--version"), f"Foreman {self.version}")
        if plugin:
            metadata = destination.parent / ".claude-plugin/plugin.json"
            self.assertEqual(json.loads(metadata.read_text())["version"], self.version)
        self.check_skills(destination)
        self.command("git", "init", "-q", "-b", "main")
        self.command("git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                     "commit", "-qm", "Start", "--allow-empty")
        self.command("milestone", "init")
        self.command("milestone", "status")
        (self.project / ".milestone/capabilities.toml").write_text('[areas]\ninput="Read rows"\n')
        self.assertIn("Read rows", self.command("milestone", "map"))

    def test_codex_copy(self):
        self.check_channel(self.home / ".agents/skills")

    def test_claude_copy(self):
        self.check_channel(self.home / ".claude/skills")

    def test_claude_plugin_cache(self):
        cache = self.home / ".claude/plugins/cache/foreman/foreman" / self.version
        self.check_channel(cache / "skills", plugin=True)
