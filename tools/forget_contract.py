"""Owner confirmation and blocked lifecycle operations in disposable client homes."""
from contextlib import chdir, suppress
import ast
import errno
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import shutil
import socket
import subprocess
import sys
import termios
import time
from unittest.mock import patch
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.release_contract import Installed, ROOT, VERSION
from tests import test_pilot


def terminal(command, cwd, phrase, reply, at_prompt=None):
    """Wait for the prompt on a real terminal, then act before sending consent."""
    master, slave = pty.openpty()
    try:
        process = subprocess.Popen(command, cwd=cwd, stdin=slave, stdout=slave, stderr=slave,
                                   start_new_session=True)
    finally:
        os.close(slave)
    data = b""
    sent = False
    try:
        deadline = time.monotonic() + 30
        while True:
            if not select.select([master], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError("Confirmation did not finish")
            try:
                chunk = os.read(master, 8192)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            data += chunk
            if not sent and phrase.encode() in data:
                if at_prompt:
                    at_prompt(data.decode())
                os.write(master, (reply + "\n").encode())
                sent = True
        return process.wait(timeout=5), data.decode(), sent
    finally:
        os.close(master)
        if process.returncode is None:
            process.kill()
            process.wait()


NO_DELETION = (r"(?=[^.]{0,100}\b(?:data|files)\b)"
               r"(?:\b(?:no|never|not|doesn't|won't)\b[^.]{0,80}(?:delet|remov|touch|chang)"
               r"|\b(?:preserv|keep|leave)\w*[^.]{0,50}(?:data|files)"
               r"|\b(?:data|files)\b[^.]{0,80}(?:not |never |un)(?:delet|remov|touch|chang))")


class Instructions(unittest.TestCase):
    def test_owner_workflow(self):
        text = " ".join((ROOT / "README.md").read_text().split())
        for phrase in ("milestone forget --list", "milestone forget ID", "FORGET ID"):
            self.assertIn(phrase, text)
        # Keep recovery guidance near the command, not incidental release notes.
        start = text.index("milestone forget --list")
        guide = text[max(0, start - 650):start + 1700].lower()
        self.assertRegex(guide, r"permanent\w*[^.]{0,80}(delet|remov|absen|gone|missing)")
        self.assertRegex(guide, r"\b(move|moving|relocat)")
        self.assertRegex(guide, NO_DELETION)
        self.assertRegex(guide, r"restor\w*[^.]{0,100}(path|location|checkout|backup|project)")
        self.assertTrue(text.count("milestone forget --list") >= 2 or
                        re.search(r"re-?list|list\w*[^.]{0,60}again|(?:check|verify)[^.]{0,40}list", guide))
        self.assertRegex(guide, r"retry|try again|re-?run")
        self.assertRegex(guide, r"(never|do not|don't|must not)[^.]{0,80}(edit|modify|alter)[^.]{0,60}registry")
        self.assertNotRegex(guide, r"(?:^|[.!?] )(?:please |manually )?(?:edit|modify|alter) (?:the )?registry")


class Forget(Installed):
    def setUp(self):
        super().setUp()
        self.install("--managed", "--auto-update")
        self.registry = self.home / ".local/share/foreman/registry.json"

    def separate_project(self):
        # A newly allocated sibling could reuse a deleted directory's inode.
        parent = self.base / uuid.uuid4().hex
        parent.mkdir()
        with patch.object(self, "base", parent):
            return self.project()

    def projects(self):
        listing = json.loads(self.cmd(self.home, self.cli, "forget", "--list", "--json"))
        rows = listing["projects"]
        ids = {Path(row["path"]): row["id"] for row in rows}
        self.assertEqual(len(ids), len(rows))
        self.assertEqual(len(set(ids.values())), len(rows))
        for key in ids.values():
            self.assertRegex(key, r"^[A-Za-z0-9_-]+$")
        return ids

    def attempt(self, key, *, args=None, accept=False, reply=None, during=None, require_prompt=False):
        before = self.registry.read_bytes()
        phrase = "FORGET " + key

        def check(text):
            if during:
                during(text)
            if accept:
                body = text.lower()
                for term in ("warn", VERSION, "update", "uninstall"):
                    self.assertIn(term, body)
                self.assertIn("permanent", body)
                self.assertRegex(body, "mov|relocat")
                self.assertRegex(body, NO_DELETION)

        command = [self.cli, "forget", *(args if args is not None else [key])]
        code, output, sent = terminal(command, self.home, phrase, reply if reply is not None else phrase, check)
        if accept or require_prompt:
            self.assertTrue(sent, output)
        if accept:
            self.assertEqual(code, 0, output)
        else:
            self.assertGreater(code, 0, output)
            self.assertNotIn("Traceback", output)
            self.assertEqual(before, self.registry.read_bytes(), "refusal changed the registry")

    def redirected(self, key, *, tty_input):
        """One redirected stream must veto consent even with a terminal on stderr."""
        before = self.registry.read_bytes()
        phrase = ("FORGET " + key).encode()
        master, slave = pty.openpty()
        try:
            settings = termios.tcgetattr(slave)
            settings[3] &= ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, settings)
            if tty_input:
                os.write(master, phrase + b"\n")
            result = subprocess.Popen(
                [self.cli, "forget", key], cwd=self.home, start_new_session=True,
                stdin=slave if tty_input else subprocess.PIPE,
                stdout=subprocess.PIPE if tty_input else slave, stderr=slave)
            os.close(slave)
            slave = None
            # A PTY writer can block even during exit. Drain both streams while
            # the command runs, keeping each separate so split prompts survive.
            buffers = {master: bytearray()}
            if result.stdout:
                buffers[result.stdout.fileno()] = bytearray()
            pending = set(buffers)

            def drain(deadline):
                while pending:
                    left = deadline - time.monotonic()
                    ready = select.select(list(pending), [], [], left)[0] if left > 0 else []
                    if not ready:
                        raise subprocess.TimeoutExpired(result.args, 15)
                    for fd in ready:
                        try:
                            chunk = os.read(fd, 8192)
                        except OSError as exc:
                            if fd != master or exc.errno != errno.EIO:
                                raise
                            chunk = b""  # Linux PTY hangup.
                        if not chunk:
                            pending.remove(fd)
                        buf = buffers[fd]
                        buf.extend(chunk[:65536 - len(buf)])

            try:
                deadline = time.monotonic() + 15
                if result.stdin:
                    with suppress(BrokenPipeError), result.stdin:
                        result.stdin.write(phrase + b"\n")
                drain(deadline)
                result.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                try:
                    if result.returncode is None:
                        with suppress(ProcessLookupError):
                            os.killpg(result.pid, signal.SIGKILL)
                        try:
                            drain(time.monotonic() + 2)
                        finally:
                            result.wait(timeout=2)
                finally:
                    if result.stdout:
                        result.stdout.close()
            output = b"".join(buffers.values())
            self.assertLess(len(output), 65536)
            self.assertGreater(result.returncode, 0)
            self.assertNotIn(phrase, output, "redirected command prompted for consent")
            self.assertNotIn(b"Traceback", output)
            self.assertEqual(self.registry.read_bytes(), before)
        finally:
            if slave is not None:
                os.close(slave)
            os.close(master)

    def test_owner_consent_one_registration_and_real_recovery(self):
        first, second, kept = (self.separate_project() for _ in range(3))
        original = self.projects()
        key, other = original[first], original[second]
        self.assertEqual(original, self.projects())
        preserved = kept / ".milestone/capabilities.toml"
        before = preserved.read_bytes()
        shutil.rmtree(first)
        shutil.rmtree(second)
        self.publish_fixture()
        extra = self.project()  # A noninteractive automatic update must not guess.
        self.version()
        self.cmd(self.home, self.cli, "update", ok=False)
        self.cmd(self.home, self.cli, "uninstall", ok=False)
        self.assertEqual(self.projects()[first], key)
        self.assertEqual(self.projects()[second], other)

        # Even the correct words piped into the command cannot authorize removal.
        data = self.registry.read_bytes()
        refused = subprocess.run([self.cli, "forget", key], cwd=self.home, text=True,
                                 input="FORGET " + key + "\n", capture_output=True, timeout=30, start_new_session=True)
        self.assertGreater(refused.returncode, 0)
        self.assertEqual(data, self.registry.read_bytes())
        self.redirected(key, tty_input=True)
        self.redirected(key, tty_input=False)
        bypass = subprocess.run([self.cli, "forget", key, "--yes"], cwd=self.home, text=True,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=30, start_new_session=True)
        self.assertGreater(bypass.returncode, 0)
        self.assertEqual(data, self.registry.read_bytes())
        # Also challenge the parser on a real terminal with the full valid
        # response if an invalid selector is ever expanded into a valid ID.
        for args in ([key, "--yes"], [key, other], ["*"], [key[:-1]]):
            with self.subTest(args=args):
                self.attempt(key, args=args)
        self.attempt(key[:-1])
        self.attempt(str(first))
        self.attempt(key, reply="FORGET " + other, require_prompt=True)
        self.attempt(key, reply="yes", require_prompt=True)

        def check_while_prompted(text):
            self.assertIn(str(first), text)
            # Interactive consent may be arbitrarily slow. A read in a different
            # checkout must finish before this test supplies the typed reply.
            result = subprocess.run([self.cli, "status", "--json"], cwd=kept,
                                    text=True, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["phase"], "empty")

        self.attempt(key, accept=True, during=check_while_prompted)
        remaining = self.projects()
        self.assertNotIn(first, remaining)
        self.assertEqual(remaining[second], other)
        self.assertEqual(remaining[kept], original[kept])
        self.assertIn(extra, remaining)
        self.cmd(self.home, self.cli, "update", ok=False)
        self.version()
        self.attempt(other, accept=True, during=lambda text: self.assertIn(str(second), text))
        self.assertEqual(self.projects(), {k: remaining[k] for k in (kept, extra)})
        self.cmd(self.home, self.cli, "update")
        self.version("0.3.1")
        self.cmd(self.home, self.cli, "uninstall")
        self.assertFalse(os.path.lexists(self.cli))
        self.assertEqual(preserved.read_bytes(), before)
        self.assertFalse(first.exists() or second.exists())

    def test_live_renamed_replaced_and_reappearing(self):
        path = self.separate_project()
        key = self.projects()[path]
        file = Path(".milestone/capabilities.toml")
        before = (path / file).read_bytes()
        self.attempt(key)
        moved = path.rename(path.parent / "relocated")
        self.attempt(key)
        path.symlink_to(moved, target_is_directory=True)
        self.attempt(key)
        path.unlink()
        self.assertEqual((moved / file).read_bytes(), before)
        shutil.rmtree(moved)
        path.symlink_to(moved, target_is_directory=True)
        self.attempt(key)
        self.assertEqual(path.readlink(), moved)
        path.unlink()
        path.mkdir()
        (path / "private").write_text("owner data")
        self.attempt(key)
        self.assertEqual((path / "private").read_text(), "owner data")
        shutil.rmtree(path)

        def restore(_):
            path.mkdir()
            (path / "restored").write_text("user work")

        self.attempt(key, during=restore, require_prompt=True)
        self.assertEqual((path / "restored").read_text(), "user work")

    def test_missing_or_unreadable_parent_and_stale_identity(self):
        parent = self.base / "parent"
        parent.mkdir()
        with patch.object(self, "base", parent):
            project = self.project()
        key = self.projects()[project]
        alternate = parent.rename(self.base / "renamed parent")
        self.attempt(key)
        parent.mkdir()
        self.attempt(key)
        parent.rmdir()
        alternate.rename(parent)
        shutil.rmtree(project)
        previous = parent.stat().st_mode
        parent.chmod(0)
        try:
            self.attempt(key)
        finally:
            parent.chmod(previous)
        self.attempt(key, accept=True)
        self.cmd(parent, "git", "init", "-qb", "main", project)
        self.cmd(project, "git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "--allow-empty", "-qm", "Start")
        self.cmd(project, self.cli, "init")
        new = self.projects()[project]
        self.assertNotEqual(new, key)
        shutil.rmtree(project)
        self.attempt(key)
        self.assertEqual(self.projects()[project], new)

    def test_linked_checkout_is_not_an_absent_project(self):
        repo = self.project()
        linked = self.base / "linked"
        self.cmd(repo, "git", "worktree", "add", "-q", "--detach", linked, "HEAD")
        self.cmd(linked, self.cli, "init")
        key = self.projects()[repo]
        text = (linked / ".git").read_bytes()
        shutil.rmtree(repo)
        self.attempt(key)
        self.assertEqual((linked / ".git").read_bytes(), text)
        self.assertTrue((linked / ".milestone/capabilities.toml").is_file())

    def test_corrupt_registration_is_not_authority(self):
        repo = self.project()
        key = self.projects()[repo]
        shutil.rmtree(repo)
        self.registry.chmod(0o600)
        self.registry.write_bytes(self.registry.read_bytes()[:-3])
        self.attempt(key)
        self.cmd(self.home, self.cli, "uninstall", ok=False)
        self.assertTrue(self.cli.is_file())

    def test_running_then_held_project_cannot_be_forgotten(self):
        pilot = test_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        with patch.object(test_pilot, "CLI", self.cli), patch.object(test_pilot, "CANDIDATE", self.cli), \
                socket.socket(socket.AF_UNIX) as gate:
            address = pilot.root.parent / "gate"
            with chdir(address.parent):
                gate.bind(address.name)
            gate.settimeout(45)
            gate.listen()
            restore = pilot.script_reviewer(f"""
if name == 'ask':
    import socket
    from contextlib import chdir
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(60)
        with chdir({str(address.parent)!r}):
            client.connect({address.name!r})
        assert client.recv(1) == b'G'
    verdict = 'blocked'
""")
            args = pilot.prepare("ask")
            key = self.projects()[pilot.root]
            # Move beyond the parent to remove the directory entry during the
            # attempt. Restore it before letting the real scripted reviewer exit.
            def disconnect():
                other = pilot.root.parent / "elsewhere"
                other.mkdir(exist_ok=True)
                parked = pilot.root.rename(other / "saved")
                try:
                    self.attempt(key)
                finally:
                    parked.rename(pilot.root)

            with subprocess.Popen([self.cli, *args], cwd=pilot.root, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True) as driver:
                with gate.accept()[0] as peer:
                    try:
                        disconnect()
                    finally:
                        peer.sendall(b"G")
                output, _ = driver.communicate(timeout=60)
                self.assertEqual(driver.returncode, 2, output)
            restore()
            held = pilot.status()
            self.assertEqual(list(held["questions"]), ["ask"])
            checkpoint = pilot.root / ".git/milestone-kit" / held["token"] / "state.json"
            saved, calls = checkpoint.read_bytes(), pilot.log.read_bytes()
            disconnect()
            self.assertEqual(checkpoint.read_bytes(), saved)
            self.assertEqual(pilot.log.read_bytes(), calls)
            pilot.cli("resume", "--answer", "ask", "Keep initial")
            self.assertEqual(pilot.status()["answers"], [["ask", "Keep initial"]])
            self.assertEqual(pilot.log.read_text().splitlines().count("coder ask"), 1)
            disconnect()  # Audited, not yet accepted.




if __name__ == "__main__":
    unittest.main()
