# Agent instructions for vmctl

## Project

`vmctl` manages virtual machines on a standalone VMware ESXi host without vCenter. It runs on a separate Linux management host and connects to ESXi over SSH and the vSphere API.

The supported backend is the restricted forced-command helper on ESXi. `bin/legacy_direct_esxi.py` is a break-glass backend; it must remain disabled unless both the configuration and the explicit CLI flag permit it.

The runtime base path is fixed at `/opt/vmctl` in `bin/vmctl`. The installer enforces `APP_DIR=/opt/vmctl`.

## Important entry points

| Path | Purpose |
| --- | --- |
| `bin/vmctl` | CLI, configuration, VM state, helper client and diagnostics. |
| `bin/legacy_direct_esxi.py` | Break-glass direct ESXi backend. |
| `scripts/install-full-stack.sh` | Installer for the Linux management host and ESXi bootstrap. |
| `scripts/bootstrap-esxi-side.sh` | ESXi-side bootstrap; runs under BusyBox ash. |
| `scripts/lib/load-env.sh` | Shared installer environment loader and validation. |
| `tools/render_vmctl_config.py` | Delegates to the canonical configuration renderer in `bin/vmctl`. |
| `tests/` | Unit, integration and documentation tests. |
| `skills/devops/vmctl-ops/` | Post-install operational skill for an agent. |

## Documentation ownership

Use one canonical document per topic. Link to it instead of copying its contents.

| Topic | Source of truth |
| --- | --- |
| Project overview | [README.md](./README.md) |
| Generic/manual installation | [docs/installation.md](./docs/installation.md) |
| Full-stack installer and ESXi bootstrap | [README.bootstrap.md](./README.bootstrap.md) |
| CLI syntax and options | [docs/cli.md](./docs/cli.md) |
| Configuration and environment variables | [docs/configuration.md](./docs/configuration.md) |
| VM lifecycle and recovery | [docs/operations.md](./docs/operations.md) |
| Error handling | [docs/troubleshooting.md](./docs/troubleshooting.md) |
| Development and tests | [docs/development.md](./docs/development.md) |
| Contribution process | [CONTRIBUTING.md](./CONTRIBUTING.md) |
| Release history | [CHANGELOG.md](./CHANGELOG.md) |

## Working rules

- Inspect the implementation and relevant tests before changing behavior or documentation.
- Do not guess about behavior, supported options, paths, defaults or compatibility.
- Keep changes focused. Do not add unrelated refactors.
- Preserve the existing architecture; do not add dependencies, frameworks or runtime services unless the task requires them.
- Do not silently change behavior outside the task scope.
- Never commit secrets, credentials, private keys, local configuration or generated runtime data.
- Do not bypass tests or CI. If a check cannot run, report the exact command and the reason.
- Keep documented commands, flags, paths and examples aligned with the code.
- Do not create issues, releases, tags or pull requests unless explicitly requested.

## Implementation constraints

- The CLI is a single script, `bin/vmctl`. Keep the project architecture simple.
- The Python minimum is declared by `MIN_PYTHON_VERSION` in `bin/vmctl`; the installer reads the same value.
- PyYAML is the only Python runtime dependency. Test dependencies are listed separately in `requirements-dev.txt`.
- `tools/render_vmctl_config.py` must delegate to `render_cfg_from_install_env()` in `bin/vmctl`. Do not create another configuration renderer.
- The installer is Bash. The ESXi-side bootstrap runs under BusyBox ash; the forced-command helper it installs must remain POSIX-clean.
- Derive CLI command and option documentation from the actual parser. The documentation tests check links, invocations, runtime-version claims and important installer contracts.

## Validation

For code, CLI or documentation changes, run the full suite:

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest
VMCTL_HELPER_SHELL=busybox python3 -m pytest
```

Integration tests require an explicitly configured ESXi host and are skipped by default:

```bash
VMCTL_RUN_INTEGRATION=1 python3 -m pytest -m integration
```

Do not run integration tests against an unspecified or production host.

## Before reporting completion

State which files changed, which checks actually ran, and any checks that could not be run. Do not claim tests passed without running them.
