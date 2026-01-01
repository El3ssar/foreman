# Planning a milestone

Run `milestone init` in a Git project. It preserves existing files.

## Map the capabilities

`.milestone/capabilities.toml` describes what the project should eventually do. For example,
a project that converts tabular data might need two separate capabilities.

```toml
[areas]
input = "Read tabular data with explicit encoding and error reporting"
export = "Produce reproducible JSON output"

```

Show the full capability map and stop for discussion. Only after explicit approval record
`milestone approve map TOKEN` using the private receipt for the exact draft reviewed.

## Order the outcomes

Now create `.milestone/roadmap.toml` using the approved area identifiers.

```toml
[[milestones]]
id = "reader"
goal = "Read a CSV file and report invalid rows with line numbers"
areas = ["input"]
commitments = { diagnostics = "Report each invalid row with its line number" }

[[milestones]]
id = "converter"
goal = "Convert a valid file to JSON and reject malformed input"
areas = ["input", "export"]
after = ["reader"]
```

Show the full roadmap and stop again. Record `milestone approve roadmap TOKEN`
only after separate approval. Run `milestone interview reader` to open Q&A for one
goal. Collect any missing prerequisite evidence during the interview.

Receipts are local to the Git common directory and shared across its worktrees.
Changing either file invalidates its receipt and later stages. A new clone needs
fresh decisions. Tokens detect changed drafts. Anyone with local access can record
a decision, so only use them after the owner has agreed.

## Define the current milestone

`.milestone/plan.toml` describes one approved outcome and the work to reach it.
For example, suppose the owner has provided tests for the CSV reader and CLI.

```toml
id = "reader"
goal = "Report malformed CSV rows with the correct line number"
acceptance = ["end-to-end"]
protected = ["tests/test_reader.py", "tests/test_cli.py"]

[coverage.diagnostics]
tasks = ["parse", "report"]
acceptance = ["end-to-end"]

[checks]
parser = ["python3", "-m", "unittest", "tests.test_reader"]
end-to-end = ["python3", "-m", "unittest", "tests.test_cli"]

[[tasks]]
id = "parse"
owns = ["reader.py"]
goal = "Detect a wrong field count and expose its line number"
checks = ["parser"]
context = [".milestone/areas/input.md"]

[[tasks]]
id = "report"
owns = ["cli.py"]
goal = "Return a failing exit status and print the line number on stderr"
after = ["parse"]
checks = ["parser", "end-to-end"]
```

Use a real test that fails on a wrong result or missing case. A check names a nonempty
array containing the executable and its arguments. Shell syntax inside arguments is
literal unless the executable itself interprets it. Review these commands as code.
The validator checks their structure without executing anything.

- Use 1–64 ASCII letters, digits, underscores or hyphens for identifiers, starting with
  a letter or digit. Task and milestone IDs must be unique even ignoring case.
- The optional `after` list names direct prerequisites. Declarations may appear in any
  order. Missing dependencies and cycles fail validation.
- Every task needs checks and the milestone needs acceptance checks. Each list must
  name at least one check from the same plan. A command may serve both purposes.
- Optional `protected` and `context` lists name existing files relative to the project
  root using forward slashes. Use direct paths without symlinks, parent traversal
  or Git metadata. Protect independent expectations and link only the context a task
  needs. A short area note can name the relevant interface, example and local test.
- Unknown fields, blank goals and repeated list references fail validation.

## Assign files and review the design

Every task needs a nonempty `owns` array of exact, case-sensitive repository paths.
Include both ends of a move. A named ordinary file can be created, edited or
deleted. Never claim directories, links, aliases, globs, Git or planning metadata,
protected expectations or readiness inputs. The driver checks the committed tree,
including directory names and symlinks. Git metadata includes `.gitignore`,
`.gitattributes`, `.gitmodules` and `.mailmap`. To hand a file to another task,
order them explicitly with `after`, directly or transitively. A single worker
slot does not establish order.

Record interfaces, assumptions, risks, examples and counterexamples in committed
context. Inspect the draft with `milestone preview`. The planning delegate requests a fresh
independent inspection with `milestone preview --review-design` and the agreed run
options. Review includes actual fixtures and tests. The lead delegates routine fixes,
commits, verification and repeat independent review within agreed access.
A technical delegate operates the driver under the exact execution approval. Escalate only consequential unresolved choices
or changes to scope, costs or access. After a pass, seek explicit owner approval
of this exact run. Keep receipts and findings local.

Resume and verify match the approved map, roadmap and interview for the run.
Approving other drafts leaves that evidence available when you return to the
approved commit. If the reviewer executable changes, use a separate planning
branch at the approved base of a settled checkpoint. Run
`milestone replan --review-design` even if no files changed. After a pass,
obtain explicit approval for the new revision and continuation, apply it with
`milestone replan --approve TOKEN`, then use `milestone resume`.

To reuse an older plan, add explicit `owns` paths to every task, commit it and
repeat design review before requesting fresh owner approval. Older
checkpoints may lack ownership declarations, independent design review or the
edit records required for revision. This driver
cannot resume, verify, repair or replan those runs. Status and history remain
available. Keep the checkpoint intact. The lead can delegate use of the original approved
driver or request a fresh reviewed plan with explicit owner approval.

After driver exit, an authorized delegate can record the owner’s in-scope
decision once per open ID with `milestone resume --answer ID "reply"`.
Only an authorized in-scope answer to the final open question continues work.
Never override settled answers or bypass holds. Resolve plan changes through
an approved revision.

Use `repair --owns reader.py` for a finding confined to that file. Repeat
`--owns` for each additional file in the approved set. File limits apply to
accepted Git changes, including mode changes, and cannot sandbox local processes.
For new rights, propose a revision. Explain changed rights with `--reason owns:ID TEXT`.
Narrowing integrated rights requires the same retention or cleanup disposition
and verification method as removing integrated tasks. The affected task reopens.
For example, suppose the only change to the committed reader plan adds
`diagnostics.py` to the files owned by `report`. The lead also requests a
recheck of the integrated parser. Keep every `--reason`, `--recheck` and
`--check-file` option identical through review and approval.

```sh
milestone replan --review-design --json \
  --reason owns:report "Extract CLI formatting into diagnostics.py" \
  --recheck parse "Confirm line numbers before formatting"
# Only after a pass and explicit owner approval of this revision and continuation
milestone replan --approve TOKEN \
  --reason owns:report "Extract CLI formatting into diagnostics.py" \
  --recheck parse "Confirm line numbers before formatting"
```

Publication remains a separate decision.

## Check the links before approval

The optional roadmap `commitments` table assigns IDs to the owner's wording.
Give every approved ID a matching `[coverage.ID]` table in the plan. Link one
or more tasks and one or more milestone acceptance checks. Every task must
contribute to at least one commitment. Protect the test files and fixtures
that establish the expected behavior. Without roadmap commitments, omit
coverage. The preview labels these older plans unverified.

For the later `converter` milestone, include the reader's delivery evidence
in the plan's top-level `protected` list and reference it by direct dependency.

```toml
[prerequisites]
reader = ["evidence/reader.md"]
```

Each direct roadmap prerequisite needs a nonempty array of protected,
committed files, even when the roadmap has no commitments. Omit the table
when there are no direct prerequisites. Preview, run and replan enforce these
links. When reporting existing checkpoint outcomes, flag any missing evidence
as unverified.

Changing only commitment links or prerequisite evidence preserves settled
answers. Revisions recheck completed tasks linked to a changed commitment
and recheck all completed tasks when prerequisite evidence changes.

Review the outcome in the preview and revision proposal. Compare the approved
goal with the proposed goal, tasks and acceptance commands. Revisions show
old and new links alongside task and check changes. A valid reference alone
cannot establish that a test exercises the promised behavior. Independent
task review and final audit must examine the evidence for omissions and
added scope. Return material scope changes to map approval and ordering or
commitment changes to roadmap approval before planning a new run.

## Prepare disposable checkouts

If coding or checking requires a local dependency, declare it in the plan.
For example, a project can provide a script that checks a local environment
and installs locked packages into a Git-ignored directory.

```toml
[readiness]
probe = ["python3", "tools/environment.py", "probe"]
setup = ["python3", "tools/environment.py", "install"]
inputs = ["tools/environment.py", "requirements.lock"]
remedy = "Restore access to the package mirror and retry"
```

Omit the table for projects needing no preparation. Both `setup` and
`retry_setup` are optional. The boolean `retry_setup` requires `setup`. Use the same argument arrays as checks. List every project
script, manifest, lockfile and other file that controls these commands in
`inputs`. Supply at least one committed file using the protected path rules.
These files are automatically frozen for coding. List prerequisite evidence
separately in `protected` even if it also serves as a readiness input.

Preview and replan display the commands, bound files and risks without running
them. Review the scripts and their transitive inputs before approval. A checkout
isolates project files only. Commands inherit local user permissions and
environment variables and may access the network. Never assume permission to
install globally or acquire credentials. Keep secrets out of commands and logs.
Use only ignored local outputs. Tracked changes and unignored new files stop
preparation. Point checks directly at the local tools they need.

After approval, each new coder checkout and fresh check group runs the probe
under the check timeout. Exit zero means ready. A positive exit requests the
declared setup once by default, followed by another probe on successful setup. A timeout,
signal or launch error stops preparation. Command output stays in private run
logs. Plans with readiness always run checks afresh because preparation may
depend on external state.

Set `retry_setup = true` only for an idempotent, local, nonbillable setup.
Review this permission in preview and revision. By default there is no retry.
With permission, only setup exit 75 triggers another probe. If still unready,
run setup once more and reprobe on success. Never recurse. This allowance
applies separately to each preparation, including fresh independent checkouts.
Every command retains its timeout, bound inputs, tree and output checks and
owner hold restrictions.

If preparation stops, wait for exit, inspect `milestone status` and follow
the remedy. An authorized technical delegate can then use `milestone resume`
once owner holds are resolved. The interrupted stage retries with its saved work and
correction budget. Test failures and review findings still need correction.
Changing a command or bound file requires a new preview or approved revision.
Revisions show both declarations and recheck integrated work after changes.
Explain replaced or removed protected inputs with the displayed reason keys.

## Choose how checks run

Add an optional table to `.milestone/plan.toml`, for example before `[checks]`.

```toml
[execution]
parallel = 2
independent = ["parser", "end-to-end"]
reusable = ["parser"]
weights = { end-to-end = 2 }
sources = { parser = ["tests/check_parser.py", "parser.py"] }
```

- `parallel` sets the shared capacity budget for a run. Use an integer
  from 1 to 16. The default is 1.
- `independent` lists checks that can run in separate clean checkouts without
  relying on order, shared outputs or exclusive resources. Other checks stay serial.
- `reusable` requests consideration of earlier passes in this approved run.
  Leave out checks that need fresh observations or have side effects.

Both lists default to empty. Use exact check IDs once per list. An ID can appear
in either or both. List order has no effect on scheduling.

Omit either optional map to retain its default behavior. Each supplied map
must be nonempty.

- `weights` assigns independent IDs integer units from 1 through `parallel`
  (no booleans). A serial group, coding preparation or unweighted request
  uses one unit. With weights enabled, independent checks may overlap the
  ordered serial group even in one request. The group retains its shared
  checkout and serial lock. Without weights, serial checks precede independent
  checks in that request. The run shares capacity across pairs, preparation,
  checks and integration. Requests reserve all units together before preparation
  in FIFO order. In this example the two-unit check needs the entire budget.
  Weights are estimates and impose no OS quotas.
- `sources` requires IDs in both lists and excludes `[readiness]`. Give each
  ID a nonempty list of distinct exact project-relative ordinary files,
  including the check code and every project input it reads. No aliases,
  traversal, absolute paths, metadata paths or symlinks. Tasks may create
  listed files, but all must be safe and present on the tested candidate.
  Review the [closed input declaration](verification.md#declaring-closed-inputs)
  and keep independent full-project checks for omissions.

Review the effective policy in `milestone preview`. The approval token covers the
whole plan file. `milestone replan` shows the old and new policies. Changing list
membership flags tasks using those checks and their dependents for rechecking.
Changing the limit affects independent checks. Changes to weighted scheduling
require rechecking all potentially affected tasks. Source policy changes
require rechecking at least all users of the affected checks. Include their
dependents in both cases. Changed policy needs fresh approval. Final review
always runs afresh.

For runner authors, `kit.plan.load(root)["execution"]` includes all defaults.
Call `kit.plan.can_reuse(spec, name, same_run=..., passed=..., equivalent_inputs=...)`
with the loaded plan and verified facts. Only supply `equivalent_inputs=True`
when all inputs are known and the source, command, dependencies and environment
match. A command that reads an untracked external file illustrates why matching
Git commits alone cannot establish equivalence. Missing or uncertain evidence
requires running the check.
