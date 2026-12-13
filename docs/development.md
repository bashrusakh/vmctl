# Developing vmctl

This guide covers the architecture, dependencies, tests and release workflow. The contribution process is in [CONTRIBUTING.md](../CONTRIBUTING.md).

## Architecture

`vmctl` is a single CLI program in `bin/vmctl`. It owns argument parsing, configuration loading, VM state transitions, helper calls and diagnostics.

The normal backend is the restricted forced-command helper installed on ESXi. `bin/legacy_direct_esxi.py` implements the disabled-by-default break-glass backend.

The full-stack management-host installer is `scripts/install-full-stack.sh`. The ESXi-side bootstrap is `scripts/bootstrap-esxi-side.sh` and runs under BusyBox ash on the ESXi host. The helper it installs must remain POSIX-clean; its conformance tests exercise it under POSIX shells.

The runtime base path is fixed at `/opt/vmctl` in `bin/vmctl`. The installer enforces the same value through `APP_DIR`.

## Dependencies

| Dependency | Use |
| --- | --- |
| Python 3.15 or newer | CLI runtime and tests. The minimum is declared in `bin/vmctl`; CI tests only the current stable patch version pinned in `.python-version`. A new release line must update the CLI baseline, installer and docs together. |
| PyYAML | Runtime configuration parser. |
| `govc` | External vSphere CLI used by runtime operations and diagnostics. |
| pytest | Test runner. |
| Bash and `ssh-keygen` | Installer tests and temporary test keypairs. |
| dash and BusyBox | Shell-conformance tests for the ESXi helper. |

The test dependencies are listed in `requirements-dev.txt`:

```bash
python3 -m pip install -r requirements-dev.txt
```

PyYAML is the only Python runtime dependency of the CLI. Development requirements are separate from the runtime environment.

## Tests

The unit and documentation tests run without an ESXi host, credentials or network access:

```bash
python3 -m pytest
```

The ESXi helper runs on the host under BusyBox ash. Run the suite with that shell selected as well:

```bash
VMCTL_HELPER_SHELL=busybox python3 -m pytest
```

The CI workflow runs the test suite on the declared Python matrix and exercises the helper under POSIX shells, including BusyBox ash. The exact matrix and commands are in [`.github/workflows/tests.yml`](../.github/workflows/tests.yml).

Tests that require a live ESXi host are marked `integration` and are skipped by default. Opt in explicitly:

```bash
VMCTL_RUN_INTEGRATION=1 python3 -m pytest -m integration
```

Do not enable integration tests unless the environment and target ESXi host are intentionally configured for them.

## Documentation checks

Two tests keep documentation aligned with the repository:

| Test | What it checks |
| --- | --- |
| `tests/test_docs_links.py` | Relative Markdown links resolve to existing files and headings. |
| `tests/test_docs_commands.py` | Documented `vmctl` subcommands and their options exist in the CLI parser. |
| `tests/test_docs_python_version.py` | Operator-facing Python minimums match the version declared by the CLI. |
| `tests/test_docs_claims.py` | Critical operational claims match the installer and helper behavior. |

The command checker reads the CLI parser through `tests/vmctl_parser.py`. Do not maintain a second hand-written command or option list in tests.

Run the full suite after changing documentation. A documentation edit is incomplete while a documentation guard fails.

## Release

A release is a version tag and a GitHub Release with reviewed notes:

```bash
git tag -a v<version> -m "vmctl <version>"
git push origin v<version>
gh release create v<version> --title "vmctl <version>" --notes-file CHANGELOG.md
```

Before publishing, compare the proposed notes with the commits, merged pull requests, linked issues and final code changes since the previous tag. Do not invent changes or impact. Release notes should cover user-visible changes, breaking changes, migrations, compatibility and security changes, and changed defaults or data formats where applicable.

`CHANGELOG.md` is the project's release history.
