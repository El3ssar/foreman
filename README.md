# Foreman

Plan with Codex and Claude, then let them implement, independently review and test an entire milestone you approve. Foreman coordinates the work so you don’t have to manage each task.

[Full guide](GUIDE.md) · [Offline demo](GUIDE.md#offline-smoke-test) · [Resume work](GUIDE.md#pick-up-work-in-claude-or-codex)

## Workflow principles

1. **Approve the capability map.** Check existing features, gaps and goals.
2. **Approve the roadmap separately.** Decide what comes first based on dependencies.
3. **Authorize one milestone at a time.** Discuss edge cases and tests with the lead. After independent design review, decide whether to approve the exact plan.

The lead coordinates the work, delegates tasks and pauses for consequential decisions. Coders implement and test in isolated checkouts. Independent reviewers return findings for correction.

Foreman checks the integrated result and requests a fresh independent audit. Inspect the local candidate branch before accepting it. Foreman never pushes or merges into your main branch.

## Install Foreman

[Download Foreman 0.3.0](https://github.com/El3ssar/foreman/releases/download/v0.3.0/foreman-0.3.0.tar.gz) and follow the [checksum and managed installation steps](GUIDE.md#install-foreman).

For external skills, [install the matching command first](GUIDE.md#externally-managed-skills) with `--cli-only`.

[`npx skills`](GUIDE.md#skillssh) · [Claude plugin marketplace](GUIDE.md#claude-code-local-marketplace)

Checks run with your access. Sign in to your [worker providers](docs/workers.md). They may receive project files and charge for usage.

## Quick start

Restart your client in a trusted Git checkout. Use `$milestone-map` in Codex or `/milestone-map` in Claude Code.

> Retrying a failed CSV import sometimes duplicates orders. Can you show me how retries work today and what’s missing? Ask before changing anything.

For a new repository, describe your first user’s goal.

<details>
<summary>Troubleshooting holds and updates</summary>

Foreman cannot enforce chat delegation. Wait for the attached driver. After alerts use `milestone wait --exit`. Only an owner-authorized in-scope answer to the final open question continues work. [Recovery guide](GUIDE.md#coordinate-without-polling)

Suspect a move? Stop and restore the original checkout. Never edit the registry. Only the installation owner may [forget a permanently deleted idle project](GUIDE.md#forget-one-permanently-deleted-idle-project). Match the full path in `milestone forget --list`. Run `milestone forget ID` with the full ID. Verify the warning before typing `FORGET ID`. This removes only the registration and preserves project files. Re-list before retrying.

</details>
