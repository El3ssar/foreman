"""Runtime inventory and bounded staging for Foreman release archives."""

from pathlib import Path
import re
import tarfile
import zlib

MAX_COMPRESSED = 8 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
SKILLS = tuple("milestone-" + name for name in ("map", "roadmap", "plan", "replan", "run"))
MODULES = (
    "__init__", "activity", "assets", "capacity", "checks", "cli", "delegation",
    "design", "display", "engine", "feed", "handoff", "launcher", "lifecycle",
    "managed", "ownership", "plan", "projection", "recovery", "registry", "replan",
    "report", "runner", "scheduler", "stages", "timeline", "waiting", "workers",
)
RUNTIME_FILES = frozenset({
    "install", "milestone", "LICENSE", "CHANGELOG.md", "kit/VERSION",
    *(f"kit/{name}.py" for name in MODULES),
    *(f"skills/{skill}/{file}" for skill in SKILLS for file in ("SKILL.md", "agents/openai.yaml")),
})


def file_mode(name):
    return 0o755 if name in ("install", "milestone") else 0o644


def package_name(version):
    if not isinstance(version, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("Invalid Foreman version")
    return "foreman-" + version


def check_version(files, version):
    package_name(version)
    if files["kit/VERSION"] != (version + "\n").encode():
        raise ValueError("Unexpected kit/VERSION")
    heading = re.search(rb"^##[ \t]+([^\n]*)", files["CHANGELOG.md"], re.MULTILINE)
    if not heading or heading[1] != version.encode():
        raise ValueError("First changelog release must match kit/VERSION")


def directories(root):
    return {str(parent) for name in RUNTIME_FILES for parent in (Path(root) / name).parents
            if parent != Path(".")}


def _expand(payload):
    if not isinstance(payload, bytes) or not 0 < len(payload) <= MAX_COMPRESSED:
        raise ValueError("Invalid compressed release size")
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        data = decoder.decompress(payload, MAX_EXPANDED + 1)
    except zlib.error as exc:
        raise ValueError("Invalid gzip release") from exc
    if len(data) > MAX_EXPANDED or not decoder.eof or decoder.unused_data:
        raise ValueError("Oversized, incomplete or trailing gzip data")
    return data


def _contents(data, root):
    # Read individual USTAR headers so extension records cannot rewrite paths,
    # hide duplicate entries or request sparse expansion.
    block = tarfile.BLOCKSIZE
    expected = {f"{root}/{name}": name for name in RUNTIME_FILES}
    dirs = directories(root)
    files = {}
    seen = set()
    offset = 0
    while offset < len(data):
        header = data[offset:offset + block]
        if header == bytes(block):
            if len(data) % block or len(data) - offset < 2 * block or any(data[offset:]):
                raise ValueError("Invalid tar ending")
            if files.keys() != RUNTIME_FILES:
                raise ValueError("Incomplete Foreman release")
            return files
        try:
            member = tarfile.TarInfo.frombuf(header, "ascii", "strict")
            if member.tobuf(tarfile.USTAR_FORMAT, "ascii", "strict") != header:
                raise ValueError("Noncanonical tar header")
        except (tarfile.TarError, UnicodeError, OverflowError) as exc:
            raise ValueError("Invalid tar header") from exc
        name = member.name
        if name in seen or member.linkname or member.size < 0:
            raise ValueError("Duplicate or invalid release member")
        seen.add(name)
        offset += block
        if name in dirs and member.type == tarfile.DIRTYPE and member.mode == 0o755 and not member.size:
            continue
        path = expected.get(name)
        if path is None or member.type != tarfile.REGTYPE or member.mode != file_mode(path):
            raise ValueError("Unexpected release file, type or mode")
        end = offset + member.size
        padded = end + (-end % block)
        if padded > len(data) or any(data[end:padded]):
            raise ValueError("Invalid release file length or padding")
        files[path] = data[offset:end]
        offset = padded
    raise ValueError("Missing tar ending")


def stage(payload, version, destination):
    """Validate the entire release before creating a new private staging directory."""
    root = package_name(version)
    files = _contents(_expand(payload), root)
    check_version(files, version)
    destination = Path(destination)
    destination.mkdir(mode=0o700)
    for directory in sorted(directories(root)):
        (destination / directory).mkdir(mode=0o700)
    package = destination / root
    for name, content in files.items():
        path = package / name
        with path.open("xb") as stream:
            stream.write(content)
        path.chmod(file_mode(name))
    return package
