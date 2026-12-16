# Foreman installation and project guide

[Overview](README.md) · [Install](#install-foreman) · [Start a project](#start-a-project) · [Updates and recovery](#updates-recovery-and-removal)

[Resume a session](#pick-up-work-in-claude-or-codex) · [Delegate commands](#commands-for-the-technical-delegate) · [Revise a milestone](#revise-an-active-milestone) · [Operating boundaries](#operating-boundaries)

## Install Foreman

Use macOS or Linux, Python 3.11+ (standard library) and Git with `merge-tree --write-tree`. Installation and the [offline demo](#offline-smoke-test) need no provider. For real work, choose a trusted project, configure your Git identity and dependencies, and sign in to the [worker CLIs](docs/workers.md). Checks run with your access. Design reviews and worker calls may send repository content to providers and incur charges.

In an empty directory, download [El3ssar/foreman v0.3.0](https://github.com/El3ssar/foreman/releases/tag/v0.3.0). The checksum detects corruption. You trust GitHub, HTTPS and the publisher because a compromised service or account could replace both files.

```sh
(
  set -eu
  url=https://github.com/El3ssar/foreman/releases/download/v0.3.0
  file=foreman-0.3.0.tar.gz
  curl -fsSLO "$url/$file"
  curl -fsSLO "$url/SHA256SUMS"
  grep -E '^[0-9a-f]{64}  foreman-0[.]3[.]0[.]tar[.]gz$' SHA256SUMS > archive.sha256
  if command -v sha256sum >/dev/null; then
    sha256sum -c archive.sha256
  else
    shasum -a 256 -c archive.sha256
  fi
  tar -xzf "$file"
)
```

Stop if verification or extraction fails. **Choose one installation method.** We recommend managed installation for both Codex and Claude Code. Updates are manual by default. To opt into automatic patch checks, add `--auto-update` on first install. For [externally managed skills](#externally-managed-skills), skip this block.

```sh
./foreman-0.3.0/install --managed
export PATH="$HOME/.local/bin:$PATH"
milestone --version
```

Expect `Foreman 0.3.0`. Keep that PATH in your shell startup file and make it available to your clients. One version in `~/.local/share/foreman` supplies `~/.local/bin/milestone` and the five sibling skills in both `~/.agents/skills` and `~/.claude/skills`. You can discard the extraction.

Use a real absolute home with user-owned directories free of symlinks and group or world write access. If installation reports a conflict, inspect legacy command links and duplicate skills, including in `~/.codex/skills` or a custom Codex home. Finish outstanding work with its approved driver before retiring the old installation. Preserve user files. Reinstalling cannot migrate or switch versions.

## Start a project

Restart your client in the project's original Git checkout. Use **$milestone-map** in Codex or **/milestone-map** in Claude Code and ask

> Map this project's capabilities and gaps. Show me what works and what needs my decision. Stop before sequencing or implementation.

The coordinator reuses recorded decisions and asks one question at a time when a choice affects scope, risk, access or cost. It reports changes, evidence, uncertainty and one next action. Each skill stops for a separate decision.

| Skill | Output | Decision |
|---|---|---|
| milestone-map | Capabilities, gaps and limits | Discuss or approve scope |
| milestone-roadmap | High-level outcomes and their dependencies | Discuss or approve ordering |
| milestone-plan | Interactive Q&A, cases and tasks for one milestone | Review the preview and authorize a specific run |
| milestone-replan | Changes to one active plan and their impact on verified work | Approve the revision and resume, request changes or stay paused |
| milestone-run | Checked and reviewed local candidate | Inspect the result and decide on integration |

## Updates, recovery and removal

Use the installed command, even outside Git. Choose the operation you need.

| Command | Effect |
|---|---|
| `milestone update` | Check GitHub Releases and activate a verified newer stable patch in the same major and minor series. |
| `milestone update --disable-auto` | Disable automatic checks offline. |
| `milestone rollback` | Restore the previous verified version and managed skills. Automatic upgrades stay pinned until an explicit update. |
| `milestone uninstall` | Remove verified owned installation files and links. Preserve project evidence, modified files and external skills. |

With `./install --managed --auto-update`, Foreman can check before a new project's `init` or before interviewing for a different approved milestone after verified landing with a matching approved roadmap and no pending review or revision. There is no daemon. Inspections including status, report, wait and preview stay offline for updates. A busy installation or unavailable feed leaves the current version usable. Updates rely on GitHub's release metadata and SHA-256 digest. For offline testing only, installer option `--feed DIR` binds a local directory containing `latest.json` and the archive with no network fallback.

Finish work in **all** projects sharing the installation before updating, rolling back or uninstalling. Active, interrupted, paused, held or blocked work, pending publication, prepared revisions, outstanding review and unaccepted candidates can prevent changes. After interruption check `milestone status` in the original checkout, confirm driver and child exit and follow [recovery guidance](#coordinate-without-polling). Preserve checkpoints and ownership records. Stop if integrity is uncertain.

After installation, version changes or removal, restart clients and check discovery. For an installed version, confirm `milestone --version` and check that all five skills appear once.

### Forget one permanently deleted idle project

**Only the installation owner may do this.** Stop for a moved checkout, disconnected volume, permission failure or any uncertainty. Reconnect storage or restore the original checkout at its recorded path with its Git evidence. A replacement clone or backup may have a different identity. If verification fails, preserve the installation and seek recovery help. Never edit the registry.

1. Run `milestone forget --list` locally. This offline, read-only listing also supports `--json`. Keep IDs and paths private. Match the full original path and eligibility reason to exactly one permanently deleted project.
2. Run `milestone forget ID` with that full ID. Read the warning and verify the ID, path, last verified state and version. Forgetting removes only this registration and its protection against update, rollback and uninstall. It does not delete project data or change installed versions or other registrations.
3. Confirm only if you know the project was permanently deleted, never relocated and has no remaining work. Foreman cannot rule out a move elsewhere. Type `FORGET ID` with the actual full ID exactly as prompted, one space and no extra whitespace. Press Enter. Cancel on any doubt.
4. Run `milestone forget --list` again. Verify only the intended entry disappeared, then retry the desired operation. All ordinary idle checks still apply.

Use the installed CLI with both input and output attached to a local terminal. No paths, prefixes, wildcards, multiple IDs, pipes or unattended approval. No agent or project instruction can authorize this. A pseudo-terminal or someone controlling your OS account can mimic a user. The prompt cannot authenticate you against that threat.

Absence alone proves nothing. Foreman must have verified the project was idle at its last successful observation. A fresh initialization qualifies only without approval, design, worker or run. Prior runs require proof of delivery or explicit valid abandonment with no later outstanding work. Missing proof, uncertain or required versions, pending or failed transactions, live or orphaned children, outstanding approvals or designs, interrupted, held, blocked or paused tasks and reviews awaiting acceptance all block forgetting even after deletion.

Only a single ordinary checkout with its own Git directory inside the root qualifies. Linked worktrees and shared or separate metadata are excluded. The same readable, searchable parent, ancestors and filesystem must remain intact. Mount boundaries, a rename in the same parent or any replacement at the original name, even a dangling link, prevent removal. If busy or the project reappears, stop and inspect the listing again before any new decision.

## Externally managed skills

Neither skills.sh nor the Claude plugin installs the Python engine. From the directory containing the verified extraction, install the matching command first and get a pinned checkout outside your project.

```sh
./foreman-0.3.0/install --cli-only
export PATH="$HOME/.local/bin:$PATH"
milestone --version
git clone --branch v0.3.0 --depth 1 https://github.com/El3ssar/foreman.git foreman-source
cd foreman-source
git describe --tags --exact-match HEAD
```

Confirm `Foreman 0.3.0` and tag `v0.3.0`. Keep the PATH setting available to clients. Use one source per client, disable independent channel updates and avoid duplicate personal, project and plugin copies.

### skills.sh

With Node.js and npx, run the line for your client from the pinned checkout. npx may download and execute the skills CLI. The checkout selects the Git tag. An `@skill` selector identifies a skill. Copy all five siblings together.

```sh
npx skills add . --copy -g -a codex --skill milestone-map milestone-roadmap milestone-plan milestone-replan milestone-run
npx skills add . --copy -g -a claude-code --skill milestone-map milestone-roadmap milestone-plan milestone-replan milestone-run
```

Use the ordinary skill names above. Copies work without the checkout.

### Claude Code local marketplace

For Claude Code with plugin support, choose this instead of the Claude skills.sh command. From the pinned checkout run

```sh
claude plugin validate .
claude plugin validate .claude-plugin/marketplace.json
claude plugin marketplace add ./
claude plugin install foreman@foreman
```

Restart Claude Code and use **/foreman:milestone-map** or **/foreman:milestone-run**. Apply the same prefix to the other skills. The installed plugin uses a cached copy. Retain the pinned directory for marketplace maintenance.

### Keep the versions together

CLI-only installations never auto-update. While idle, prepare the matching tag, run `milestone update`, verify the actual version and replace external copies from that exact tag before resuming. Pair a rollback with the restored tag the same way. Remove skills.sh copies through the skills manager. For the marketplace, run `claude plugin uninstall foreman@foreman` then `claude plugin marketplace remove foreman` before repeating the pinned instructions. Remove external skills separately on uninstall. Restart and confirm all five skills and the command agree before use.

## Coordinate without polling

The lead dispatches, coordinates, exercises judgment and communicates. Use host-native delegates for research, planning details, protected acceptance design and read-only failure investigation. Delegate routine technical fixes, commits, verification and repeat independent review within approved scope. A technical delegate operates the approved driver for implementation, checks, integration and recovery. Keep independent reviewers separate from authors. If delegation is unavailable, disclose that and arrange a capable handoff. Isolated workers perform only their assignment.

Use `milestone delegate ROLE [--json]` for a read-only brief, even before a run. Choose `research`, `planning`, `coding`, `testing` or `troubleshooting`. Supply the owner, actual goal, scope, permitted actions, required evidence and stopping point separately. A brief grants no permission, executes nothing and calls no provider. Record assignments and returns privately. Transfer outstanding assignments and outcomes, reconcile with durable tasks, attempts, locks and recovery evidence before dispatch, and request concise sanitized findings with one recommendation. Foreman cannot observe or enforce external chat activity, prove a delegate acted or guarantee exactly-once calls when provider outcomes are unknown.

- Attached driver users should block on that process or host completion event and use actionable messages when available. A foreground command returning only at exit cannot promise earlier notification. Disclose missing blocking support. Never poll status, use periodic retries, sleeps or timeouts for notification, or launch a second driver.
- Detached or fresh sessions use `milestone wait [--json]` in the original checkout. It wakes for saved holds or task failures even during sibling work, otherwise on exit or death. Exit zero means an observation arrived, including a failure. Use `milestone wait --exit` after an alert to drain, then reconcile again. Both commands are read-only. Confirm driver and child exit independently for legacy or uncertain observations. Preserve pending publication and untrusted drafts. Treat changed attempts as a new handoff.
- Only the owner resolves holds. After driver exit the delegate uses `milestone resume --answer ID "reply"` once per open ID. Only an owner-authorized in-scope answer to the final open question continues work. Never overwrite a decision or bypass a hold. Require authorized recovery through the driver, including exact repair rights after audit rejection. Stop on divergence or changed scope.
- Disclose access, unknown costs and limits before approval. Keep separate owner decisions for scope, order, exact reviewed execution or revision, acceptance and publication. If the audit passed only on the candidate, request owner review before moving on. Never resume landed, abandoned or superseded work.

In `milestone report --json`, `throughput.resource_wait_seconds` sums observed capacity waits that can overlap. `throughput.recoveries` and `throughput.exhausted` count successful and unsuccessful automatic remedies separately from pack races, corrections and later resume. See [verification evidence](docs/verification.md#measuring-throughput) for limits.

Measurements cover one selected run. Elapsed seconds span observations including gaps. Active seconds count overlapping operations once. The largest delay or stage compares observed wall times, which may overlap. Queue and integration wait sum seconds per task. Idle capacity sums seconds per unused pair.

Status and report measure live seconds from the first to the last scheduler event in each attempt. Gaps are the seconds between those spans. Older drive receipts provide historical estimates only. When the driver could be between operations, JSON marks `possible_interruption` and leaves `interruptions` null. Recovery confirms an unfinished attempt once in `confirmed_interruptions`.

When auditing timing reports, compare status and report during active work, pause, owner hold, interrupted integration and repeated recovery. Check older runs with only historical estimates separately.

Repeat work adds check durations after the first execution per name. The report highlights the most frequent repeat among the ten checks with the most repeat work. Repeat wall time counts overlap once. Exclusive time excludes overlap with other independent operations where measured. Repetition alone proves no safe reuse or saving. Gaps reveal no human effort. Open intervals and older evidence can leave partial or unknown totals. Provider usage and costs cover recorded amounts only.

## Pick up work in Claude or Codex

Open the original checkout on the same machine. Ask **$milestone-run** in Codex or **/milestone-run** in Claude Code to “Read `milestone status` and give me one safe next action.” This works before the first run and across sessions without chat transcripts. Changing coordinators preserves worker settings. Wait for the previous driver to exit and address active holds first.

For [legacy checkpoints](docs/plan.md#assign-files-and-review-the-design), preserve all evidence. Before reusing a plan, declare exact files in `owns` for each task, commit it and obtain fresh design review and owner approval.

Keep the goal and task decisions in `.milestone/plan.toml` and longer decisions in files listed in task `context`. Read those files alongside status. During a run use the owner reply or revision flow below. Keep receipts, logs and JSON private. Summarize the goal, delivery evidence, current work, decisions and outstanding questions in plain language.

**Landed** means the current non-candidate branch contains an audited ready tip, possibly through a merge or before later changes. Status reads the original plan and local checkpoints, including earlier runs. A moved candidate contradicts the record. A deleted candidate can still be verified through ancestry. A matching tree alone proves nothing. Historical delivery neither verifies current code nor grants owner approval. Do not resume a landed run.

Use the approved roadmap and actual delivery evidence to identify eligible goals. Ask the owner to choose among unresolved alternatives. Order alone cannot establish completion. Review the selected plan with `milestone preview --review-design` and obtain explicit approval before starting a new run.

## Offline smoke test

Run `./demo` in a Foreman source checkout at `v0.3.0` (see the [pinned checkout](#externally-managed-skills) above for the clone command). It needs no installation, model or network. A local script reviews the design and the demo simulates owner approval in a temporary Git project. The first implementation passes the forward check but fails for reversed endpoints. The reviewer requests a correction. The second round passes independent reverse acceptance and final audit. The demo leaves `main` unchanged and prints the project path and a `git diff` command for inspection.

### Prepare a release

From a clean source checkout, run `python3.14 -m unittest discover` and the
[validation gate](docs/validation.md). Confirm that `kit/VERSION`, the first
changelog entry, Claude plugin version and release tag agree. Build from
committed source into a new directory outside the checkout.

```sh
python3.14 tools/release.py build --output ../foreman-release
```

Before publication, compare both output files with a fresh build from the
same tagged source. Test the archive in an empty home and confirm each client
discovers all five skills once. Offline distribution tests simulate copies.
Actual client discovery needs a separate check. Only the owner accepts the
audited source and separately decides whether to publish the clean source
and tag, attach `foreman-0.3.0.tar.gz` and `SHA256SUMS` to the stable GitHub
release for `v0.3.0`, or submit a marketplace listing. Verify the published
archive digest against the local build before recommending updates.

## Review the goal and setup together

Before a run or revision, compare the approved wording with the proposed work. Each direct prerequisite needs protected evidence under `[prerequisites]`. Each roadmap commitment needs tasks and acceptance checks under `[coverage.ID]`. Protect the tests and fixtures. Missing evidence, dropped commitments and unassigned tasks block approval. Plans without commitments show unverified coverage. Independent reviewers still check meaning.

For example, if the roadmap promises line numbers for invalid rows, a test checking only the exit code leaves a gap even with a valid link. Strengthen the test before approval. Return added scope to map approval and changes in order or commitments to roadmap approval.

If a dependency is missing, review the [readiness declaration](docs/plan.md#prepare-disposable-checkouts). Preview shows the probe, optional setup, bound scripts and dependency files, remedy and access risks without running anything. Approval covers those exact commands and inputs. Changed inputs require fresh review. Commands inherit user access and may reach the network. Never assume permission for global installs or credentials.

Foreman probes the isolated coding checkout before a paid coder call and each fresh check environment. On a failed probe it can run approved setup once and probe again. Only `readiness.retry_setup = true` permits one extra attempt per preparation for idempotent, local, nonbillable setup. After setup exits 75, probe again first and retry only if still unready. Keep generated dependencies in ignored local paths.

A temporary fetch launch failure (EAGAIN) during task bundle import allows one automatic retry after revalidation, sharing the two-attempt limit with Git pack races. Neither recovery retries provider calls. If blocked, wait for exit, inspect status, address the reported cause and have an authorized delegate resume through the driver with all holds respected. Completed implementation survives and no correction round is spent. Failed tests and rejected reviews still need correction.

## Commands for the technical delegate

Run `milestone init` in the project. It creates only the capability map. Follow the [planning stages](docs/plan.md). After the interview, commit the map, roadmap, current plan and tests on a planning branch. Preview requires a clean checkout. The driver freezes all files under `.milestone/` and explicitly protected files during execution.

```sh
milestone preview --pairs 2 --coder codex --reviewer claude
# The authorized planning delegate fixes routine findings, commits and repeats this independent review.
milestone preview --pairs 2 --coder codex --reviewer claude --review-design
# Keep the matching receipt private. Review the exact plan and options with the owner.
milestone preview --pairs 2 --coder codex --reviewer claude --json
# Only after explicit approval, substitute the matching receipt below.
milestone run --pairs 2 --coder codex --reviewer claude --approve TOKEN
milestone status
```

Each task declares exact ordinary files in `owns`. Shared paths need explicit dependency order.
Plain preview launches no provider. Only a passing design review unlocks a private approval token.
The token binds the base, plan digest, reviewer, approvals, review rules and options. It is an accidental-change guard, not authentication. Run only worker providers and check commands you trust. See [provider requirements and data exposure](docs/workers.md). Both native tools must be signed in if you use the defaults. Each call may consume paid usage and send repository context to the selected provider. Custom executables receive role instructions on stdin and must return strict JSON.

| Operation | Behavior |
|---|---|
| `status --json` | Read the exact tip, reference, events, task findings and audit. Use `--token TOKEN` to select an older run. |
| `pause` | Stop new admissions and drain active pairs. An active integration can still publish if checks pass and no owner question is open. Wait for driver exit before revising or resuming. |
| `resume` | Retry incomplete work from the accepted tip. Approved task bundles and committed work survive a restart. In-flight model calls may need repeating. |
| `resume --answer TASK "clarification"` | Record the owner’s in-scope decision once per open ID. Only an authorized answer to the final open question continues the approved run. |
| `repair --owns PATH` | Repeat the flag for each approved file. Submit a new corrective task after a final audit finding. A reviewer rejection requires a correction before a new audit. |
| `abandon --token TOKEN` | Only on explicit owner direction, mark a settled, inactive run abandoned. Open questions and pending publication prevent abandonment. Keep every ref and checkpoint for inspection. |
| `verify` | Recheck a complete candidate and request a new independent final review. |

The scheduler fills up to `--pairs` slots as dependencies integrate or pass required rechecks. Earlier eligibility takes priority, with plan order breaking ties. A reviewed task frees its pair immediately. One integration worker checks combinations while unrelated coding continues. A local failure blocks its descendants and leaves other branches free to progress. A late result retains its exact base and must pass review evidence, ancestry, scope and combination checks against the latest accepted tip before the coordinator updates the branch.

Private `status --json` includes ordered `scheduler_events` with sequence numbers, timestamps, attempt IDs, tasks and tips. Match operation IDs with verification records. Recovery marks the gap since the last durable event. An unmatched start leaves the operation duration unknown. Overlapping durations do not add up to elapsed time. The revision receipt links to the previous run and its evidence.

Status distinguishes pending work, pending owner review, abandoned or superseded checkpoints and audited tips landed on this branch. A changed base can make a checkpoint stale without abandoning it. Inspect the branch and seek owner review before moving on from an audited candidate. Abandoned checkpoints cannot resume.

Task checks run on the actual committed change in a fresh clone. Each accepted candidate must pass the cumulative checks of integrated tasks. A failing combination leaves the previous accepted branch intact. Once all tasks integrate, the driver repeats those checks plus milestone acceptance, then asks a fresh reviewer to inspect the combined change. A review limit pauses work. It never grants approval. The default is three attempts, unlimited worker time and 900 seconds per check. Use `--timeout` to limit both or `--check-timeout` to override the check limit. The coordinator runs in the foreground.

A blocked coder, reviewer or final auditor puts the whole milestone on hold. Active calls and checks can finish and save results. No new calls, readiness probes, setup, checks or integrations start. Checked results awaiting publication stay on hold and are revalidated on resume. Inspect `milestone status` in the original checkout for questions, untrusted draft locations and the next action. Wait for driver exit, then record the owner’s in-scope answer only for a currently open question ID (normally `audit` for final audit). Each reply is saved locally and can reach the relevant providers. An intermediate reply returns a nonzero status while other questions remain. After a host interruption a coordinator must pick up the checkpoint. Plain retries cannot clear questions.

Review the output with `git diff BASE TIP` using the hashes from status. The owner chooses how to take the result forward. Use `resume --answer` only for an open question with an authorized in-scope answer as described above.

If an objective or test changes, follow [Revise an active milestone](#revise-an-active-milestone) for active work on the recorded planning base. If you need a new base or the work is no longer active, for example after integration or abandonment, keep the old branch and choose the starting revision for a fresh plan. Run `milestone preview --review-design` and obtain explicit owner approval before starting work. Never automatically reapprove old results on a fresh plan.

## Revise an active milestone

Ask **$milestone-replan** in Codex or **/milestone-replan** in Claude Code. The technical delegate handles the commands and keeps approval tokens internal. For unresolved material choices the coordinator recommends an option, explains tradeoffs and waits for your reply. Only you can approve.

1. If running, request `milestone pause` and wait for driver exit. Inspect `milestone status --json` in the original checkout. Start from a paused, blocked or ready checkpoint. Keep the old candidate intact.
2. Resolve material questions one at a time. Keep the milestone ID and providers fixed. Return scope or ordering changes to map or roadmap approval. On a clean planning branch from the recorded planning base, commit the revised plan, relevant context, checks and fixtures. Keep application code off this branch.
3. Run `milestone replan --json` to compare committed HEAD with the old base without executing revised checks. Declare each changed check file with `--check-file PATH` using its project-relative path. Supply missing reasons with `--reason KEY TEXT` and add conservative rechecks with `--recheck TASK REASON`. Repeat these options as needed. Account for removed integrated code and its verification. For each open question, include the owner’s resolution in the current plan and explain it using `--reason question:ID TEXT`. Approval requires all resolutions. Task clarifications carry forward through dependency changes and rechecks. The preview identifies replies kept only in the old checkpoint, including those for removed tasks, changed task goals or ownership and questions resolved by the revision.
4. The technical delegate runs `milestone replan --review-design` with the complete proposal options, fixes findings, commits and repeats until passed. Review the changes together, including commands, acceptance, protected files, risks and which tasks stay approved, reopen, need rechecking, start or disappear. Approving this exact proposal authorizes continuation with the same providers. You can also request changes or stay paused.
5. After explicit approval, the technical delegate runs `milestone replan --approve TOKEN` with every reviewed `--check-file`, `--reason` and `--recheck` unchanged. Omit `--review-design` when applying approval. This prepares a new candidate and checkpoint without starting workers. If the proposal changes, review and approve the replacement first. Once the new checkpoint is verified and all questions are resolved, the technical delegate runs `milestone resume` without another prompt.

For retained code from a removed task, `retain JUSTIFICATION | verify METHOD` records the method for final audit. The driver checks only that the method is nonempty. It does not execute it or automatically recheck surviving tasks for retention. Ensure revised checks cover the retained behavior and request any needed rechecks with `--recheck TASK REASON`.

Passing rechecks avoid a coder call. Failed checks need investigation and correction. Combined checks, acceptance and a fresh independent final audit still gate readiness.

## Operating boundaries

- The driver controls one local Git repository at a time. Avoid moving the base or checking out the candidate while running. If a candidate or base moves, inspect the divergence. Never edit checkpoints to manufacture approval.
- Logs, patch snapshots and review bundles live under the Git common directory in `milestone-kit/TOKEN`. Keep them private. Moving to a different machine requires a new run or deliberate transfer of local state. Pausing is cooperative. A hard interruption may leave an abandoned temporary clone or subprocess. If the CLI reports a live child PID, inspect that process and wait for it to exit before retrying. Detached helpers do not hold the coordinator lock.
- The driver uses local clones, not a hermetic sandbox. Checks and custom providers can execute code as your user. Dependencies, ignored files and build caches from the original checkout will not be automatically copied. Declare required preparation and make checks fail on zero executed cases. Only common zero-test messages are detected automatically. Protect the actual test files and their fixtures. Passing checks alone cannot prove intent.
- Projects sharing an installation use one version. The owner controls hosting, CI, acceptance, merges and publication. Keep existing project safeguards until validation is complete.

### Verification and timing

For new plans or approved revisions, review the [execution policy](docs/plan.md#choose-how-checks-run) before opting into independent checks. Existing approvals retain their original settings.
One budget applies across all task pairs, defaulting to one unit.
Serial checks run in order in a shared clone per request. Independent checks
normally follow in separate clean clones with private temporary directories.
Opt into `execution.weights` to reserve estimated units per independent check
and allow overlap with the serial group within `execution.parallel`.
Coders and reviewers can still overlap.

Reuse requires both an explicit request and a committed
[closed input declaration](docs/verification.md#declaring-closed-inputs).
For independent reusable checks without readiness, `execution.sources` can
limit the working directory to declared files and allow reuse across unrelated
changes. Missing or unsafe sources block a pass. Uncertain evidence requires
fresh execution. Keep full-project checks and custom checks in the plan.
Projected checks run afresh at final acceptance.
Explicit `milestone verify` reruns everything. Final review always runs afresh.

`milestone status --json` shows outcomes, logs, reuse reasons and stage times.
See [auditing a candidate](docs/verification.md#auditing-a-candidate) for full discovery, partitioned checks and timing limits.
