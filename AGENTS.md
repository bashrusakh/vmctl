# vmctl - AI Agent Reference

## Core Purpose

Project purpose: vmctl is a modern CLI tool for creating, managing, and
operating virtual machines on standalone ESXi without vCenter.

The tool runs on any suitable Linux host against one ESXi host over SSH. The
Hermes VM and the full-stack installer are one deployment of it, not a
requirement of it.

## Architecture Overview

`vmctl` is one Python program, `bin/vmctl`. It holds the CLI, the state
model, the calls to the ESXi helper and the checks of `preflight` and
`doctor`. The installation is two POSIX shell scripts, and the tests are
pytest.

- `bin/vmctl` — the program. The CLI is built by `_run()`, the state model
  by the `_canonical_*` functions, the ESXi calls by `run_esxi_helper`.
- `bin/legacy_direct_esxi.py` — the break-glass direct backend. It is
  disabled unless both `security.allow_direct_esxi` and `--allow-direct-esxi`
  are set.
- `scripts/install-full-stack.sh` — the full-stack installer of the vmctl
  host. It uses `scripts/lib/load-env.sh`.
- `scripts/bootstrap-esxi-side.sh` — the ESXi-side bootstrap that installs
  the forced-command helper on the ESXi host.
- `tools/render_vmctl_config.py` — renders the configuration from the
  installer environment. It delegates to `render_cfg_from_install_env()` of
  `bin/vmctl`, so the two cannot drift apart.

## Tech Stack

- **Python** (language) — 3.15 or newer (the supported range is 3.15 to
  3.15.2); the program uses `bytes | None` and `list[str]` annotations.
  Evidence: `bin/vmctl`.
- **PyYAML** (runtime dependency) — the configuration is YAML.
- **ESXi** (platform) — 7.0 or newer, standalone. Evidence: `README.md`.
- **POSIX shell** — the installer and the ESXi-side bootstrap run under
  `/bin/sh` on the ESXi host, where it is busybox ash.
- **pytest** (development dependency) — the test suite.

## Repository Layout

| Path | Role |
| --- | --- |
| `bin/vmctl` | The program: CLI, state model, ESXi helper calls, diagnostics. |
| `bin/legacy_direct_esxi.py` | The break-glass direct backend. |
| `config/vmctl.yaml` | An example of the configuration. |
| `docs/` | The documentation and the engineering records. |
| `install.env.example` | The annotated template of the installer environment. |
| `scripts/install-full-stack.sh` | The full-stack installer of the vmctl host. |
| `scripts/bootstrap-esxi-side.sh` | The ESXi-side bootstrap: the forced-command helper. |
| `scripts/lib/load-env.sh` | The shell helpers the scripts share. |
| `skills/devops/vmctl-ops/` | The post-install operational skill for an agent. |
| `tests/` | The test suite. |
| `tools/render_vmctl_config.py` | Renders the configuration from the installer environment. |

The documentation map — which document owns which topic — is in the
[README](./README.md#documentation).

## Runtime Entry Points

- `bin/vmctl` — the CLI. The subcommands are `create`, `status`, `list`,
  `delete`, `purge`, `recover`, `reconcile`, `preflight`, `mode`, `doctor`
  and `sync-check`. The syntax of each is in the
  [CLI reference](./docs/cli.md).
- `scripts/install-full-stack.sh` — the full-stack installer. It takes
  `--env <file>` and `--dry-run`.
- `scripts/bootstrap-esxi-side.sh` — the ESXi-side bootstrap. It reads the
  environment from the file it is given and installs the helper.
- `.github/workflows/tests.yml` — the test suite on the supported Python
  range, from 3.15 to 3.15.2.

## Build / Dev Commands

The developer commands of the repository are in the
[development guide](./docs/development.md). The ones an agent needs:

```bash
# the test suite
python3 -m pytest

# the suite a second time under a POSIX-only shell, because the ESXi helper
# runs under /bin/sh on the host, where it is busybox ash
VMCTL_HELPER_SHELL=busybox python3 -m pytest

# the test dependencies
python3 -m pip install -r requirements-dev.txt
```

## Testing Expectations

The suite is pytest-based, lives in `tests/` and needs no ESXi host, no
credentials and no network access.

- The full suite: `python3 -m pytest`
- The POSIX-shell run: `VMCTL_HELPER_SHELL=busybox python3 -m pytest`
- The integration tests, which need a live ESXi host, are marked
  `integration` and are skipped by default. Opt in with
  `VMCTL_RUN_INTEGRATION=1 python3 -m pytest -m integration`.

Two of the tests read the documentation and check it against the code:
`tests/test_docs_links.py` checks that every relative link resolves, and
`tests/test_docs_commands.py` checks that every documented command and
option exists in the parser of `bin/vmctl`. A change of the CLI that is not
reflected in the documentation fails the suite.

- Only use test commands found in repository evidence.
- If tests cannot run, report the exact command and exact error.

## Agent Constraints

Follow these strict rules when working in this repository:
- Read `AGENTS.md` / `agents.md` and `CONTRIBUTING.md` before commit/PR work.
- Do not guess. Check files before answering or changing behavior.
- Inspect the current repository state before editing.
- Check nearby implementation and tests before changing behavior.
- Reuse existing project style and architecture.
- Do not invent commands.
- Do not make unrelated refactors.
- Do not silently change behavior outside the task scope.
- Do not bypass tests or CI.
- Do not commit secrets.
- Do not introduce new dependencies, frameworks, tooling, generated files, or large artifacts unless the change explicitly requires it.
- Do not run git or GitHub write commands unless the user explicitly asks.
- Do not create, apply, rename, or remove labels unless the user explicitly asks; labels are contributor- and maintainer-owned. Follow the type-label convention in CONTRIBUTING.md.
- Only commit, open PRs, create issues, create tags, or create releases when explicitly asked by the user.

## Development Rules

- The program has no `setup.py` and no package layout: it is run as
  `bin/vmctl`.
- The baseline of the program is declared once, as `MIN_PYTHON_VERSION` of
  `bin/vmctl`. The installer reads the same constant.
- The runtime dependency of the program is PyYAML, and it is deliberately not
  pinned: the interpreter of the runtime user decides which build is used.
  The test dependencies are pinned in `requirements-dev.txt`.
- The configuration of the installation is rendered from the installer
  environment by one function, `render_cfg_from_install_env()` of
  `bin/vmctl`. Nothing else may render it.
- A command list, an option list or a table of the CLI must be derived from
  the parser of the program, never written by hand. A hand-written list is a
  second source of truth, and it drifts away from the program exactly when
  the program changes.

## Documentation Maintenance

Project structure changes over time. AGENTS.md and CONTRIBUTING.md are
guidance, not a replacement for checking the actual tree. If project
structure, commands, architecture, test flow, contribution rules, release
flow, or important entry points change, update the relevant Markdown file in
the same PR. Keep docs useful and stable, and keep Markdown updates small.
Do not duplicate the full file tree unless the project explicitly requires
it. Describe stable conventions and important entry points, not every file.

One topic has one home. When a document answers a question, the other
documents link to it instead of repeating the answer.

Every command, path, option and version reference has to match the current
code. The test suite checks the two kinds that can rot silently: the
relative links of the Markdown files and the `vmctl` commands and options
they name.

## PR / Review Expectations

Create focused changes and include test evidence when available; avoid direct pushes to protected branches.

Before PR work:
- Check git status.
- Review the full diff.
- Make sure only intended files are included.
- Make sure the branch is based on the repository's current default branch.
- Run the narrowest relevant tests/checks from repository evidence.
- If tests cannot run, report the exact command and exact error.
- Include summary, why/context, and validation/tests run.
- Include screenshots or manual verification steps for UI changes when relevant.
- Do not apply labels unless the user explicitly asks; follow the type-label convention in CONTRIBUTING.md.
- Do not mark work as ready if checks are unknown or failing.

## Issue Rules

- Only open an issue when the user explicitly asks.
- Verify the problem against the current code/state first.
- Search existing issues if possible.
- Describe facts only: actual behavior, expected behavior, reproduction steps, affected screen/API/module, and logs or screenshots when useful.
- Do not invent root cause; label a suspected root cause clearly as a hypothesis.
- Keep the issue actionable and specific.

## Release / Tag Rules

- Only create or update a tag/release when the user explicitly asks.
- Never treat a release as complete if the GitHub Release body is empty, placeholder, too thin, or unreviewed auto-generated-only notes.
- Open and read the created release before reporting completion.
- Compare the release notes with the previous release quality when a previous release exists.
- If GitHub Actions created a release without proper notes, update the release body before reporting completion.
- Do not invent changelog entries.
- Use commits, merged PRs, linked issues, tags, release history, and actual diffs only.
- Before marking release work as done, verify the GitHub Release page has the correct tag, title, body, and assets.
