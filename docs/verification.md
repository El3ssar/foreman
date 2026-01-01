# Verifying Foreman

From the checkout root, inspect the partition, run up to four scenario workers
and keep the independent acceptance run.

```sh
results=$(mktemp -d) || exit 1
python3.14 tools/verification_coverage.py --list > "$results"/kit-plan.json
python3.14 tools/verification_coverage.py -j 4 > "$results"/kit-results.json
time python3.14 -m unittest discover -v 2> "$results"/kit-discovery.log
```

Check each exit status. The plan reports `planned` and supplies no pass evidence.
The run requires `passed` and exit zero. Compare `seconds` with the timed discovery
on the same checkout and machine. For a passing run, compare the actual case
names and outcomes with verbose discovery (including the module and class).

```sh
python3.14 - "$results" <<'PY'
import json
import sys
from pathlib import Path
r = json.loads((Path(sys.argv[1]) / 'kit-results.json').read_text())
print(r['status'], r['seconds'], r.get('error', ''))
for group in r.get('results', []):
    print(group['group'], group['seconds'], group['exit_code'], group['ids'])
    if not group['ok']:
        print(group.get('error', ''), group['log'])
PY
```

Discovery starts at the repository root with unittest's default pattern.
The quick group runs first in one process. New modules stay there until
their fixtures have been reviewed for independence. Each case from a module
in `SCENARIOS` runs in a fresh interpreter with its own disposable fixtures.
Workers share the source checkout. The default is serial and the limit is
eight. The tool checks the partition before execution and compares started
and successful IDs with assignments, including multiplicity. Inspect each
group's `started`, `passed` and verbose `log` for evidence. A skip, expected
failure, worker failure or missing result fails verification.

Run `python3.14 -m unittest -v tests.test_verification_coverage` for the
controls. They check the real plan including the Replan unchanged-context
regression, then exercise small disposable suites. A silent command changes
from exit 0 to exit 7. The control checks the failing ID, assertion text
and passing siblings. Other controls omit or repeat a
case, skip it, break discovery, or exit without reporting while siblings pass.
Ordinary discovery never invokes the partitioned suite on this checkout.
Keep full discovery, custom checks, recovery tests and independent final review in
place. The partition report alone establishes no live speedup.

## Declaring closed inputs

For reuse, list the ID in `execution.reusable` and commit a declaration such as
`{"parser":["/opt/project/data.bin"]}` in `.milestone/closed-inputs.json`
before preview. Each entry asserts that the command is deterministic, has no
required side effects, and depends only on checkout contents, the environment,
its absolute executable and the listed absolute files (including transitive
dependencies). Use `[]` only if no extra files are needed. Paths of disposable
directories must be immaterial. Omit checks that observe Git metadata, time,
services, mutable caches or dependencies you cannot enumerate. Review this
declaration with the planning commit. The runner cannot prove its completeness.

Use an absolute executable for reuse. For whole-tree checks, any checkout
symlink disables reuse. Eligible whole-tree checks hash the checkout before execution
and again after a pass. For large trees this can outweigh the time saved.

A whole-tree pass can carry across retries in one approved run when the commit, actual
files, modes, command, timeout, dependency contents and environment match and
the original log verifies. Missing inputs or evidence force execution. Only a
digest of the inputs is saved. Keep secrets out of command output and logs.
Final review is always fresh. Explicit `milestone verify` reruns every check.

### Reuse across unrelated commits

With [execution.sources](plan.md#choose-how-checks-run), the disposable
working directory contains only the named candidate files and their parent
directories. There is no Git metadata. Include the check itself and all
transitive project inputs. The runner verifies paths, bytes and modes.
Missing or unsafe sources, mutation or unexpected output prevent a pass.
Avoid writing bytecode or other generated files there.

The approved checkout supplies `.milestone/closed-inputs.json`. This is a
reviewed assertion of purity and determinism. The command must ignore parent
directories, temporary paths, Git, time and services and have no side effects.
Projection provides no sandbox. If completeness is uncertain, omit projection
and reuse and run the full check.

Only the exact projection can replace commit identity for reuse between task
and cumulative integration checks. Require the same approved run, ID, policy,
projection semantics, file paths, bytes and modes, command, timeout, executable,
external dependency contents and modes, environment and platform. Evidence
must match before and after a pass. Reuse verifies the original proof and
passed log. A missing, malformed or changed declaration, evidence drift or
uncertainty requires fresh execution. Never reuse failures. Concurrent requests
for matching evidence share a lock. Give overlapping work the same check ID.
Similar names or identical command text establish no coverage across IDs.

Final acceptance runs projected checks afresh. Keep full-project coverage,
full discovery, explicit verification and fresh independent audit.

## Measuring throughput

Use `milestone report --json` for one run. Under `throughput`,
`resource_wait_seconds` sums observed capacity waits. Concurrent waits overlap,
so do not add them to elapsed time. `recoveries` and `exhausted` count completed
automatic remedies by outcome. Keep private `scheduler_events` for diagnosis.
Each completed remedy records one `infra_retry` event.

| Step | Cause | Remedy | Evidence for recovered |
|---|---|---|---|
| setup | exit_75 | probe_then_setup | Successful probe, with at most one extra approved setup |
| fetch | eagain | verify_then_fetch | Verified task bundle import |

Only an OS EAGAIN preventing Git fetch from starting qualifies for the fetch
retry. Recheck checksum, ref, expected head and bundle verification first.
The two-attempt ceiling includes pack races. Changed evidence, arbitrary
stderr and validation failures grant no retry. Respect holds before retry.
An unsuccessful completed remedy counts as `exhausted`. A hold or interruption
before completion counts as neither outcome. Count legacy pack races,
corrections and restart `recovery` events separately.

After interruption or exhaustion, preserve the approved bundle, wait for exit
and address the reported cause, such as temporary local process exhaustion.
An authorized delegate resumes through the driver, which revalidates the
evidence and pending publication. Never repeat provider work to fix import.

Compare actual launches and elapsed times separately for the same protected
computation with and without projection. Require equal detection of seeded
faults. Compare the same task graph under matched faults and limits in
disposable full clones. Record overlap, queue waits, calls, checks, interruptions
and interventions. Test weighted overlap and injected outages separately from
normal operation. Keep logs private. Mark incomplete or historical measurements,
usage and costs partial or unknown. Repeats alone establish no savings and gaps
cannot measure human effort.

## Auditing a candidate

Run discovery and the partition above on the same clean commit. Keep logs
and results outside the checkout. Record `git rev-parse HEAD HEAD^{tree}`
before and after each run and check for staged, unstaged or untracked changes.
Require matching revisions, trees, test IDs and successful outcomes before
comparing timings. The partition worker count is separate from the plan's
`execution.parallel` budget across all tasks and checks, including serial ones.

Use the [disposable validation gate](validation.md) to exercise scale, seeded
failures and recovery. Report scripted timings separately from provider latency
and time spent waiting for owner decisions.

In `milestone status --json`, stage times can overlap. Live seconds span
the first through last scheduler event per attempt. Gaps between these spans
can include owner recovery and idle time. Interrupted invocations may have incomplete timings.
