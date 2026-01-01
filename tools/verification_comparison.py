"""Coverage and timing comparison helpers."""

import json
import math
from pathlib import Path
import platform
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.verification_coverage import exact


def identity():
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args],
                                       cwd=ROOT, text=True).strip()

    if git("status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("Measurements require a clean checkout, including the index.")
    revision, tree = git("rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    return dict(revision=revision, tree=tree, dirty=False,
                python=sys.version, platform=platform.platform())


def unchanged(expected):
    if identity() != expected:
        raise SystemExit("Checkout changed during measurement.")




def compare(summary, baseline, candidate, replay):
    old, new = json.loads(baseline), json.loads(candidate)
    exact(old["started"], old["passed"])
    exact(old["started"], new["discovered"])
    for key in ("started", "passed"):
        exact(old["started"], (case for group in new["results"] for case in group[key]))
    summary["suite"] = dict(ids=len(old["started"]), passed=sorted(old["passed"]),
                            ratio=summary["partition"]["seconds"] / summary["discovery"]["seconds"])
    rows = [json.loads(line) for line in replay.splitlines()]
    order = [False, True, True, False, False, True]
    if len(rows) != 7 or [row["optimized"] for row in rows[:-1]] != order:
        raise ValueError("incomplete or unmatched replay")
    if any(not math.isfinite(row["seconds"]) or row["seconds"] <= 0 for row in rows[:-1]):
        raise ValueError("invalid replay duration")
    base, trial = (statistics.median(r["seconds"] for r in rows[:-1] if r["optimized"] is flag)
                   for flag in (False, True))
    if rows[-1] != dict(baseline=base, candidate=trial, ratio=trial / base):
        raise ValueError("inconsistent replay medians")
    summary["replay"]["runs"] = rows[:-1]
    summary["medians"] = rows[-1]
    return int(trial > base / 2 or new["status"] != "passed" or any(
        summary[k]["exit_code"] for k in ("discovery", "partition", "replay", "live")))


