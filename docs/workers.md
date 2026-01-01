# Worker adapters

Install the [Foreman command and skills](../README.md#install-foreman) separately from your worker CLIs. Choose a provider for each role. Every invocation starts a fresh process in the assigned checkout. The coordinator provides the task on standard input, including a diff or an accessible diff file for reviewers. It owns checks and commits. Workers must leave Git metadata unchanged.

| Provider | Requirements | How it runs |
|---|---|---|
| `codex` | Authenticated Codex CLI supporting `exec --output-schema --output-last-message --ignore-user-config` | Uses an ephemeral session, workspace-write for coding and read-only for review. Reads the final message file. |
| `claude` | Authenticated Claude Code with `--restricted` and `--strict-mcp-config` | Print mode, no session persistence. Both roles can read and search. Only coders have Edit and Write. No Bash or MCP tools. Reads a successful Claude result envelope. |
| Absolute executable path | A trusted, executable local program | Stdin carries the prompt. The environment variable `MILESTONE_ROLE` is `coder` or `reviewer`. No additional arguments. The program itself must enforce its permissions. |

Keep both CLIs available on PATH if using both. Sign in before launching the coordinator. An old CLI, authentication error, missing provider, nonzero exit, timeout or malformed verdict stops the invocation. No fallback to a more permissive mode. Workers use the CLI's default model. A CLI run may use paid credits and send project content to the provider. Use only approved providers and trusted repositories.

## Independent design review

Only explicit `preview --review-design` and `replan --review-design` request design
inspection. The configured reviewer receives a prompt beginning with
`FOREMAN DESIGN REVIEW` and an isolated export of committed blobs. Symlinks
appear as inert target text. Revision exports put `proposal`, `prior-plan` and
`prior-candidate` in sibling directories. Custom programs start in `proposal`.
Native revision reviewers start in the parent directory to see all three trees. Reviewers inspect files only. No project setup, checks, Git checkout
hooks or coder calls are part of this step. Trusted custom programs must enforce
the same read-only restrictions. A malformed response, failure, blocked decision
or revision request invalidates earlier success for that proposal. Inspect
local findings with the same preview options. The lead delegates routine fixes, commits, verification and repeat independent
review to authorized technical delegates before seeking owner approval.
Keep reviewers independent of authors. A technical delegate operates the
approved driver. Isolated workers never commit or launch the driver.

Only the owner resolves holds. After driver exit, an authorized delegate
records one in-scope decision per open ID. Only an authorized in-scope answer
to the final open question continues work. Never replace a settled decision.
Return changed requirements for review and approval.

## Local executable contract

Return exit code zero and print exactly one JSON object on stdout. Send diagnostics to stderr. Example review output:

```json
{"verdict":"revise","message":"The empty input case violates the contract."}
```

Coders may return `done` or `blocked`. Reviewers may return `pass`, `revise` or `blocked`. Include a nonempty string message. Additional keys and duplicate keys fail validation. Keep the final reply under 1 MiB. A zero exit on its own never means approval.

## Operating limits

Use POSIX hosts. Timed out processes and their process group are killed. A detached process can escape a process group. Native CLI tool restrictions and separate worktrees reduce accidents but do not isolate untrusted programs, project hooks or user credentials. Do not rely on an instruction alone to prevent writes. Verify the reviewed tree and commit independently after the invocation.

The [readiness retry](plan.md#prepare-disposable-checkouts) and verified
bundle fetch retry apply only to local infrastructure. Neither authorizes
repeating a failed, interrupted or uncertain provider call. Reconcile saved
work and possible charges before an authorized resume. Never replay coding
or review to repair a local import failure.

Worker logs contain stderr and up to 1 MiB of stdout. Keep logs private and outside version control. To check the protocol without calling either service, run `python3 -m unittest tests.test_workers` with Python 3.11 or newer. These tests substitute local executables for the CLIs.
