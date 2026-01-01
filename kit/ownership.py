"""Exact task rights and lossless committed tree comparisons."""
import os
from pathlib import Path
import subprocess
import unicodedata


def canonical(part):
    return unicodedata.normalize("NFKC", part).casefold()


def _tree(root, revision):
    directories = {}
    if revision == "HEAD" and not (root / ".git").exists():
        # Standalone plan parsing outside a repository.
        return directories
    result = subprocess.run(["git", "--no-replace-objects", "ls-tree", "-rtz", revision],
                            cwd=root, capture_output=True)
    if result.returncode:
        raise ValueError("Cannot inspect committed ownership paths. Commit the plan first.")
    for entry in result.stdout.split(b"\0")[:-1]:
        info, raw = entry.split(b"\t", 1)
        path = Path(os.fsdecode(raw))
        names = directories.setdefault(path.parent, {})
        key = canonical(path.name)
        names[key] = (None if key in names else path.name, info.split()[0])
    return directories


def validate(root, tasks, frozen, revision="HEAD"):
    directories = _tree(root, revision)
    owners, ancestors, spellings = {}, {}, {}
    frozen = {canonical(p) for p in frozen}
    for task in tasks:
        key = task["id"]
        prior = ancestors[key] = set(task["after"])
        for parent in task["after"]:
            prior.update(ancestors[parent])
        for name in task["owns"]:
            path = Path()
            for part in name.split("/"):
                folded = canonical(part)
                if (folded in ("", ".", "..", ".git", ".milestone", "git~1",
                               ".gitignore", ".gitmodules", ".gitattributes", ".mailmap")
                        or part != part.strip() or folded.endswith((".", " "))
                        or any(c in folded for c in "/\\:*?[]<>|")
                        or any(unicodedata.category(c).startswith("C") for c in part)
                        or unicodedata.normalize("NFC", part) != part):
                    raise ValueError(f"{key}: unsafe ownership path {name!r}")
                actual, mode = directories.get(path, {}).get(folded, (part, None))
                if actual != part or spellings.setdefault((path, folded), part) != part:
                    raise ValueError(f"{key}: path alias {name!r}")
                path /= part
                allowed = (b"100644", b"100755") if path == Path(name) else (b"040000",)
                if mode is not None and mode not in allowed:
                    raise ValueError(f"{key}: expected ordinary file path {name!r}")
            if canonical(name) in frozen:
                raise ValueError(f"{key}: protected ownership path {name!r}")
            if name in owners and owners[name] not in prior:
                raise ValueError(f"{key} and {owners[name]} need explicit ordering for {name!r}")
            owners[name] = key
    for name in owners:
        if any(str(p) in owners for p in Path(name).parents):
            raise ValueError(f"File/directory ownership conflict at {name!r}")


def subset(spec, names):
    allowed = {p for task in spec["tasks"] for p in task["owns"]}
    if not isinstance(names, list) or not names or len(set(names)) != len(names) or set(names) - allowed:
        raise ValueError("Repair requires --owns PATH for each distinct approved file. Replan for new paths.")
    return names


def changes(root, base, tip):
    result = subprocess.run(
        ["git", "--no-replace-objects", "diff", "--raw", "-z", "--no-renames",
         "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", base, tip, "--"],
        cwd=root, capture_output=True)
    if result.returncode:
        raise RuntimeError(os.fsdecode(result.stderr))
    fields = result.stdout.split(b"\0")
    if fields.pop() or len(fields) % 2:
        raise RuntimeError("Incomplete tree comparison")
    return {os.fsdecode(name): tuple(info[1:].split()[:2])
            for info, name in zip(fields[::2], fields[1::2])}


def enforce(delta, task):
    invalid = [repr(name) for name, modes in delta.items()
               if name not in task["owns"] or not set(modes) <= {b"100644", b"100755", b"000000"}]
    if invalid:
        raise ValueError(f"{task['id']} may edit only owned ordinary files. Restore " + ", ".join(invalid))
