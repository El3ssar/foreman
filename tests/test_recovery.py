"""Interrupt the driver on both sides of the Git ref update."""

import json
from pathlib import Path
import tempfile
import unittest

from kit import engine as e


class Recovery(unittest.TestCase):
    def test_interrupted_candidate_update(self):
        for already_moved in (True, False):
            with (
                self.subTest(already_moved=already_moved),
                tempfile.TemporaryDirectory() as tmp,
            ):
                root = Path(tmp)
                e.git(root, "init", "-q", "-b", "main")
                e.git(root, "config", "user.name", "Pilot")
                e.git(root, "config", "user.email", "pilot@example.invalid")
                (root / ".milestone").mkdir()
                (root / ".milestone/plan.toml").write_text("""id="pilot"
goal="Recover"
acceptance=["test"]
[checks]
test=["true"]
[[tasks]]
id="one"
goal="Create one"
checks=["test"]
owns=["one"]
""")
                e.git(root, "add", ".")
                e.git(root, "commit", "-qm", "base")
                base = e.head(root)
                (root / "one").write_text("reviewed")
                e.git(root, "add", "one")
                tip = e.git(
                    root, "commit-tree", e.git(root, "write-tree"), "-p", base, "-m", "staged"
                )
                e.git(root, "restore", "--source=HEAD", "--staged", "--worktree", "one")
                ref = "refs/heads/codex/test-candidate"
                e.git(root, "update-ref", ref, tip if already_moved else base)
                state = dict(
                    ref=ref,
                    tip=base,
                    base=base,
                    plan=e.fingerprint(root),
                    events=[],
                    tasks={"one": {"status": "reviewed", "head": tip}},
                    pending={"tip": tip, "task": "one"},
                )
                path = root / ".git/checkpoint.json"
                e.save(path, state)
                for _ in range(2):
                    state = json.loads(path.read_text())
                    e.recover(root, path, state)
                self.assertEqual(len(state["events"]), 1)
                self.assertEqual(state["tip"], tip)
                self.assertEqual(e.git(root, "rev-parse", ref), tip)
                self.assertEqual(e.head(root), base)

    def test_only_one_coordinator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            e.git(root, "init", "-q")
            with e.lock(root), self.assertRaises(e.Stop):
                with e.lock(root):
                    self.fail("Second coordinator acquired the lock")

    def test_noisy_empty_suite_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(e.Stop):
                e.execute(
                    root,
                    ["python3", "-c", "print('Ran 0 tests'); print('x'*5000)"],
                    root / "empty.log",
                    10,
                )
