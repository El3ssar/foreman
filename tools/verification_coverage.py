"""Run this kit's discovered unittest cases with bounded scenario workers."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
# Only these modules have been reviewed for independent per-case fixtures.
SCENARIOS = {
    "tests.test_owner_hold", "tests.test_pilot", "tests.test_recovery",
    "tests.test_replan", "tests.test_replan_apply", "tests.test_revision_contract",
    "tests.test_step_recovery", "tests.test_unattended_contract",
    "tests.test_verification_contract",
}


def leaves(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from leaves(item)
        else:
            yield item


def discover():
    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT))
    if loader.errors:
        raise ValueError("\n".join(loader.errors))
    cases = {}
    for case in leaves(suite):
        name = case.id()
        if name in cases:
            raise ValueError(f"duplicate discovery ID {name}")
        cases[name] = case
    if not cases:
        raise ValueError("empty discovery")
    return cases


def partition(cases):
    quick = []
    groups = {}
    for name, case in cases.items():
        if type(case).__module__ in SCENARIOS:
            groups[f"scenario-{len(groups) + 1}"] = [name]
        else:
            quick.append(name)
    if quick:
        groups = {"quick": quick, **groups}
    return groups


def exact(expected, actual):
    wanted, seen = Counter(list(expected)), Counter(actual)
    if not wanted or wanted != seen or any(n != 1 for n in seen.values()):
        raise ValueError(f"coverage mismatch: missing {list((wanted - seen).elements())}, "
                         f"extra {list((seen - wanted).elements())}, "
                         f"duplicates {[k for k, n in seen.items() if n > 1]}")


def validate(cases, groups):
    if not groups or not all(groups.values()):
        raise ValueError("empty group")
    exact(cases, (name for names in groups.values() for name in names))


class Evidence(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.started = []
        self.passed = []

    def startTest(self, test):
        self.started.append(test.id())
        super().startTest(test)

    def addSuccess(self, test):
        self.passed.append(test.id())
        super().addSuccess(test)


def worker():
    names, output = json.load(sys.stdin)
    cases = discover()
    suite = unittest.TestSuite(cases[name] for name in names)
    result = unittest.TextTestRunner(verbosity=2, resultclass=Evidence).run(suite)
    Path(output).write_text(json.dumps(dict(started=result.started, passed=result.passed)))
    if not result.wasSuccessful() or result.skipped or result.expectedFailures:
        return 1
    return 0


def run_group(item):
    label, names = item
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp).resolve() / "result.json"
        process = subprocess.run(
            [sys.executable, "-B", "-c",
             "from tools.verification_coverage import worker; raise SystemExit(worker())"],
            cwd=ROOT, input=json.dumps([names, str(output)]), text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        record = dict(group=label, ids=names, seconds=time.monotonic() - start,
                      exit_code=process.returncode, log=process.stdout, ok=False)
        if output.exists():
            evidence = json.loads(output.read_text())
            record.update(evidence)
            try:
                exact(names, evidence["started"])
                exact(names, evidence["passed"])
            except ValueError as exc:
                record["error"] = str(exc)
            else:
                record["ok"] = process.returncode == 0
        else:
            record["error"] = "worker returned no evidence"
        return record


def verify(report, jobs, list_only):
    with redirect_stdout(sys.stderr):
        cases = discover()
    groups = partition(cases)
    report.update(discovered=list(cases), groups=groups)
    validate(cases, groups)
    if list_only:
        report["status"] = "planned"
        return

    results = report["results"] = []
    # Keep new modules and their shared fixtures out of concurrent execution.
    if "quick" in groups:
        results.append(run_group(("quick", groups["quick"])))
    scenarios = ((key, ids) for key, ids in groups.items() if key != "quick")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results.extend(pool.map(run_group, scenarios))
    exact(cases, (name for r in results for name in r.get("passed", [])))
    if all(r["ok"] for r in results):
        report["status"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-j", "--jobs", type=int, default=1, help="scenario workers (1-8)")
    parser.add_argument("--list", action="store_true", help="validate and print the plan only")
    args = parser.parse_args()
    if not 1 <= args.jobs <= 8:
        parser.error("jobs must be between 1 and 8")
    start = time.monotonic()
    report = dict(status="failed", jobs=args.jobs)
    try:
        verify(report, args.jobs, args.list)
    except Exception as exc:
        report["error"] = str(exc)
    report["seconds"] = time.monotonic() - start
    print(json.dumps(report, indent=2))
    return int(report["status"] == "failed")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
