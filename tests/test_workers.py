import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.workers import invoke


class Workers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.log = self.root / "logs" / "worker.log"
        env = patch.dict(os.environ, PATH=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def stub(self, name, body):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\nimport os, sys, json, pathlib\n"
                        "role = os.environ['MILESTONE_ROLE']\n"
                        "prompt = sys.stdin.read()\n"
                        "assert 'target' in prompt and role in prompt and 'blocked' in prompt\n"
                        "argv = sys.argv\n"
                        "print('diagnostics', file=sys.stderr)\n" + body)
        path.chmod(0o700)
        return str(path)

    def call(self, provider, role="reviewer", timeout=5):
        return invoke(provider, role, self.root, "target", timeout, self.log)

    def test_custom_path(self):
        worker = self.stub("my worker", """
print(json.dumps(dict(verdict='done', message=os.getcwd())))
""")
        self.assertEqual(self.call(worker, "coder"), dict(verdict="done", message=str(self.root)))
        self.assertIn("diagnostics", self.log.read_text())
        self.assertIn("done", self.log.read_text())

    def test_codex(self):
        stub = """
assert argv[1] == "exec" and argv[-1] == "-"
assert argv[argv.index('--sandbox')+1] == ('read-only' if role=='reviewer' else 'workspace-write')
schema = json.loads(pathlib.Path(argv[argv.index('--output-schema')+1]).read_text())
assert not schema['additionalProperties']
print('{"verdict":"pass","message":"ignore stdout"}')
"""
        self.stub("codex", stub)
        with self.assertRaises(RuntimeError):
            self.call("codex")
        self.stub("codex", stub + """
pathlib.Path(argv[argv.index('--output-last-message')+1]).write_text(
    '{"verdict":"blocked","message":"missing info"}')
""")
        for role in ("coder", "reviewer"):
            self.assertEqual(self.call("codex", role)["verdict"], "blocked")

    def test_claude(self):
        stub = """
assert '--restricted' in argv and '--strict-mcp-config' in argv
assert argv[argv.index('--tools')+1] == 'Read,Glob,Grep' + (',Edit,Write' if role == 'coder' else '')
assert argv[argv.index('--permission-mode')+1] == ('dontAsk' if role=='reviewer' else 'acceptEdits')
result = json.dumps(dict(verdict='revise' if role=='reviewer' else 'done', message='explanation'))
result = '```json\\n' + result + '\\n```'
print(json.dumps(dict(type='result', subtype='success', is_error=False, result=result)))
"""
        self.stub("claude", stub)
        self.assertEqual(self.call("claude")["verdict"], "revise")
        self.assertEqual(self.call("claude", "coder")["verdict"], "done")
        self.stub("claude", stub.replace('is_error=False', 'is_error=True'))
        with self.assertRaises(RuntimeError):
            self.call("claude")

    def test_reject_ambiguous_malformed_or_wrong_role(self):
        valid = '{"verdict":"pass","message":"yes"}'
        for raw in [valid + valid, valid + " ok", "prose " + valid, "{}", "[]",
                    valid.replace("yes", " "), valid.replace("pass", "done"),
                    valid.replace("pass", 'revise","verdict":"pass'),
                    valid.replace("pass", 'pass","extra":"extra')]:
            worker = self.stub("broken", f"print({raw!r})")
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                self.call(worker)
        with self.assertRaisesRegex(RuntimeError, "exited 1"):
            self.call(self.stub("broken", f"print({valid!r});sys.exit(1)"))

    def test_timeout_cleans_up_children(self):
        worker = self.stub("sleep", """
import subprocess, time
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.3); open('leak', 'w').close()"])
time.sleep(30)
""")
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.call(worker, timeout=1)
        time.sleep(0.7)
        self.assertFalse((self.root / "leak").exists())
