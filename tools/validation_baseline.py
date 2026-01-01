"""Common disposable workload and matched cycle comparison."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

from tests import test_pilot
from tools.validation_gate import require

ROOT = test_pilot.CANDIDATE.parent


SMALL = {"a": [], "b": [], "c": ["a", "b"], "d": ["b", "c"]}

# Every script appends one complete row. No clock conversion or receipt parsing.
COMMON = """
import json, re, subprocess, sys, time
from pathlib import Path
def git(*args):
    return subprocess.check_output(['git', *args], text=True, timeout=10).strip()
def record(kind, task, start, result):
    # Include the observed head in the interval even for an immediate verdict.
    head = git('rev-parse', 'HEAD')
    row = [kind, task, start, time.time(), head, result]
    with (home/'samples').open('ab', buffering=0) as out:
        out.write((json.dumps(row) + chr(10)).encode())
def wait(ready):
    deadline = time.monotonic() + 20
    while not ready():
        if time.monotonic() > deadline:
            raise TimeoutError('fixture rendezvous')
        time.sleep(.02)
"""

PROVIDER = """
prompt = sys.stdin.read()
role = Path(sys.argv[0]).name
if prompt.startswith('FOREMAN DESIGN REVIEW'):
    print(json.dumps(dict(verdict='pass', message='Fixture design reviewed')))
    sys.exit()
match = re.search(r'^Task ([a-z0-9-]+):', prompt, re.M)
task = match[1] if match else 'audit'
name = 'patch' if task.startswith('repair-') else task
start = time.time()
if role == 'coder':
    if name in list(graph)[:pairs]:
        (home/('live-'+name)).touch()
        wait(lambda: all((home/('live-'+k)).exists() for k in list(graph)[:pairs]))
    for parent in graph.get(name, []):
        if not Path(parent).is_file():
            raise ValueError('missing dependency')
    time.sleep(.08 + .05 * (list(graph).index(name) % 4 if name in graph else 0))
    value = 'ok'
    if faults and name == 'b' and not Path('a').exists():
        directory = home/'repo/.git/milestone-kit'
        path = directory/json.loads((directory/'active.json').read_text())/'state.json'
        wait(lambda: json.loads(path.read_text())['tasks']['a']['status'] in ('reviewed','integrated'))
        value = 'incompatible'
    if faults and name == 'c' and 'correct c' not in prompt:
        value = 'draft'
    Path(name).write_text(value)
    verdict = 'done'
else:
    verdict = 'pass'
    if faults and name == 'c' and Path(name).read_text() == 'draft':
        verdict = 'revise'
    if faults and name == 'audit' and not Path('patch').exists():
        verdict = 'revise'
    if name == 'audit' and any(Path(k).read_text() != 'ok' for k in graph):
        raise ValueError('audit contents')
record(role, task, start, verdict)
print(json.dumps(dict(verdict=verdict, message='correct c' if verdict == 'revise' else 'verified')))
"""

MODULE = """import unittest
from pathlib import Path
class Delivery(unittest.TestCase):
    def test_value_and_parents(self):
        self.assertIn(Path({key!r}).read_text(), {values!r})
        for dep in {deps!r}:
            self.assertEqual(Path(dep).read_text(), 'ok')
"""

CHECK = """
import unittest
start = time.time()
subject = git('log','-1','--format=%s')
key = subject.removeprefix('Integrate ').split(':')[0]
present = {k:Path(k).read_text() for k in graph if Path(k).exists()}
good = bool(present) and all(set(graph[k]) <= present.keys() for k in present)
for k, value in present.items():
    if value != 'ok' and not (faults and ((k == 'b' and value == 'incompatible' and 'a' not in present)
                                         or (k == 'c' and value == 'draft' and 'd' not in present))):
        good = False
if key in graph:
    suite = unittest.defaultTestLoader.loadTestsFromName('test_'+key)
    good = unittest.TextTestRunner().run(suite).wasSuccessful() and good
elif key.startswith('repair-'):
    good = good and Path('patch').read_text() == 'ok'
else:
    raise ValueError('unexpected commit')
time.sleep(.065)
record('check', key, start, 'pass' if good else 'fail')
sys.exit(int(not good))
"""


def samples(p, kind):
    rows = (json.loads(s) for s in (p.root.parent / "samples").read_text().splitlines())
    return [r for r in rows if r[0] == kind]


@contextmanager
def project(graph, pairs, faults=False, cli=test_pilot.CANDIDATE):
    p = test_pilot.Pilot()
    with patch.object(test_pilot, "CLI", cli):
        try:
            p.setUp()
            p.prepare(*graph)
            shared = f"graph={graph!r}\npairs={pairs}\nfaults={faults}\n" + COMMON
            prefix = shared + f"home=Path({str(p.root.parent)!r})\n"
            for role in ("coder", "reviewer"):
                (p.root.parent / role).write_text(f"#!{sys.executable}\n" + prefix + PROVIDER)
            (p.root / "check.py").write_text(prefix + CHECK)
            protected = ["check.py"]
            modules = []
            for key, deps in graph.items():
                values = ["ok"]
                if faults and key in ("b", "c"):
                    values.append("incompatible" if key == "b" else "draft")
                modules.append(MODULE.format(key=key, deps=deps, values=values))
                protected.append(f"test_{key}.py")
                (p.root / protected[-1]).write_text(modules[-1])
            command = [sys.executable, "check.py"]
            plan = ['id="pilot"', 'goal="Deliver"', 'acceptance=["combination"]',
                    "protected=" + json.dumps(protected), "[checks]",
                    "combination=" + json.dumps(command)]
            for key, deps in graph.items():
                plan.extend(['[[tasks]]', f'id="{key}"', 'goal="Deliver value"',
                             'checks=["combination"]', 'after=' + json.dumps(deps)])
                owns = [key, "patch"] if faults and key == "d" else [key]
                plan.append("owns=" + json.dumps(owns))
            text = actual = "\n".join(plan)

            (p.root / ".milestone/plan.toml").write_text(actual)
            p.git("add", ".")
            p.git("commit", "-qm", "Fixture workload")
            p.base = p.git("rev-parse", "HEAD")
            opts = [*p.providers, "--pairs", str(pairs)]
            token = json.loads(p.cli("preview", *opts, "--json"))["token"]
            require(p.git("show", "HEAD:.milestone/plan.toml") == actual, "approved plan text")
            workload = json.dumps([text, shared, command, CHECK, PROVIDER, modules]).encode()
            yield p, ["run", *opts, "--approve", token], hashlib.sha256(workload).hexdigest()
        finally:
            p.doCleanups()


def final(p, keys):
    state = p.status()
    tip = p.git("rev-parse", state["ref"])
    require(state["phase"] == "ready" and tip == state["tip"] == state["audit"]["head"]
            and state["audit"]["verdict"] == "pass", "final audit")
    require(set(p.git("diff", "--name-only", p.base, tip).splitlines()) == set(keys),
            "exact changed paths")
    for key in keys:
        require(p.git("show", tip + ":" + key) == "ok", "final value")
    reviews = samples(p, "reviewer")
    require(reviews[-1][1] == "audit" and reviews[-1][4:] == [tip, "pass"], "audit clone")
    for key, row in state["tasks"].items():
        require(row["status"] == "integrated" and
                any(r[1] == key and r[4:] == [row["head"], "pass"] for r in reviews),
                "reviewed head")
    return state


def cycle(cli, version):
    with project(SMALL, 2, True, cli) as (p, args, digest):
        start = time.time()
        p.cli(*args, ok=False)
        failed = p.status()
        bad = failed["tasks"]["b"]
        require(bad["failure_kind"] == "defect" and bad["step"] == "coding"
                and failed["tip"] == failed["tasks"]["a"]["integrated"]
                and p.git("rev-parse", failed["ref"]) == failed["tip"]
                and samples(p, "check")[-1][5] == "fail"
                and p.git("show", bad["head"] + ":b") == "incompatible"
                and any(r[4:] == [bad["head"], "pass"] for r in samples(p, "check")),
                "combination rejection")
        p.cli("resume", ok=False)
        rejected = p.status()
        require(rejected["rejected"] == rejected["tip"] and
                rejected["failed_step"] == "final audit", "audit rejection")
        p.cli("repair", "--owns", "patch")
        elapsed = time.time() - start
        state = final(p, [*SMALL, "patch"])
        checks = samples(p, "check")
        reviews = samples(p, "reviewer")
        revisions = [r for r in reviews if r[5] == "revise"]
        require([r[1] for r in revisions] == ["c", "audit"] and
                revisions[0][4] != state["tasks"]["c"]["head"] and
                revisions[1][4] == rejected["tip"] != state["tip"], "seeded rejections")
        require(sum(r[5] == "fail" for r in checks) == 1 and
                all([r[5] for r in reviews if r[1] == k] == expected
                    for k, expected in (("b", ["pass", "pass"]), ("c", ["revise", "pass"]),
                                        ("audit", ["revise", "pass"]))) and
                state["tasks"]["b"]["head"] != bad["head"], "corrected work")
        return dict(version=version, workload=digest, tasks=len(SMALL), pairs=2,
                    elapsed=elapsed, check_seconds=sum(r[3]-r[2] for r in checks),
                    incomplete_evidence=["provider usage and cost", "check process launch time",
                                         "per-test timings", "avoidable work"],
                    executions=len(checks), reviews=len(reviews), coders=len(samples(p, "coder")),
                    review_rejected=True, combination_rejected=True, audit_rejected=True,
                    corrected=True, final_contents_ok=True, audit_passed=True)


def comparison():
    first = cycle(test_pilot.CANDIDATE, "current-control-1")
    second = cycle(test_pilot.CANDIDATE, "current-control-2")
    require(first["workload"] == second["workload"], "matched workload digest")
    return dict(baseline=first, candidate=second,
                count_deltas={key: second[key] - first[key]
                              for key in ("executions", "reviews", "coders")})
