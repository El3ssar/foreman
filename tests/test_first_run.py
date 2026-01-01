"""Public behavior in an ordinary project with no active milestone."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "milestone"


class FirstRun(unittest.TestCase):
    def test_before_launch(self):
        with tempfile.TemporaryDirectory() as root:
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            plain = subprocess.check_output([CLI, "status"], cwd=root, text=True)
            self.assertIn("preview", plain.lower())
            data = subprocess.check_output([CLI, "status", "--json"], cwd=root)
            self.assertEqual(json.loads(data)["phase"], "empty")
            self.assertFalse((Path(root) / ".git/milestone-kit").exists())
            missing = subprocess.run([CLI, "status", "--token", "0" * 16],
                                     cwd=root, capture_output=True)
            self.assertNotEqual(missing.returncode, 0)
