"""Check policy validation, approval and revision impact."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from kit import plan, replan
from tests import test_pilot, test_plan


class Policy(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        plan.init(self.root)
        (self.root / "test.py").touch()

    def load(self, policy=""):
        source = test_plan.PLAN.replace("[checks]", policy + "\n[checks]")
        source = source.replace("[checks]", '[checks]\nother = ["python", "test.py"]')
        source = source.replace('id = "b"\ngoal = "Publish"\nchecks = ["demo"]',
                                'id = "b"\ngoal = "Publish"\nchecks = ["other"]')
        (self.root / ".milestone/plan.toml").write_text(source)
        return plan.load(self.root)

    def test_defaults_and_bounds(self):
        for policy in ("", "[execution]", "[execution]\nindependent=[]\nreusable=[]"):
            self.assertEqual(self.load(policy)["execution"],
                             dict(parallel=1, independent=[], reusable=[]))
        self.assertEqual(self.load("[execution]\nparallel=16")["execution"]["parallel"], 16)

    def test_invalid_policy(self):
        bad = ["[[execution]]", "[execution]\nunknown=true"]
        bad += ["[execution]\nparallel=" + value
                for value in ("0", "-1", "17", "true", "1.0", '"2"')]
        for key in ("independent", "reusable"):
            bad += [f"[execution]\n{key}={value}" for value in
                    ('"demo"', '["missing"]', '["demo","demo"]', '[1]', '[""]')]
        for policy in bad:
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.load(policy)

    def test_reuse_requires_evidence(self):
        spec = self.load('[execution]\nindependent=["other"]\nreusable=["demo"]')
        proof = dict(same_run=True, passed=True, equivalent_inputs=True)
        self.assertFalse(plan.can_reuse(spec, "demo"))
        for key in proof:
            for value in (False, None, "unknown"):
                self.assertFalse(plan.can_reuse(spec, "demo", **{**proof, key: value}))
        self.assertTrue(plan.can_reuse(spec, "demo", **proof))
        self.assertFalse(plan.can_reuse(spec, "other", **proof))

    def test_revision_impact(self):
        old = self.load('[execution]\nindependent=["other"]')
        before = {task["id"]: task for task in old["tasks"]}
        args = SimpleNamespace(reason=[], recheck=[])
        for policy, a, b in [
            ("", "keep", "recheck"),
            ('[execution]\nindependent=["other"]\nparallel=2', "keep", "recheck"),
            ('[execution]\nindependent=["other"]\nreusable=["demo"]', "recheck", "keep"),
        ]:
            with self.subTest(policy=policy):
                new = self.load(policy)
                result = replan._analysis(old, new, before, set(before), {}, {replan.PLAN},
                                          set(), set(), args, {})
                self.assertEqual(result["changes"]["execution"],
                                 dict(old=old["execution"], new=new["execution"]))
                self.assertEqual(result["impact"], dict(a=a, b=b, last="recheck"))

    def test_preview_and_stale_approval(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        stale = p.prepare("demo")
        path = p.root / ".milestone/plan.toml"
        path.write_text(path.read_text() + '\n[execution]\nparallel=2\n'
                        'independent=["demo"]\nreusable=["demo"]')
        p.git("commit", "-qam", "Change check policy")
        data = json.loads(p.cli("preview", *p.providers, "--pairs", "2", "--json"))
        self.assertEqual(data["milestone"]["execution"],
                         dict(parallel=2, independent=["demo"], reusable=["demo"]))
        self.assertNotEqual(data["token"], stale[-1])
        p.cli(*stale, ok=False)
        self.assertFalse(p.log.exists())
