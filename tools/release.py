"""Build Foreman release assets from a clean Git checkout."""

import argparse
import gzip
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
from kit import assets


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", "--no-replace-objects", *args], cwd=ROOT)


def committed_tree():
    commit = git("rev-parse", "--verify", "HEAD").strip().decode("ascii")
    if git("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        raise ValueError("Build requires a clean checkout")
    tree = {}
    for entry in git("ls-tree", "-rz", commit).split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            tree[path.decode("utf-8", "surrogateescape")] = metadata.decode("ascii").split()
    return tree


def read_files(tree, names):
    files = {}
    for name in sorted(names):
        if name not in tree:
            raise ValueError(f"Missing release file {name}")
        mode, kind, oid = tree[name]
        expected = 0o755 if name == "demo" else assets.file_mode(name)
        if kind != "blob" or mode != f"100{expected:o}":
            raise ValueError(f"Invalid committed type or mode for {name}")
        files[name] = git("cat-file", "blob", oid)
    return files


def committed_files():
    return read_files(committed_tree(), assets.RUNTIME_FILES)


def archive(files, version):
    root = assets.package_name(version)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for directory in sorted(assets.directories(root)):
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            tar.addfile(info)
        for name, content in sorted(files.items()):
            info = tarfile.TarInfo(f"{root}/{name}")
            info.mode = assets.file_mode(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    if buffer.tell() > assets.MAX_EXPANDED:
        raise ValueError("Release exceeds expanded size limit")
    compressed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=compressed, compresslevel=9, mtime=0) as stream:
        stream.write(buffer.getvalue())
    if compressed.tell() > assets.MAX_COMPRESSED:
        raise ValueError("Release exceeds compressed size limit")
    return compressed.getvalue()


def destination(output):
    output = Path(output)
    parent = output.parent.resolve(strict=True)
    if any(path.samefile(ROOT) for path in (parent, *parent.parents)):
        raise ValueError("Choose an output directory outside the source")
    return parent / output.name


def build(output):
    output = destination(output)
    files = committed_files()
    version = files["kit/VERSION"].decode("ascii").removesuffix("\n")
    assets.check_version(files, version)
    name = assets.package_name(version) + ".tar.gz"
    payload = archive(files, version)
    digest = hashlib.sha256(payload).hexdigest()
    output.mkdir(mode=0o700)
    with (output / name).open("xb") as stream:
        stream.write(payload)
    with (output / "SHA256SUMS").open("x", encoding="ascii") as stream:
        stream.write(f"{digest}  {name}\n")




def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    package = commands.add_parser("build")
    package.add_argument("--output", required=True, type=Path)
    package.set_defaults(action=build)


    args = parser.parse_args()
    try:
        args.action(args.output)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
