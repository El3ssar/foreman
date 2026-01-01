from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from kit.plan import init, load, roadmap


PLAN = """id = "pilot"
goal = "Deliver"
acceptance = ["demo"]
protected = ["test.py"]

[checks]
demo = ["python", "test.py"]

[[tasks]]
owns = ["last.txt"]
id = "last"
goal = "Combine"
after = ["a", "b"]
checks = ["demo"]

[[tasks]]
owns = ["a.txt"]
id = "a"
goal = "Build"
checks = ["demo"]

[[tasks]]
owns = ["b.txt"]
id = "b"
goal = "Publish"
checks = ["demo"]
context = ["test.py"]
"""


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        init(self.root)
        self.plan = self.root / ".milestone/plan.toml"
        self.map = self.root / ".milestone/roadmap.toml"
        (self.root / "test.py").touch()

    def test_scaffold_is_safe(self):
        self.assertFalse(self.map.exists())
        self.assertFalse(self.plan.exists())
        areas = self.map.with_name("capabilities.toml")
        self.assertTrue(areas.exists())
        areas.write_text("custom")
        init(self.root)
        self.assertEqual(areas.read_text(), "custom")
        self.plan.write_text(PLAN)
        self.map.write_text("custom")
        init(self.root)
        self.assertEqual(self.map.read_text(), "custom")
        self.assertEqual(self.plan.read_text(), PLAN)

    def test_order_and_defaults(self):
        self.plan.write_text(PLAN)
        tasks = load(self.root)["tasks"]
        self.assertEqual([task["id"] for task in tasks], ["a", "b", "last"])
        self.assertEqual(tasks[0]["after"], [])
        self.assertEqual(tasks[0]["context"], [])
        self.assertEqual(tasks[1]["context"], ["test.py"])

    def test_bad_plans(self):
        changes = [
            ('"pilot"', '"-a"'), ('"pilot"', '"../outside"'),
            ('"last"', '"x.lock"'), ('"last"', '"A"'), ('"last"', '7'),
            ('"Deliver"', '" "'), ('"Combine"', 'false'),
            ('"a", "b"', '"last"'), ('"a", "b"', '"unknown"'),
            ('"a", "b"', '"b", "b"'), ('"a", "b"', '1'),
            ('"Build"', '"Build"\nafter = ["last"]'),
            ('"Build"', '"Build"\nmisspelled = true'),
            ('"Deliver"', '"Deliver"\nmisspelled = true'),
            ('["demo"]', '[]'), ('["demo"]', '["other"]'),
            ('["demo"]', '["demo", "demo"]'), ('["demo"]', '"demo"'),
            ('checks = ["demo"]', 'checks = []'),
            ('checks = ["demo"]', 'checks = ["absent"]'),
            ('["python", "test.py"]', '[]'), ('["python", "test.py"]', '"test.py"'),
            ('"python"', '""'), ('"python"', '42'), ('"python"', '"python", false'),
            ('"test.py"', '"absent"'), ('"test.py"', '"/tmp"'),
            ('"test.py"', '"../test.py"'), ('"test.py"', '".git/config"'),
            ('"test.py"', '"./test.py"'), ('"test.py"', '"test.py/"'),
            ('context = ["test.py"]', 'context = [".git"]'),
        ]
        for before, after in changes:
            with self.subTest(change=(before, after)):
                self.plan.write_text(PLAN.replace(before, after, 1))
                with self.assertRaises(ValueError):
                    load(self.root)

    def test_symlinks(self):
        (self.root / "link").symlink_to(self.root)
        self.plan.write_text(PLAN.replace('"test.py"', '"link/test.py"', 1))
        with self.assertRaises(ValueError):
            load(self.root)
        self.plan.unlink()
        self.plan.symlink_to(self.root / "test.py")
        with self.assertRaises(ValueError):
            load(self.root)
        self.assertEqual((self.root / "test.py").read_text(), "")

    def test_roadmap_graph(self):
        self.map.with_name("capabilities.toml").write_text('[areas]\nexample="Demo"')
        source = """
[[milestones]]
id = "pilot"
goal = "Deliver"
areas = ["example"]

[[milestones]]
id = "next"
goal = "Roll out"
areas = ["example"]
after = ["pilot"]
"""
        self.map.write_text(source)
        self.assertIn("Level 2", roadmap(self.root))
        for bad in (source.replace('["pilot"]', '["next"]'),
                    source.replace('["example"]', '["absent"]'),
                    source.replace("after =", "before =")):
            self.map.write_text(bad)
            with self.assertRaises(ValueError):
                roadmap(self.root)
