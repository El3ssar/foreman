"""Validate the disposable scale harness's single JSON result independently."""
import json
import math
from pathlib import Path
import subprocess
import sys


def require(condition, label):
    if not condition:
        raise ValueError(f"Missing or invalid scale evidence for {label}")


def number(n):
    return type(n) in (int, float) and math.isfinite(n) and n >= 0


def validate(data, full):
    graph = data["graph"]
    pairs = data["pairs"]
    require(type(pairs) is int and pairs == (4 if full else 2), "pair budget")
    require(isinstance(graph, list) and len(graph) >= (48 if full else 4), "graph size")
    # Topological rows. started/finished bracket the first coder process.
    # observed_integrated timestamps come from the disposable accepted branch.
    seen, depth, events = {}, {}, []
    joins = 0
    for row in graph:
        key, deps = row["id"], row["after"]
        require(type(key) is str and key and key not in seen and isinstance(deps, list)
                and len(set(deps)) == len(deps) and set(deps) <= seen.keys(), "dependency order")
        start, end, tip = (row[k] for k in ("started", "finished", "observed_integrated"))
        require(all(map(number, (start, end, tip))) and start < end <= tip
                and all(seen[k] <= start for k in deps), "premature release")
        require(row["contents_ok"] is True and row["review_passed"] is True, "delivery")
        seen[key] = tip
        depth[key] = 1 + max((depth[k] for k in deps), default=0)
        joins += len(deps) >= 2
        events.extend(((start, 1), (end, -1)))
    require(max(depth.values()) >= (6 if full else 3) and joins >= (2 if full else 1)
            and len(graph[-1]["after"]) >= 2, "depth and joins")
    count = peak = 0
    for _, delta in sorted(events):
        count += delta
        peak = max(peak, count)
    require(2 <= peak <= pairs and data["audit_passed"] is True, "concurrency and audit")
    for metric in ("executed", "repeat_work", "active"):
        row = data["comparisons"][metric]
        measured, reported, tolerance = (row[k] for k in ("observed", "reported", "tolerance"))
        require(all(map(number, (measured, reported, tolerance))) and measured > 0
                and abs(measured-reported) <= tolerance, metric)
        if metric == "executed":
            require(tolerance == 0 and measured >= len(graph), "execution count")
        else:
            require(tolerance < measured and row["reason"].strip(), "timing tolerance")
        require(number(row["corrupted"]) and abs(measured-row["corrupted"]) > tolerance
                and row["rejected"] is True, "corruption control")
    if not full:
        return
    for scenario in ("overlapping_failure", "hold", "partial_restart", "pending_kill",
                     "resume", "reviewed_revision"):
        row = data["scenarios"][scenario]
        require(row["verified"] is True and row["report_checked"] is True
                and type(row["tasks"]) is int and row["tasks"] >= 4, scenario)
    old, new = data["baseline"], data["candidate"]
    require((old["version"], new["version"]) ==
            ("current-control-1", "current-control-2"), "current controls")

    for row in (old, new):
        require(row["workload"] and all(row[k] == old[k] for k in ("workload", "pairs", "tasks"))
                and type(row["pairs"]) is int and row["pairs"] >= 2
                and type(row["tasks"]) is int and row["tasks"] >= 4, "matched workload")
        for field in ("elapsed", "check_seconds"):
            require(number(row[field]) and row[field] > 0, field)
        for field in ("review_rejected", "combination_rejected", "audit_rejected", "corrected",
                      "final_contents_ok", "audit_passed"):
            require(row[field] is True, field)


if __name__ == "__main__":
    mode, = sys.argv[1:]
    require(mode in ("--full", "--smoke"), "mode")
    raw = subprocess.check_output([sys.executable, str(Path(__file__).with_name("validation_scale.py")), mode],
                                  text=True)
    data = json.loads(raw)
    validate(data, mode == "--full")
    print(json.dumps(data, allow_nan=False))
