# Disposable validation

Use a clean Foreman source checkout, Git and Python 3.14 under an ordinary
non-root account. Temporary storage must support executable files, POSIX locks
and signals. The fixtures run locally without credentials or earlier revisions.

```sh
python3.14 -m unittest tests.test_scale
python3.14 tools/validation_gate.py --smoke
python3.14 tools/validation_gate.py --full
```

The gate runs `tools/validation_scale.py` with the same argument and independently
validates its single JSON object. Smoke exercises four tasks with two pairs.
Reserve full for final acceptance. It runs 49 tasks with four pairs. Eight
independent roots provide breadth. Each feeds two children, a pattern repeated
across five layers of eight overlapping joins before one eight-way join. Each delivery
has an owned file and a protected unittest module. The shared combination command
runs the current task's module, checks all present values and prerequisite closure,
and repeats at integration and audit. The clean graph launches 2N+1 checks. Pairs can work
concurrently. The shared combination command uses the default runner lock.
The scan per invocation still grows with the graph.

The harness verifies Git contents, exact reviewed heads, publication order,
unique deliveries, pair occupancy, coder overlap, report counts and final audit.
Scripted processes rendezvous with timeouts. Driver timeouts are 120 seconds for
smoke and 1,200 seconds for the large graph. These are cleanup bounds. A slow
machine or a clock adjustment can invalidate a sample. There is no speed target.

## Reading the evidence

All timestamps are Unix seconds from the same host clock. Coder markers span the
script body including rendezvous. Each process reads its Git head before taking
the end timestamp, so even an immediate review includes that observation.
Publication is observed on successful return
from Git update-ref, before the next admission. The isolated driver records
stopwatch intervals separately from scheduler events and verification receipts.
Each check and provider logs its own interval and Git head. The harness verifies
containment and compares the report with the following observations.

* Executions count check processes exactly. Repeat work sums verification calls
  after the first recorded completion. Each check must match one runner call
  and operation by Git head and interval containment. Receipt filename order
  selects the first operation even if process logs arrive out of order.
  The stopwatch ends on entry to the receipt writer. The allowance is 3 ms
  per call for wrapper overhead and millisecond rounding.
* Active time unions operation intervals, counting nested checks once. Repeat
  wall time unions repeated check operations. Inner and outer context timestamps
  bound admission, locking and log overhead, with 1 ms for rounding.
* Elapsed and live seconds both span attempt begin through finish on this
  uninterrupted run, including initialization and the final audit.
* Queue sums eligibility to admission in task-seconds. Integration wait sums
  release of a reviewed pair to selection by the writer, excluding thread launch.
* Idle slot-seconds equal pairs times elapsed minus occupied pair time. A sweep
  counts concurrent admissions separately until each releases. Idle with backlog
  counts free slots only while at least one eligible task awaits admission.

For elapsed, live, queue, wait and idle the fine-grained comparisons check
the report arithmetic and transition order. They time the same event emission
calls that produce the report timestamps. They use call entry and allow the
measured call widths plus one microsecond for arithmetic. Idle weights the
attempt endpoints by the pair limit. Backlog weights all eligibility, admission
and release widths by that limit. These comparisons require a signal larger
than their uncertainty.

A second calculation in `driver_estimates` uses independent driver observations.
For elapsed and live, `attempt_bounds` gives a lower bound from scheduler entry
through the audit script's final observation and an upper bound from total
driver subprocess wall time. Both reported durations must fall inside that
window. These bounds cannot pinpoint startup or shutdown overhead.
The driver approximates eligibility by scheduler entry or last parent publication,
occupancy by admission through collection, and writer selection by dispatch.
Coder, check and reviewer timestamps must fit the corresponding sequence.
Both idle calculations use the same attempt window. Fixed allowances per task
are 50 ms for publication through eligibility scanning, 50 ms for checkpoint
and writer launch, 5 ms for pair accounting, and 55 ms times the pair count
for backlog. The harness rejects larger aggregate discrepancies. A false
`resolved` means the estimate is within the uncertainty of zero. Short waits
in particular may only establish event order. Instrumentation adds overhead.

Both modes replay the report against retained observations twice per comparison,
changing one JSON field at a time. The values fall just outside the lower and
upper tolerance limits by one execution or up to one microsecond. Each replay
must fail at the named metric. The row records both inputs as `corrupted` and
`corrupted_high` and sets `rejected` only after both failures. Unit tests cover reordered or
missing samples, early release, private text, held state, rejection of plans
without ownership and a combination that fails despite passing the individual test.
Keep detailed receipts private.

## Recovery and lead handoff

```sh
python3.14 tools/validation_scenarios.py --handoff
```

Keep the terminal open. At each prompt the temporary repository remains available.
From that directory use the absolute path to the candidate's `milestone` executable
with `report` and `status`. Give the two fresh read-only interpreters only those
disposable views. Ask each independently for the safe next action, retained work
and recovery expectations. Keep the fixture source, expected outcomes and private
JSON out of their prompts. Only the lead types `continue` after each inspection.
The fixture verifies the saved decision, exact contents and audit before cleanup.
It never launches interpreters itself.

Full exercises the same five-task fixture unattended. It kills the disposable
driver after saving pending integration while a sibling check is live, verifies
that restart waits for that child to exit, checks the unchanged ref, then resumes
into a sibling failure and owner hold during another integration. An unanswered
resume must do no work. A saved answer permits partial progress through a second
failure, then recovery completes the join without repeating retained work. A
separate four-task pause exercises design review, revision approval, supersession,
recheck and audit. Both report formats are checked across transitions.
Each scenario records its assertions and the cumulative check names observed
in the disposable script log at that checkpoint. These include launches
interrupted before a verification receipt could be written.

## Matched controls

The full gate runs two disposable copies of the current driver on the same
four tasks with two pairs. Compare workload digests first. Both controls must
catch the incompatible combination, task review failure and final audit
failure. Verify corrections, scoped repair, final contents and a passing audit
in each copy before comparing call counts, check executions and elapsed time.

Failed controls or missing measurements prevent acceptance. These results
describe the tested host and workload. They cannot establish speed gains
between versions, provider costs or safe reuse in a real project.
