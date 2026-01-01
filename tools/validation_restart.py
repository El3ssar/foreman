"""Cross-check user-visible interruption and gap metrics against a disposable CLI."""
import json
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import test_pilot

STOP = """
import os, signal, sys
sys.path.insert(0, sys.argv.pop(1))
from kit import engine
from kit.cli import main
original = engine.save
def save(path, data):
    original(path, data)
    if path.name == "state.json" and "pending" in data:
        os.kill(os.getpid(), signal.SIGSTOP)
engine.save = save
sys.exit(main())
"""


class Restart(unittest.TestCase):
    def test_driver_death(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        args = p.prepare("unit")
        with subprocess.Popen([sys.executable, "-IB", "-c", STOP, test_pilot.CLI.parent, *args],
                              cwd=p.root, stdout=subprocess.DEVNULL) as child:
            try:
                end = time.monotonic() + 40
                while child.poll() is None and time.monotonic() < end:
                    if subprocess.run(["ps", "-p", str(child.pid), "-o", "stat="],
                                      capture_output=True, text=True, timeout=5).stdout.strip().startswith("T"):
                        break
                    time.sleep(.04)
                self.assertIsNone(child.poll())
                self.assertTrue(p.status()["pending"])
            finally:
                child.kill()
                self.assertEqual(child.wait(timeout=10), -signal.SIGKILL)
        stopped = time.monotonic()
        text = p.cli("report")
        data = json.loads(p.cli("report", "--json"))
        self.assertEqual(data["outcome"], "interrupted")
        self.assertTrue(data["pending_integration"])
        self.assertTrue(data["activity"]["incomplete"])
        with self.subTest("current interruption"):
            self.assertIsNone(data["activity"]["interruptions"])
            self.assertEqual(data["activity"].get("confirmed_interruptions"), 0)
            self.assertIs(data["activity"].get("possible_interruption"), True)
        with self.subTest("visible interruption"):
            self.assertNotRegex(text.lower(), r"\binterruptions 0\b")
        before = time.monotonic() - stopped
        p.cli("resume")
        resumed = p.status()
        self.assertEqual(resumed["phase"], "ready")
        self.assertEqual(p.log.read_text().splitlines().count("coder unit"), 1)
        self.assertEqual(resumed["audit"]["head"], resumed["tip"])
        report = json.loads(p.cli("report", "--json"))
        self.assertEqual(report["activity"]["interruptions"], 1)
        with self.subTest("confirmed recovery"):
            self.assertEqual(report["activity"].get("confirmed_interruptions"), 1)
            self.assertIs(report["activity"].get("possible_interruption"), False)
        gap = report["activity"]["gap"]
        self.assertGreaterEqual(gap, before)
        with self.subTest("structured status"):
            self.assertAlmostEqual(resumed["verification"]["recovery_gap_seconds"], gap, delta=.002)
            self.assertAlmostEqual(resumed["verification"]["live_seconds"],
                                   report["activity"]["live"], delta=.002)
        for command in ["report", "status"]:
            with self.subTest(command):
                observed = re.findall(r"(\d+(?:\.\d+)?)s between attempts|between attempts (\d+(?:\.\d+)?)s",
                                      p.cli(command))
                self.assertTrue(observed)
                for a, b in observed:
                    self.assertAlmostEqual(float(a or b), gap, delta=.002)


if __name__ == "__main__":
    unittest.main()
