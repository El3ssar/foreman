"""Run the real offline demo and inspect its Git, review and acceptance evidence."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = '''import sys
from distance import distance
if sys.argv[1]=="forward":
    assert distance(2, 5)==3
else:
    assert distance(5, 2)==3
'''


def verify(home):
    env = dict(os.environ, HOME=str(home), TMPDIR=str(home), CODEX_HOME=str(home / ".codex"),
               CLAUDE_CONFIG_DIR=str(home / ".claude"), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
    env.pop("PYTHONOPTIMIZE", None)
    for name in ("claude", "codex"):
        stub = home / name
        stub.write_text('#!/bin/sh\ntouch "$HOME/provider-called"\nexit 91\n')
        stub.chmod(0o700)
    env["PATH"] = str(home) + os.pathsep + env["PATH"]

    def run(cwd, *args):
        p = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=100)
        if p.returncode:
            raise RuntimeError(f"{Path(args[0]).name} failed: {p.stderr[:220]}")
        return p.stdout

    text = run(ROOT, ROOT / "demo")
    repo, = home.glob("*/project")
    assert str(repo.parent) in text and "git diff" in text
    assert not (home / "provider-called").exists()
    state = json.loads(run(repo, ROOT / "milestone", "status", "--json"))
    task = state["tasks"]["implement"]
    base, tip = state["base"], state["tip"]
    assert state["phase"] == "ready" and task["rounds"] == 2 and task["integrated"] == tip
    assert state["audit"]["verdict"] == "pass" and state["audit"]["head"] == tip
    assert state["ref"].removeprefix("refs/heads/") in text
    assert state["options"]["coder"] == state["options"]["reviewer"] == str(repo.parent / "worker")
    assert state["design_context"]
    receipt, = (repo / ".git/milestone-kit/design").glob("*.json")
    assert json.loads(receipt.read_text())["result"]["verdict"] == "pass"
    assert run(repo, "git", "show", base + ":examples.py") == EXAMPLES
    spec = tomllib.loads((repo / ".milestone/plan.toml").read_text())
    assert spec["tasks"][0]["checks"] == ["forward"]
    assert spec["tasks"][0]["owns"] == ["distance.py"]
    assert spec["protected"] == ["examples.py"] and spec["acceptance"] == ["reverse"]
    for name in ("forward", "reverse"):
        assert spec["checks"][name] == ["python3", "examples.py", name]
    assert run(repo, "git", "rev-parse", "main").strip() == base
    assert run(repo, "git", "rev-parse", state["ref"]).strip() == tip
    assert run(repo, "git", "diff", "--name-only", base, tip).strip() == "distance.py"
    assert not run(repo, "git", "status", "--porcelain")
    folder = Path(task["folder"]).resolve()
    assert folder.is_relative_to(repo / ".git/milestone-kit")
    first, last = [json.loads((folder / str(n) / "verdict.json").read_text()) for n in (1, 2)]
    assert first["verdict"] == "revise" and "Reversed endpoints" in first["message"]
    assert last["verdict"] == "pass" and last["head"] == tip and first["head"] != tip
    passed = {(c["head"], c["name"]) for c in state["verification"]["checks"] if c["outcome"] == "passed"}
    assert {(first["head"], "forward"), (tip, "forward"), (tip, "reverse")} <= passed
    run(repo, "git", "fetch", "-q", str(folder / "1/candidate.bundle"), "refs/heads/approved")
    assert run(repo, "git", "rev-parse", "FETCH_HEAD").strip() == first["head"]
    for sha, expected in ((first["head"], -3), (tip, 3)):
        source = run(repo, "git", "show", sha + ":distance.py")
        exercise = home / sha
        exercise.mkdir()
        (exercise / "examples.py").write_text(EXAMPLES)
        (exercise / "distance.py").write_text(source)
        run(exercise, "python3", "-B", "examples.py", "forward")
        reverse = subprocess.run(["python3", "-B", "examples.py", "reverse"], cwd=exercise,
                                 capture_output=True, text=True, env=env, timeout=10)
        if sha == tip:
            assert reverse.returncode == 0
        else:
            assert reverse.returncode != 0 and "AssertionError" in reverse.stderr
        run(repo, sys.executable, "-IB", "-c", source + f"\nassert distance(2,5)==3 and distance(5,2)=={expected}")
    print("Demo verified: bad first result, review correction, independent acceptance, unchanged main")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run the demo check with assertions enabled")
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp).resolve())
