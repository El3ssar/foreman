"""Release builds and hostile update archives in disposable directories."""

import gzip
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from kit import assets
from tools import release


VERSION = "0.3.7"
ROOT = f"foreman-{VERSION}"


class Staging(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.destination = self.base / "new private stage"
        self.files = dict.fromkeys(assets.RUNTIME_FILES, b"fixture")
        self.files["kit/VERSION"] = (VERSION + "\n").encode()
        self.files["CHANGELOG.md"] = f"# Changes\n\n## {VERSION}\n".encode()

    def reject(self, payload):
        with self.assertRaises(ValueError):
            assets.stage(payload, VERSION, self.destination)
        self.assertFalse(self.destination.exists())

    def test_complete_payload_and_exclusive_destination(self):
        for module in ("assets", "feed", "launcher", "managed", "lifecycle", "registry"):
            self.assertIn(f"kit/{module}.py", self.files)
        payload = release.archive(self.files, VERSION)
        package = assets.stage(payload, VERSION, self.destination)
        self.assertEqual(package, self.destination / ROOT)
        self.assertEqual(self.destination.stat().st_mode & 0o077, 0)
        self.assertEqual({str(p.relative_to(package)) for p in package.rglob("*") if p.is_file()},
                         self.files.keys())
        for name, content in self.files.items():
            path = package / name
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(path.stat().st_mode & 0o777, 0o755 if name in ("install", "milestone") else 0o644)
        with self.assertRaises(FileExistsError):
            assets.stage(payload, VERSION, self.destination)

    def test_missing_and_inconsistent(self):
        for name in ("kit/registry.py", "install", "skills/milestone-map/agents/openai.yaml"):
            with self.subTest(name=name):
                self.reject(release.archive({k: v for k, v in self.files.items() if k != name}, VERSION))
        for name in ("kit/VERSION", "CHANGELOG.md"):
            self.reject(release.archive({**self.files, name: b"0.3.8\n"}, VERSION))
        self.reject(release.archive(self.files, "0.3.8"))

    def modified(self, **changes):
        # Replace a required file, so even accepting just one unsafe mode or
        # type would make the archive otherwise complete.
        raw = io.BytesIO(gzip.decompress(release.archive(self.files, VERSION)))
        info = tarfile.TarInfo(ROOT + "/LICENSE")
        info.mode = 0o644
        for key, value in changes.items():
            setattr(info, key, value)
        with tarfile.open(fileobj=raw) as tar:
            offset = tar.getmember(ROOT + "/LICENSE").offset
        raw.seek(offset)
        info.size = len(self.files["LICENSE"])
        raw.write(info.tobuf())
        return gzip.compress(raw.getvalue())

    def test_unsafe_members(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE,
                     tarfile.FIFOTYPE, tarfile.DIRTYPE, tarfile.CONTTYPE):
            with self.subTest(kind=kind):
                self.reject(self.modified(type=kind))
        for mode in (0o664, 0o777, 0o4644, 0o600):
            self.reject(self.modified(mode=mode))
        for name in ("../escape", "/absolute", ROOT + "/kit/../LICENSE", ROOT + "//LICENSE"):
            self.reject(self.modified(name=name))
        self.reject(release.archive({**self.files, "kit/extra.py": b""}, VERSION))
        self.assertFalse((self.base / "escape").exists())

    def test_duplicate_and_malformed_streams(self):
        payload = release.archive(self.files, VERSION)
        data = gzip.decompress(payload)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            offset = tar.getmember(ROOT + "/LICENSE").offset
            last = tar.getmembers()[-1]
        duplicate = data[offset:offset + 1024]
        self.reject(gzip.compress(data[:offset] + duplicate + data[offset:]))
        self.reject(gzip.compress(data[:last.offset_data + last.size]))
        self.reject(gzip.compress(data + b"x" * 512))
        for invalid in (b"", data, payload[:-1], payload + payload, b"bad", gzip.compress(b"bad")):
            self.reject(invalid)
        with patch.object(assets, "MAX_COMPRESSED", len(payload) - 1):
            self.reject(payload)
        with patch.object(assets, "MAX_EXPANDED", len(data) - 1):
            self.reject(payload)


class Builds(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.base / "source tree"
        self.output = self.base / "release assets"
        self.source.mkdir()
        self.enterContext(patch.dict(os.environ, dict(
            HOME=str(self.base), PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull, PYTHONDONTWRITEBYTECODE="1"), clear=True))
        self.git("init", "-q")
        for name in assets.RUNTIME_FILES | {"tools/release.py"}:
            src = release.ROOT / name
            dest = self.source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            dest.chmod(assets.file_mode(name))
        (self.source / "kit/VERSION").write_text(VERSION + "\n")
        self.log = self.source / "CHANGELOG.md"
        self.log.write_text(f"## {VERSION}\n\nFixture\n" + self.log.read_text())
        (self.source / "kit/unknown.py").write_text("private")
        self.commit()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.source, check=True)

    def commit(self):
        self.git("add", "-A")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "Release fixture")

    def build(self, output, success=True):
        result = subprocess.run([sys.executable, "-B", "tools/release.py", "build", "--output", output],
                                cwd=self.source, capture_output=True, timeout=60)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_spaced_paths_future_version_and_inventory(self):
        self.build(self.output)
        name = ROOT + ".tar.gz"
        payload = (self.output / name).read_bytes()
        self.assertEqual((self.output / "SHA256SUMS").read_text(),
                         f"{hashlib.sha256(payload).hexdigest()}  {name}\n")
        package = assets.stage(payload, VERSION, self.base / "expanded files")
        self.assertFalse((package / "kit/unknown.py").exists())
        self.assertEqual(subprocess.check_output([package / "milestone", "--version"],
                                                 cwd=self.base, text=True).strip(), f"Foreman {VERSION}")
        self.build(self.output, False)
        self.assertEqual((self.output / name).read_bytes(), payload)
        self.build(self.source / "out", False)
        self.assertFalse((self.source / "out").exists())

    def test_dirty_and_mismatched_heading(self):
        self.log.write_text(self.log.read_text() + "\nUncommitted change\n")
        self.build(self.output, False)
        self.assertFalse(self.output.exists())
        self.log.write_text("## 0.3.8\n" + self.log.read_text())
        self.commit()
        self.build(self.output, False)
        self.assertFalse(self.output.exists())

    def test_missing_committed_runtime_module_rejected(self):
        (self.source / "kit/registry.py").unlink()
        self.commit()
        result = self.build(self.output, False)
        self.assertIn(b"Missing release file kit/registry.py", result.stderr)
        self.assertFalse(self.output.exists())

    def test_committed_link_rejected(self):
        license_file = self.source / "LICENSE"
        license_file.unlink()
        license_file.symlink_to("CHANGELOG.md")
        self.commit()
        self.build(self.output, False)
        self.assertFalse(self.output.exists())
