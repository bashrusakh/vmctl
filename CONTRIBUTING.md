# Contributing to vmctl

This document covers the contribution workflow. Architecture, dependencies and test commands are maintained in the [development guide](./docs/development.md).

## Workflow

1. Start from the repository's current default branch.
2. Create a focused branch for the change.
3. Make the smallest change that solves the issue.
4. Run the relevant tests and documentation checks.
5. Open a pull request with a clear summary and validation results.
6. Merge after required reviews and CI checks pass.

Use these branch prefixes:

| Prefix | Use |
| --- | --- |
| `feature/` | New functionality. |
| `fix/` | Bug fix. |
| `chore/` | Tooling, dependencies, CI or refactoring without a behavior change. |
| `docs/` | Documentation-only changes. |

Example:

```bash
git checkout main
git pull --ff-only
git checkout -b docs/short-description
# edit and validate
git push -u origin docs/short-description
gh pr create --fill
```

Use the repository's actual default branch if it is no longer `main`. Do not force-push shared branches.

## Tests and documentation

Run the checks relevant to the change. For code, CLI or documentation changes, use the test commands in the [development guide](./docs/development.md).

Documentation is part of the product. Update the canonical document for changed behavior and adjust links from other pages rather than duplicating the same explanation. Every documented command, option, path and default must match the current implementation.

## Code style

- Keep changes focused and easy to review.
- Prefer clear, direct code over clever abstractions.
- Reuse the existing architecture and conventions.
- Do not introduce a dependency, framework or service without a concrete need.
- Do not silently change unrelated behavior.
- Do not commit credentials, private keys, tokens, local configuration or runtime artifacts.

## Commit messages

Use this format:

```text
scope: short imperative summary
```

Use English, a lowercase scope and a short imperative summary. Do not add a trailing period. Keep each commit focused on one logical change.

## Pull requests

Use a concise title that describes the change. The pull request description should include:

- Summary of the change.
- Why the change is needed and relevant context.
- Tests and checks run, with their results.
- Screenshots or manual verification steps for UI changes, when relevant.
- Relevant compatibility risks or migration notes.

Do not mark a pull request ready while required checks are failing or their status is unknown.

## Issues and labels

Before opening an issue, verify behavior against the current code and search for an existing report. Describe reproducible facts: expected behavior, actual behavior, steps, affected component, environment/version and useful evidence. Do not state a suspected root cause as fact.

Use one type label when creating an issue or pull request, where the repository's label set supports it:

| Label | Meaning |
| --- | --- |
| `bug` | Existing behavior is broken. |
| `enhancement` | New functionality or capability. |
| `documentation` | Documentation-only change or documentation defect. |
| `question` | Usage or support question. |
| `refactor` | Internal change without intended behavior change. |
| `ci` | CI, build or tooling change. |

Automation and maintainer labels, such as `needs-info`, `duplicate`, `confirmed` and `priority-*`, are not contributor-owned. Do not apply them unless authorised.

## Releases

Release preparation is maintainer work. Keep [CHANGELOG.md](./CHANGELOG.md) accurate, review all changes since the previous tag and publish notes based on actual commits, merged pull requests, issues and final code. Include user-visible changes, breaking changes, migrations, compatibility and security changes, and changed defaults or data formats where applicable.
