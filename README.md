<div align="center">

# vmctl

Standalone virtual machine management for VMware ESXi — without vCenter.

![Release](https://img.shields.io/github/v/release/bashrusakh/vmctl?style=flat-square)
![ESXi](https://img.shields.io/badge/ESXi-7.0%2B-brightgreen?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-green?style=flat-square)

</div>

`vmctl` is a command-line tool for provisioning and operating virtual machines on a standalone ESXi host. It runs on a separate Linux management host and connects to one ESXi host over SSH and the vSphere API.

## What it does

- Creates VMs from prepared templates using cloud-init.
- Supports multiple datastores, template placement rules and disk formats.
- Applies resource limits and protects selected VMs from deletion.
- Manages the VM lifecycle: create, inspect, delete and permanently purge.
- Recovers interrupted operations and reconciles state with the ESXi inventory.
- Validates configuration, credentials and helper connectivity before operations.
- Keeps the ESXi helper identity separate from the SSH key installed in guest VMs.

## How it works

`vmctl` is designed for a **standalone ESXi host**. vCenter is not required or used.

The normal execution path uses the restricted, forced-command SSH helper installed on ESXi. The helper exposes only the operations `vmctl` needs. The direct ESXi backend is a break-glass option for helper recovery; it is disabled by default and requires both an explicit configuration setting and the `--allow-direct-esxi` flag.

The management host runs the CLI and `govc`; the ESXi host stores the VM files and executes the helper operations. The tool does not need to run on a Hermes host: the Hermes VM and the full-stack installer are only one possible deployment.

## Requirements

- VMware ESXi 7.0 or newer, installed as a standalone host.
- A Linux management host.
- Python 3.15 or newer and PyYAML.
- `govc` available on the runtime user's `PATH`.
- SSH connectivity from the management host to the ESXi helper account.

The generic setup and filesystem permissions are covered in the [installation guide](./docs/installation.md).

## Installation

There are two supported deployment paths:

1. **Generic installation** — install `vmctl` on any suitable Linux host and provide its configuration, secrets and runtime directories yourself. See the [installation guide](./docs/installation.md).
2. **Full-stack installation** — use the bundled installer to prepare the Linux host, create the ESXi accounts and install the forced-command helper. This is optional. See the [bootstrap guide](./README.bootstrap.md).

### Quick start: full-stack installation

Download the latest `hermes-vmctl-vX.Y.Z.tar.gz` archive from [GitHub Releases](https://github.com/bashrusakh/vmctl/releases/latest), then:

```bash
tar -xzf hermes-vmctl-v<version>.tar.gz
cd hermes-vmctl

cp install.env.example install.env
nano install.env

sudo scripts/install-full-stack.sh --env ./install.env

# The installer reads install.env through --env but does not copy it.
# vmctl also needs this file at its application path.
sudo install -m 600 -o vmctl-runner -g vmctl install.env /opt/hermes-vmctl/install.env

vmctl preflight
vmctl doctor
```

For an existing deployment, follow the upgrade instructions in the [bootstrap guide](./README.bootstrap.md).

## Create a VM

When the configuration defines template resource defaults and guest-access defaults, a VM can be created with just its name and template:

```bash
vmctl create --name web-prod-01 --template alma10
```

Explicit options override configured defaults:

```bash
vmctl create \
  --name web-prod-01 \
  --template alma10 \
  --cpu 4 \
  --ram-mb 8192 \
  --disk-gb 80 \
  --network "VM Network" \
  --user admin \
  --ssh-key-file ~/.ssh/id_ed25519.pub \
  --ip dhcp
```

`--ssh-key-file` must point to the **public** key. The matching private key must exist at the same path without the `.pub` suffix, be readable by the runtime user and have mode `0600`. The key halves must match.

## Commands

| Command | Purpose |
| --- | --- |
| `create` | Create a VM from a template. |
| `status` | Show the state record of a VM, including its tombstone after deletion. |
| `list` | List VM entities and their current phases. |
| `delete` | Power off and unregister a VM, then move its directory to the tombstone area. |
| `purge` | Permanently remove a deleted VM's tombstone. |
| `recover` | Reconcile recorded VM state with the ESXi inventory. |
| `reconcile` | Move artifacts of an interrupted create into the tombstone area. |
| `preflight` | Check configuration, secrets, drift, `govc` and the helper. |
| `doctor` | Run preflight checks plus runtime diagnostics. |
| `mode` | Show the effective backend mode and ESXi target. |
| `sync-check` | Compare the live configuration with the installer environment. |

`delete` is a recoverable move, not permanent removal. It preserves the VM directory under the datastore's tombstone area. `purge` is the separate, destructive operation that removes that tombstone. VMs listed in `protected_vms` cannot be deleted.

The complete syntax, options and output contracts are in the [CLI reference](./docs/cli.md).

## Output and exit codes

Commands print JSON to standard output. `preflight` and `doctor` show a human-readable report on a terminal and emit JSON when their output is piped or redirected.

```bash
vmctl preflight
vmctl preflight --format json
vmctl doctor --format text --no-color
```

| Exit code | Meaning |
| --- | --- |
| `0` | The command completed successfully. |
| `1` | The request was refused or the operation failed. |
| `2` | A diagnostic check failed, configuration drift was found, or recovery could not read the inventory. |

Expected errors are reported as one concise line on standard error. Unexpected errors retain their traceback for diagnosis.

## Security model

- The forced-command SSH helper is the supported backend and exposes a restricted command set.
- Direct mode is disabled by default; a CLI flag alone cannot enable it.
- VM names, datastore paths and network selections are validated.
- Resource quotas and `protected_vms` limit the scope of operations.
- The ESXi helper keypair and the guest-login keypair are separate and must never be exchanged.
- Deleted VMs are retained as tombstones until an explicit `purge` operation.

See the [operations guide](./docs/operations.md) and [troubleshooting guide](./docs/troubleshooting.md) for operational behavior and recovery procedures.

## Documentation

### Operator documentation

| Document | Covers |
| --- | --- |
| [Installation guide](./docs/installation.md) | Generic installation, runtime identity, directory layout and permissions. |
| [Bootstrap guide](./README.bootstrap.md) | Optional full-stack installer, ESXi bootstrap and upgrade procedure. |
| [CLI reference](./docs/cli.md) | Commands, options, output formats and exit codes. |
| [Configuration reference](./docs/configuration.md) | `vmctl.yaml`, secrets and `install.env`. |
| [Operations](./docs/operations.md) | VM lifecycle, state phases, quotas, diagnostics and recovery. |
| [Troubleshooting](./docs/troubleshooting.md) | Common errors and the checks to resolve them. |
| [Operator skill](./skills/devops/vmctl-ops/SKILL.md) | Post-install procedure for an automation agent. |

### Developer documentation

| Document | Covers |
| --- | --- |
| [Development guide](./docs/development.md) | Repository structure, dependencies, tests and releases. |
| [Contributing](./CONTRIBUTING.md) | Contribution workflow, coding conventions and issue triage. |
| [Agent instructions](./AGENTS.md) | Repository-specific guidance for coding agents. |

### Project history

- [Changelog](./CHANGELOG.md)
- [Integration and test log](./docs/BUGFIX_LIST_TEST_PHASE.md) — chronological engineering notes, not an operator procedure.

---

Made for clean and secure ESXi infrastructure.
