"""Projected commands use only the declared subset of a disposable candidate."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import sys
import unittest
from unittest.mock import patch

from kit import engine, runner
from tests import test_pilot


class Incremental(unittest.TestCase):
    def setUp(self):
        self.p = test_pilot.Pilot()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()
        self.root = self.p.root
        self.directory = self.root.parent / "run"
        self.dep = self.root.parent / "private-dependency"
        self.dep.write_text("first")
        self.declaration = self.root / ".milestone/closed-inputs.json"
        self.declaration.parent.mkdir()
        self.declaration.write_text(json.dumps({"a": [str(self.dep)]}))
        self.source = self.root / "nested/data"
        self.source.parent.mkdir()
        self.source.write_bytes(b"\x00\xff")
        self.script = self.root / "verify.py"
        self.script.write_text("""from pathlib import Path
assert {str(p) for p in Path('.').rglob('*')} == {'verify.py', 'nested', 'nested/data'}
print(Path('nested/data').read_bytes())
""")
        self.commit()
        self.base = self.sha
        self.argv = [sys.executable, "-IB", "verify.py"]
        self.paths = ["nested/data", "verify.py"]
        self.spec = dict(execution=dict(parallel=2, independent=["a"], reusable=["a"],
                                        sources={"a": self.paths}), checks={"a": self.argv})
        self.shared = runner.Runner(self.directory, self.spec, base=self.base)
        self.proof = self.directory / "passes/a.json"
        watcher = patch.object(engine, "execute", wraps=engine.execute)
        self.launch = watcher.start()
        self.addCleanup(watcher.stop)

    def commit(self):
        self.p.git("add", ".")
        self.p.git("commit", "-qm", "Fixture")
        self.sha = self.p.git("rev-parse", "HEAD")

    def check(self, stage="checks", *, batch=None, timeout=10):
        batch = batch or self.shared
        batch.check(self.root, self.sha, ["a"], batch.directory / stage, timeout)

    def test_subset_and_fresh_gates(self):
        self.check()
        (self.root / "unrelated").touch()
        self.commit()
        self.check("integration/" + self.sha)
        self.assertEqual(self.launch.call_count, 1)
        self.assertNotIn(str(self.dep), self.proof.read_text())
        self.check("audit-final")
        self.check(batch=runner.Runner(self.directory, self.spec, fresh=True, base=self.base))
        self.assertEqual(self.launch.call_count, 3)
        other = self.root.parent / "other/run"
        shutil.copytree(self.directory, other)
        self.check(batch=runner.Runner(other, self.spec, base=self.base))
        self.assertEqual(self.launch.call_count, 4)

    def test_concurrent_requests(self):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(self.check, ["first", "second"]))
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(runner.report(self.directory)["reused"], 1)

    def test_material_changes(self):
        self.check()
        self.source.write_bytes(b"new")
        self.commit()
        self.check()
        self.source.chmod(0o755)
        self.commit()
        self.check()
        self.script.write_text(self.script.read_text() + "print('new')\n")
        self.commit()
        self.check()
        self.dep.write_text("second")
        self.check()
        self.dep.chmod(0o700)
        self.check()
        self.argv.append("new")
        self.check()
        with patch.dict(os.environ, PRIVATE_VALUE="secret"):
            self.check()
            self.assertNotIn("secret", self.proof.read_text())
            self.check(timeout=11)
        self.assertEqual(self.launch.call_count, 9)

    def test_corrupt_evidence(self):
        self.check()
        item = json.loads(self.proof.read_text())
        (self.directory / item["log"]).write_text("different")
        self.check()
        item = json.loads(self.proof.read_text())
        item["passed"] = False
        self.proof.write_text(json.dumps(item))
        self.check()
        self.proof.write_text("{")
        self.check()
        self.assertEqual(self.launch.call_count, 4)

    def test_dependency_changes_during_execution(self):
        execute = engine.execute

        def drift(*args, **kwargs):
            execute(*args, **kwargs)
            self.dep.write_text("changed")

        with patch.object(engine, "execute", drift):
            self.check()
        self.assertFalse(self.proof.exists())
        self.check()
        self.assertEqual(self.launch.call_count, 2)

    def test_added_input_changes_the_view(self):
        self.check()
        self.paths.append("check.py")
        # The fixture asserts its exact visible paths, so the new input must fail.
        with self.assertRaises(engine.CheckFailure):
            self.check()
        self.assertEqual(self.launch.call_count, 2)

    def test_uncertain_declaration(self):
        for raw in ('{"a":[]}', '{', '{"a":[],"a":[]}', None):
            with self.subTest(raw=raw):
                if raw is None:
                    self.declaration.unlink()
                else:
                    self.declaration.write_text(raw)
                self.commit()
                batch = runner.Runner(self.directory, self.spec,
                                      base=self.base if raw == '{"a":[]}' else self.sha)
                self.check(batch=batch)
                self.check(batch=batch)
                self.assertFalse(self.proof.exists())
        self.assertEqual(self.launch.call_count, 8)

    def test_unsafe_inputs_never_launch(self):
        for path in ("missing", "nested", "nested/../verify.py", "VERIFY.py",
                     ".git/config", ".milestone/closed-inputs.json", "verify.py"):
            with self.subTest(path=path), self.assertRaises(engine.CheckFailure):
                self.paths[0] = path
                self.check()
        self.paths[0] = "nested/data"
        self.source.unlink()
        self.source.symlink_to("../verify.py")
        self.commit()
        with self.assertRaises(engine.CheckFailure):
            self.check()
        self.launch.assert_not_called()

    def test_mutation_and_failures_never_cached(self):
        for action in ("Path('nested/data').chmod(0o700)", "Path('.git').mkdir()",
                       "Path('out').symlink_to('verify.py')", "raise SystemExit(1)"):
            self.argv[:] = [sys.executable, "-IB", "-c", "from pathlib import Path; " + action]
            for _ in range(2):
                with self.subTest(action=action), self.assertRaises(engine.CheckFailure):
                    self.check()
                self.assertFalse(self.proof.exists())
        self.assertEqual(self.launch.call_count, 8)
