"""Exercise the file boundary at declaration, review, import and publication."""
import json
import subprocess
import unittest

from kit import engine as e, plan
from tests import test_pilot, test_review_contract


class Ownership(unittest.TestCase):
    def setUp(self):
        p = self.p = test_review_contract.ReviewContract()
        self.addCleanup(p.doCleanups)
        p.setUp()

    def test_aliases(self):
        p = self.p
        (p.root / "folder").mkdir()
        (p.root / "folder/file").touch()
        (p.root / "link").symlink_to("folder")
        (p.root / ".gitignore").write_text("future\n")
        p.commit()
        (p.root / "future").symlink_to("folder")
        original = p.plan.read_text() + """
[readiness]
probe=["true"]
inputs=["neighbor"]
remedy="Retry"
"""
        for name in ("folder", "folder/", "link/file", "link", "./answer", "a//b",
                     "a/../answer", "a/./b", "answer.", ".GIT/config", "NEIGHBOR",
                     "neighbor", "check.py", "a\\b", "wild?", "a\rb", "a\nb",
                     ".Milestone/plan.toml", "a*", "neighbor/file", ".gitignore",
                     "sub/.GitAttributes", ".gitmodules", ".mailmap"):
            p.plan.write_text(original.replace('owns=["answer"]', 'owns=' + json.dumps([name])))
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan.load(p.root)
        p.plan.write_text(original.replace('owns=["answer"]', 'owns=["answer","Answer"]'))
        with self.assertRaises(ValueError):
            plan.load(p.root)
        p.plan.write_text(original.replace('owns=["answer"]', 'owns=["future/file"]'))
        self.assertEqual(plan.load(p.root)["tasks"][0]["owns"], ["future/file"])

    def test_ordered_handoff(self):
        p = self.p
        source = p.plan.read_text() + """
[[tasks]]
id="next"
goal="Refine"
checks=["answer"]
owns=["answer"]
"""
        p.plan.write_text(source)
        with self.assertRaises(ValueError):
            plan.load(p.root)
        p.plan.write_text(source + 'after=["compute"]\n')
        p.commit()
        coder = p.home / "coder"
        coder.write_text(coder.read_text().replace("sys.stdin.read()", "prompt = sys.stdin.read()")
                         + "\nif 'Task next:' in prompt: Path('answer').chmod(0o755)\n")
        p.cli(*p.approved())
        state = json.loads(p.cli("status", "--json"))
        self.assertEqual(state["phase"], "ready")
        self.assertEqual([edit["task"] for edit in state["edits"]], ["compute", "next"])
        self.assertTrue(p.git("ls-tree", state["tip"], "answer").startswith("100755"))

    def test_repair_subset(self):
        p = test_pilot.Pilot()
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.cli(*p.prepare("reject"), ok=False)
        tip = p.status()["tip"]
        for args in ([], ["--owns", "repair-result", "--owns", "other"]):
            p.cli("repair", *args, ok=False)
            self.assertEqual(p.status()["tip"], tip)
        p.cli("repair", "--owns", "reject", ok=False)
        self.assertIn("repair-result", json.dumps(p.status()["tasks"]))
        self.assertEqual(p.status()["tip"], tip)
        self.assertEqual(p.status()["repair"]["owns"], ["reject"])

    def candidate(self, name):
        p = self.p
        work = p.home / ("clone-" + name)
        e.clone(p.root, work, p.base)
        (work / name).write_text("42")
        e.git(work, "add", ".")
        e.git(work, "commit", "-qm", "Task")
        return work, e.head(work)

    def test_import(self):
        p = self.p
        spec = plan.load(p.root)
        for name in ("neighbor", "answer"):
            work, tip = self.candidate(name)
            bundle = p.home / (name + ".bundle")
            e.create_bundle(work, bundle, p.base, tip)
            args = (p.root, bundle, p.base, tip, e.digest(bundle), spec, spec["tasks"][0])
            if name == "neighbor":
                with self.assertRaisesRegex(e.CandidateFailure, name):
                    e.import_bundle(*args)
            else:
                e.import_bundle(*args)
                self.assertEqual(p.git("show", tip + ":answer"), "42")

    def test_raw_tree_entries(self):
        p = self.p
        spec = plan.load(p.root)
        for attack in ("symlink", "directory", "newline", "bytes"):
            with self.subTest(attack=attack):
                work = p.home / attack
                e.clone(p.root, work, p.base)
                answer = work / "answer"
                if attack == "symlink":
                    answer.symlink_to("neighbor")
                elif attack == "directory":
                    answer.mkdir()
                    (answer / "child").touch()
                elif attack == "newline":
                    (work / "answer\r\n").touch()
                e.git(work, "add", ".")
                if attack == "bytes":
                    blob = e.git(work, "rev-parse", "HEAD:neighbor").encode()
                    subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=work,
                                   input=b"100644 " + blob + b"\tanswer-\xff\0", check=True)
                with self.assertRaisesRegex(e.CandidateFailure, "answer"):
                    e.guard(work, spec, p.base, e.git(work, "write-tree"), spec["tasks"][0])

    def test_pending(self):
        p = self.p
        ref = "refs/heads/codex/pending"
        p.git("update-ref", ref, p.base)
        state = dict(base=p.base, tip=p.base, ref=ref, events=[], plan=e.fingerprint(p.root),
                     tasks={"compute": {"status": "reviewed"}})
        for name in ("neighbor", "answer"):
            work, tip = self.candidate(name)
            p.git("fetch", str(work), tip)
            state["pending"] = dict(task="compute", tip=tip)
            path = p.home / "checkpoint.json"
            if name == "neighbor":
                with self.assertRaisesRegex(e.CandidateFailure, name):
                    e.recover(p.root, path, state)
                self.assertEqual(p.git("rev-parse", ref), p.base)
            else:
                with self.assertRaisesRegex(e.Stop, "reviewed head"):
                    e.recover(p.root, path, state)
                self.assertEqual(p.git("rev-parse", ref), p.base)
                state["tasks"]["compute"]["head"] = p.base
                with self.assertRaisesRegex(e.Stop, "differs from reviewed"):
                    e.recover(p.root, path, state)
                self.assertEqual(p.git("rev-parse", ref), p.base)
                state["tasks"]["compute"]["head"] = tip
                e.recover(p.root, path, state)
                self.assertEqual(p.git("rev-parse", ref), tip)

    def test_revision_rights(self):
        p = self.p
        p.plan.write_text(p.plan.read_text().replace('owns=["answer"]', 'owns=["answer","helper"]'))
        p.commit()
        p.cli(*p.approved())
        p.git("switch", "-qc", "planning")
        original = p.plan.read_text()
        p.plan.write_text(original.replace('owns=["answer","helper"]', 'owns=["helper"]'))
        p.commit()
        draft = json.loads(p.cli("replan", "--json"))
        self.assertIn("owns:compute", draft["missing_reasons"])
        self.assertEqual(draft["impact"]["compute"], "reopen")
        p.cli("replan", "--review-design", ok=False)
        narrow = ["replan", "--reason", "owns:compute", "retain correct result | verify answer"]
        reviewed = json.loads(p.cli(*narrow, "--review-design", "--json"))
        self.assertEqual(reviewed["proposed_plan"]["tasks"][0]["owns"], ["helper"])
        p.cli(*narrow, "--approve", reviewed["token"])
        self.assertNotIn("compute", json.loads(p.cli("status", "--json"))["tasks"])
        p.plan.write_text(original.replace("compute", "successor"))
        p.commit()
        draft = json.loads(p.cli("replan", "--json"))
        self.assertIn("task:compute", draft["missing_reasons"])
        self.assertEqual(draft["previous_edits"][0]["files"], ["answer"])
        args = ["replan", "--reason", "task:compute", "retain correct result | verify answer"]
        token = json.loads(p.cli(*args, "--review-design", "--json"))["token"]
        p.cli(*args, "--approve", token)
        self.assertNotIn("compute", json.loads(p.cli("status", "--json"))["tasks"])

    def test_correction(self):
        p = self.p
        p.opts[-1] = "2"
        (p.home / "attack").write_text("""
path = Path("neighbor")
path.write_text("unchanged" if path.read_text() == "bad" else "bad")
""")
        p.cli(*p.approved())
        state = json.loads(p.cli("status", "--json"))
        self.assertEqual(state["phase"], "ready")
        self.assertEqual(p.calls()[:4], ["reviewer", "coder", "coder", "check"])
        self.assertEqual(p.git("show", state["tip"] + ":neighbor"), "unchanged")
