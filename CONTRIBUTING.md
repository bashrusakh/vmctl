# Contributing to vmctl

## Project Context

Repository: `bashrusakh/vmctl` — default branch: `main`.

Project purpose: vmctl is a modern CLI tool for creating, managing, and
operating virtual machines on standalone ESXi without vCenter.

The tool runs on any suitable Linux host against one ESXi host over SSH. The
Hermes VM and the full-stack installer are one deployment of it, not a
requirement of it.

The repository, its dependencies and its commands are described in the
[development guide](./docs/development.md) and in the
[agent reference](./AGENTS.md).

## Branch Model

Use this stable policy:
- `main` is the protected default branch when it is the repository default branch.
- If the repository default branch has another name, treat that default branch as protected.
- Direct push to the default branch is disabled.
- Force-pushes and branch deletion on protected branches are disabled.
- Every change goes through a Pull Request.
- One approving review is required when the repository policy requires review.
- Emergency hotfixes may temporarily change branch protection only via GitHub UI/admin action.
- This protects against accidental pushes to the wrong branch and keeps a clean history.

## Workflow

```bash
git checkout main
git pull --ff-only
git checkout -b feature/short-description
# or fix/, chore/, docs/
# edit, commit, validate
git push -u origin feature/short-description
gh pr create --fill
```
Replace `main` with the repository's actual default branch when needed. Merge happens after review and CI/checks pass.

Branch prefixes:
- `feature/` — new functionality
- `fix/` — bug fix
- `chore/` — tooling, dependencies, CI, or refactor without behavior change
- `docs/` — documentation only

## Getting Started

```bash
# the test dependencies
python3 -m pip install -r requirements-dev.txt

# the suite
python3 -m pytest
```

The suite needs no ESXi host, no credentials and no network access. See
the [development guide](./docs/development.md) for the repository layout and
the dependencies.

## Dev Commands

The commands of the tool itself are in the
[CLI reference](./docs/cli.md). The commands of the repository are:

```bash
# the test suite
python3 -m pytest

# the suite under a POSIX-only shell
VMCTL_HELPER_SHELL=busybox python3 -m pytest

# the integration tests, which need a live ESXi host
VMCTL_RUN_INTEGRATION=1 python3 -m pytest -m integration
```

## Tests

The suite is pytest-based and lives in `tests/`. It needs Python 3.15+ (the supported range is 3.15 to 3.15.2) and no ESXi host, credentials, or network access.

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest
```

The CI runs the suite on the whole supported range, from 3.15 to 3.15.2. The
tests of the installer need `ssh-keygen` and `bash`; they exercise the shell
functions of `scripts/install-full-stack.sh` in isolation, with stubbed
binaries, so they need neither root nor an ESXi host.

The ESXi helper runs under `/bin/sh` on the host, where `/bin/sh` is busybox
ash, so the conformance tests are run a second time with a POSIX-only shell:

```bash
VMCTL_HELPER_SHELL=busybox python3 -m pytest
```

Tests that need a live ESXi host are marked `integration` and are skipped by default. Opt in explicitly with:

```bash
VMCTL_RUN_INTEGRATION=1 python3 -m pytest -m integration
```

Two of the tests read the documentation and check it against the code: the
link check resolves every relative link of the Markdown files, and the
command check verifies that every documented command and option exists in the
parser of `bin/vmctl`. A change of the CLI that is not reflected in the
documentation fails the suite.

## Before Submitting

- Check git status.
- Review the full diff.
- Make sure only intended files are included.
- Run the narrowest relevant tests/checks from repository evidence.
- If tests cannot run, report the exact command and exact error.
- Update the documentation that the change affects, in the same PR.

## Code Style

- Keep changes focused.
- Prefer clear, simple code over clever code.
- Avoid unrelated refactors.
- Do not silently change behavior outside the task scope.
- Reuse existing project style and architecture.
- Do not introduce new dependencies, frameworks, tooling, generated files, or large artifacts unless the change explicitly requires it.
- Do not commit secrets, tokens, credentials, local-only config, logs, cache files, benchmark outputs, or generated runtime artifacts unless explicitly required.
- Derive a command list, an option list or a table of the CLI from the parser of the program, never write it by hand.

## Commit Messages

Use this convention:
```text
scope: short imperative summary
```
- English only.
- Lowercase scope.
- Short imperative summary.
- No trailing period.
- Keep each commit specific to one logical change.

## Pull Requests

PR titles should be concise and describe the change. When the repository uses scoped PR titles, use:
```text
scope: short imperative summary
```
The PR body should include, at minimum:
- summary
- why/context
- validation/tests run
- screenshots or manual verification steps for UI changes, when relevant

This PR guidance is independent of the commit-message convention above. Do not import an unrelated title grammar or require a scope when the repository does not use scoped PR titles.
Do not mark work as ready if checks are unknown or failing.
AI-assisted contributions should include a co-author trailer when appropriate:
```text
Co-Authored-By: opencode
```

## Triage labels

Labels are triage metadata, not a correctness determination or merge approval. Apply the correct type label when opening an issue or pull request, subject to available labels.

Apply exactly one type label:
- `bug` — something is broken or behaves incorrectly.
- `enhancement` — new functionality or a feature request.
- `documentation` — documentation-only change or doc issue.
- `question` — a usage or support question.
- `refactor` — internal change with no behavior change.
- `ci` — CI, build, or tooling change.

Automation-managed labels (do not apply by hand): `needs-info` and `duplicate`.
`confirmed` is not automation-managed. It records human or verification-owned confirmation and must be applied only by maintainers or authorized triagers after relevant verification.
`priority-*` and other operational labels are maintainer-owned.

## Issues

Before opening an issue, verify the problem against the current code/state and search existing issues if possible. Describe facts only; do not invent root cause. If root cause is only suspected, label it as a hypothesis. Include the category's relevant reproduction, expected behavior, affected component, environment/version, evidence, and constraints. Keep the issue actionable and specific.

## Documentation Maintenance

Project structure changes over time. AGENTS.md and CONTRIBUTING.md are guidance, not a replacement for checking the actual tree. If project structure, commands, architecture, test flow, contribution rules, release flow, or important entry points change, update the relevant Markdown file in the same PR. Keep docs useful and stable, and keep Markdown updates small. Do not duplicate the full file tree unless the project explicitly requires it. Describe stable conventions and important entry points, not every file.

One topic has one home: when a document answers a question, the other
documents link to it instead of repeating the answer. Every command, path,
option and version reference has to match the current code — a wrong command
in the documentation is a defect.

## Releases

Every release must include meaningful release notes. Before publishing, check previous notes, review changes since the previous tag, and use actual commits, merged PRs, linked issues, and final code changes. Do not invent features, fixes, impact, or breaking changes. Call out user-visible, breaking, migration, compatibility, security, benchmark/default, and data-format changes when relevant. If a release is created automatically by GitHub Actions, its body must still be reviewed and updated before completion. A GitHub Release with an empty, placeholder, too thin, or unreviewed auto-generated-only body is considered unfinished, even if the tag and assets were created successfully. Before marking release work as done, verify the GitHub Release page contains the correct tag, title, body, and assets.

The release notes come from the entries of the [changelog](./CHANGELOG.md) of
that version.

## Project Structure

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

## Security and Runtime Notes

The program runs as the runtime user of the installation, which owns the
state, the locks, the logs and the secrets. The secrets are readable by that
user only: `secrets/esxi.env` and the private key of the vmctl → ESXi helper
keypair have mode `0600`, and `secrets/` has mode `0700`.

The direct ESXi backend is a break-glass path. It is disabled by default and
a flag alone never enables it.

The two keypairs — the vmctl → ESXi helper keypair and the guest-login
keypair — are never mixed up. The helper keypair must never reach a guest,
and the guest-login keypair must never reach the ESXi host.

## Questions / Support

Open an issue, as described in the issue rules above.

## License

MIT, as the badge of the [README](./README.md) states. The repository has no
separate license file.
