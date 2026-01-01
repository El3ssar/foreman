"""Exact check inputs from an isolated candidate checkout."""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess

from . import ownership, plan, workers


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def ordinary(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected an ordinary file without links")
    return info


def committed(root, revision, name):
    """Require the exact tree entry, including spelling and ordinary Git mode."""
    raw = subprocess.check_output(
        ["git", "--no-replace-objects", "--literal-pathspecs", "ls-tree", "-z",
         revision, "--", name], cwd=root, stderr=subprocess.DEVNULL)
    info, _, spelling = raw.partition(b"\t")
    mode, kind, oid = info.split()
    if (spelling != os.fsencode(name) + b"\0" or kind != b"blob"
            or mode not in (b"100644", b"100755")):
        raise ValueError("Missing or unsafe committed input")
    return mode, oid


def copy_verified(root, name, entry, destination):
    """Hash the same stream we copy, both for Git and for projection evidence."""
    path = plan._path(root, name)
    info = ordinary(path)
    mode, oid = entry
    blob = hashlib.new("sha1" if len(oid) == 40 else "sha256")
    blob.update(f"blob {info.st_size}\0".encode())
    content = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            blob.update(chunk)
            content.update(chunk)
            destination.write(chunk)
    if (blob.hexdigest().encode() != oid
            or bool(info.st_mode & stat.S_IXUSR) != (mode == b"100755")):
        raise ValueError("Checkout differs from committed input")
    return info.st_mode, content.hexdigest()


def declaration(root, sha, base, name):
    """Only a declaration unchanged from approval can authorize substitution."""
    try:
        key = ".milestone/closed-inputs.json"
        entry = committed(root, sha, key)
        if base and base != sha and committed(root, base, key) != entry:
            return None
        raw = io.BytesIO()
        identity = copy_verified(root, key, entry, raw)
        entries = workers._object(raw.getvalue())
        for files in entries.values():
            if not isinstance(files, list) or not all(
                    isinstance(f, str) and Path(f).is_absolute() and "\0" not in f for f in files):
                return None
        return identity, entries[name]
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError):
        return None


def snapshot(root):
    """Retain local identity for mutation detection only, never across checkouts."""
    files, identities = {}, {}

    def visit(path):
        key = path.relative_to(root).as_posix()
        info = path.lstat()
        identities[key] = (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns)
        if stat.S_ISDIR(info.st_mode):
            files[key] = (info.st_mode, None)
            for child in path.iterdir():
                visit(child)
        else:
            ordinary(path)
            with path.open("rb") as stream:
                files[key] = (info.st_mode, hashlib.file_digest(stream, "sha256").hexdigest())

    visit(root)
    return files, identities


def project(root, sha, paths, target):
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) for p in paths):
        raise ValueError("Invalid source list")
    ownership.validate(root, [dict(id="sources", after=[], owns=paths)], [], sha)
    target.mkdir()
    expected = {".": (target.stat().st_mode, None)}
    for name in paths:
        entry = committed(root, sha, name)
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        for parent in Path(name).parents:
            if parent != Path("."):
                mode = (root / parent).stat().st_mode
                (target / parent).chmod(stat.S_IMODE(mode))
                expected[parent.as_posix()] = (mode, None)
        with dest.open("xb") as dst:
            mode, content = copy_verified(root, name, entry, dst)
        dest.chmod(stat.S_IMODE(mode))
        expected[name] = (mode, content)
    result = snapshot(target)
    if result[0] != expected:
        raise ValueError("Incorrect source projection")
    return result


def inputs(directory, base, policy, name, files, closure, argv, timeout):
    if closure is None:
        return None
    try:
        dependencies = []
        for value in [argv[0], *closure[1]]:
            path = Path(value)
            if not path.is_absolute() or not path.is_file():
                return None
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            dependencies.append((str(path.resolve(strict=True)), path.stat().st_mode, digest))
        return fingerprint(["projection-v1", str(directory.resolve()), base, policy, name,
                            files, closure, argv, timeout, dependencies,
                            sorted(os.environ.items()), list(os.uname())])
    except (OSError, ValueError, RuntimeError):
        return None
