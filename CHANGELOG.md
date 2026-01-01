# Foreman changelog

## 0.3.0

- Use `./install --managed` to install the command and all five skills for
  Codex and Claude Code. Check the installed release with `milestone --version`.
- Use `./install --cli-only` if you manage skills through the Claude plugin
  or skills.sh. Keep those skills at the same version as the command.
- Run `milestone update` to install a verified stable patch. Updates are manual
  by default. Add `--auto-update` to the initial managed install to opt in,
  or run `milestone update --disable-auto` to turn off automatic checks offline.
- Use `milestone rollback` to restore the previous verified version or
  `milestone uninstall` to remove owned installation files and links while
  preserving project evidence, modified files and external skills.
- Foreman tracks projects to protect unfinished work during installation changes.
  Run `milestone reconcile` in the original project after an interrupted
  invocation once all drivers have exited. Use `milestone forget --list` and
  `milestone forget ID` to remove an eligible registration for a permanently
  deleted project.
- Build a reproducible archive and SHA-256 checksum from a clean checkout.
  Builds require every runtime file. Update staging checks the complete
  inventory, permissions and embedded version before activation.
