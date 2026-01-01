"""Public acceptance examples. Local scripted providers and disposable Git repos."""
import json
import sys
import unittest

from tests import test_pilot


class Verification(unittest.TestCase):
    def setUp(self):
        p = self.p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.prepare("retry")
        self.path = p.root / ".milestone/plan.toml"

    def prepare(self, policy):
        p = self.p
        spec = self.path.read_text().replace("[checks]", policy + "\n[checks]")
        self.path.write_text(spec)
        p.git("add", ".")
        p.git("commit", "-qm", "Declare independent checks")
        p.base = p.git("rev-parse", "HEAD")

    def launch(self, ok=True):
        p = self.p
        token = json.loads(p.cli("preview", *p.providers, "--json"))["token"]
        p.cli("run", *p.providers, "--approve", token, ok=ok)

    def test_unknown_check(self):
        self.prepare('[execution]\nparallel=2\nindependent=["missing"]')
        self.p.cli("preview", ok=False)
        self.assertFalse(self.p.log.exists())

    def test_changed_tree_and_external_failure(self):
        p = self.p
        path = p.root / "check.py"
        path.write_text(path.read_text().replace(
            "    print('check', name, file=log)",
            "    print('check', name, file=log)\n"
            "    if name == 'retry': print(Path(name).read_text(), file=log)"))
        self.prepare('[execution]\nparallel=2\nindependent=["retry"]\nreusable=["retry"]')
        # A check with undeclared external dependencies must run again.
        failure = p.root.parent / "fail"
        failure.touch()
        self.launch(ok=False)
        self.assertNotEqual(p.status()["phase"], "ready")
        failure.unlink()
        p.cli("resume")
        events = p.log.read_text().splitlines()
        self.assertEqual(p.status()["phase"], "ready")
        self.assertIn("initial", events)
        self.assertIn("fixed", events)
        self.assertGreaterEqual(events.count("check accept"), 2)
        self.assertEqual(events.count("coder retry"), 2)
        self.assertEqual(events.count("reviewer audit"), 1)

    def test_quiet_failure_among_parallel_checks(self):
        p = self.p
        # The failing command prints nothing. Its successful sibling cannot mask it.
        spec = self.path.read_text().replace(
            "[checks]", "[checks]\nsilent = " + json.dumps([sys.executable, "-c", "raise SystemExit(1)"]))
        self.path.write_text(spec.replace('acceptance = ["accept"]', 'acceptance = ["accept","silent"]'))
        self.prepare('[execution]\nparallel=2\nindependent=["accept","silent"]')
        self.launch(ok=False)
        self.assertNotEqual(p.status()["phase"], "ready")
        self.assertIn("silent", p.cli("status"))
        self.assertNotIn("reviewer audit", p.log.read_text())
