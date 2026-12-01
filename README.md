<div align="center">

# vmctl

Simple, safe, and reliable virtual machine management for standalone ESXi

![Version](https://img.shields.io/badge/version-0.1.6-blue?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.15%2B-blue?style=flat-square)
![ESXi](https://img.shields.io/badge/ESXi-7.0%20Enterprise-brightgreen?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-green?style=flat-square)

</div>

<br>

`vmctl` is a modern CLI tool for creating, managing, and operating virtual
machines on standalone ESXi without vCenter.

## The execution model

`vmctl` is a Python program that talks to **one ESXi host over SSH**. It
runs on any suitable Linux host: the Hermes VM and the full-stack installer
are one deployment of it, not a requirement of it.

- **The supported backend** is the forced-command helper on the ESXi host.
- **The direct backend** is a break-glass path for a broken helper. It is
  disabled by default and never enabled by a flag alone.
- **vCenter is not used.** The target is a standalone ESXi 7.0 or newer.

## Key Features

- Fully standalone (works without vCenter)
- Template-based provisioning with cloud-init
- Multi-datastore support with placement control
- Strict quotas and protection for critical VMs (`protected_vms`)
- Full lifecycle: `create → status → delete → purge`, plus `recover` and
  `reconcile` for the interrupted ones
- Two separate keypairs: the vmctl → ESXi helper identity and the guest login
- Secure model: forced-command SSH helper with minimal privileges
- Built-in diagnostics: `preflight + doctor`

## Requirements

- ESXi 7.0+ Enterprise (standalone)
- Linux host with Python 3.15+ and PyYAML
- `govc` on the host (the full-stack installer installs it)
- SSH access from the vmctl host to the ESXi host

### Python version

`vmctl` needs **Python 3.15 or newer**. The project targets the latest
stable release of Python, and **3.15.2** is the current stable release. The
minimum is declared once, as the `MIN_PYTHON_VERSION` constant of
`bin/vmctl`, and the program checks it when it starts — before the
annotations of the module are evaluated — so an older interpreter gets a
clear message and not a `TypeError` from inside the module. The installer
reads the same constant, states the interpreter it uses, and refuses to go
on with an interpreter that is older than the baseline.

The annotations of the program (`bytes | None`, `list[str]`) need 3.10, so
the syntax of the program does not decide the baseline: the baseline is a
decision of the project, and the CI runs the suite on the whole declared
range.

#### The distributions

**No current enterprise distribution ships Python 3.15 by default.** The
newest interpreter they ship is 3.14, and there it is an add-on package,
not the `python3` of the system.

| Distribution | Default `python3` | Newest Python it ships | Meets 3.15 | Source |
| --- | --- | --- | --- | --- |
| RHEL 8 / EL8 | 3.6 | 3.12 (`python3.12`) | **No** | Red Hat docs |
| RHEL 9 / EL9 | 3.9 | 3.14 (`python3.14`, since 9.8) | **No** | Red Hat docs, Red Hat developers blog |
| RHEL 10 / EL10 | 3.12 | 3.14 (`python3.14`, since 10.2) | **No** | Red Hat docs, Red Hat developers blog |
| SUSE Linux Enterprise Server 15 | 3.6 | 3.11 (Python 3 module) | **No** | SUSE docs |
| Ubuntu 22.04 LTS | 3.10 | 3.11 | **No** | Ubuntu for Developers |
| Ubuntu 24.04 LTS | 3.12 | 3.12 | **No** | Ubuntu for Developers |
| Ubuntu 26.04 LTS | 3.14 | 3.14 | **No** | Canonical Launchpad |
| Debian 12 (bookworm) | 3.11 | 3.11 | **No** | Debian release notes |
| Debian 13 (trixie) | 3.13 | 3.13 | **No** | Debian release notes |
| Fedora 43 and 44 | 3.14 | 3.14 | **No** | Fedora packages |

The sources of the table: the default interpreter and the shipped versions
of RHEL 8, 9 and 10 are from the Red Hat documentation (*Installing and
using dynamic programming languages*); Python 3.14 on RHEL 9.8 and 10.2 is
from the Red Hat developers blog (*New features in Python 3.14*);
SUSE Linux Enterprise Server 15 is from the SUSE documentation (the
default is 3.6, and the Python 3 module provides the newer interpreters);
Ubuntu is from *Available Python versions* of Ubuntu for Developers and
from Canonical's Launchpad (the `python3-defaults` source package of Ubuntu
26.04 LTS is 3.14.3); Debian is from the release notes of Debian 13
(trixie), which compare Python 3.11 of Debian 12 with Python 3.13 of
Debian 13; Fedora is from the Fedora package `python3`: Fedora 43 and
Fedora 44 ship 3.14, and the move to 3.15 is targeted at Fedora 45.

The rebuilds of RHEL — Oracle Linux, Rocky Linux, AlmaLinux — ship the same
versions as the RHEL release they rebuild.

#### What an operator has to install

Because no distribution ships 3.15, the operator installs the current
stable release itself: the source release of
[Python 3.15.2](https://www.python.org/downloads/release/python-3152/), or a
vendor build that provides it.

The interpreter has to be the `python3` that the runtime user resolves,
because the runtime starts the program through `python3`. Check that before
you run the installer:

```bash
sudo -u vmctl-runner python3 --version   # has to report 3.15 or newer
```

On Enterprise Linux `sudo` resolves commands through its `secure_path`,
which does not include `/usr/local/bin` by default: an interpreter that is
installed there is only found when the `secure_path` of `sudo` includes
its directory, or when it is installed as `/usr/bin/python3`. The installer
asks the runtime user for that interpreter — with the same
`sudo -u <runtime user> python3` the runtime uses — and installs the
dependency for exactly that interpreter, so the runtime user can import it.

## Quick Start

```bash
# Download and install
curl -L https://github.com/bashrusakh/vmctl/releases/latest/download/hermes-vmctl-v0.1.6.tar.gz -o hermes-vmctl.tar.gz

tar -xzf hermes-vmctl.tar.gz
cd hermes-vmctl

cp install.env.example install.env
nano install.env

sudo scripts/install-full-stack.sh --env ./install.env

# The tool reads the installer environment from /opt/hermes-vmctl/install.env.
# The installer reads it through --env and does not copy it, so it has to be
# placed where the tool looks for it, readable by the runtime user.
sudo install -m 600 -o vmctl-runner -g vmctl install.env /opt/hermes-vmctl/install.env

vmctl preflight
vmctl doctor
```

That is the **full-stack installation**: one script manages the vmctl host,
the ESXi accounts and the helper. It is optional — the
[installation guide](./docs/installation.md) documents the generic setup of
`vmctl` on any Linux host, without it.

> **An existing installation has to run the installer again after the
> upgrade.** The generated configuration of this release has a `defaults`
> block that the configuration of an earlier release does not have, and the
> drift check reports the missing fields as drift and refuses to create a
> VM:
>
> ```text
> vmctl: install.env drift detected: defaults.user cfg=None env='vmctl'; defaults.ssh_key_file cfg=None env='/opt/hermes-vmctl/secrets/guest_ssh_key.pub'
> ```
>
> See
> [Upgrading an existing installation](./README.bootstrap.md#upgrading-an-existing-installation).

> An installation that was made with an earlier release has to run the
> ESXi-side bootstrap again: the helper on the ESXi host gained the
> `probe-vm` command, an exclusive `mkdir-vm` and idempotent
> `soft-delete`/`purge`. See
> [Updating the ESXi side of an existing installation](./README.bootstrap.md#updating-the-esxi-side-of-an-existing-installation).

### VM Creation Example

With the defaults of the configuration a create needs nothing but the name
and the template: the cpu, the memory and the disk size come from the
template, the guest user and the guest-login key from the global defaults.

```bash
vmctl create --name web-prod-01 --template alma10
```

Every default can be overridden with an explicit flag:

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

The matching private key of `--ssh-key-file` is the same path without the
trailing `.pub`: `~/.ssh/id_ed25519` has to exist, be readable and have `0600`
permissions, and the two halves have to belong together. The tool refuses a
key pair whose halves do not match, and a private key file, before anything
is provisioned.

## The two keypairs

`vmctl` uses two SSH keypairs, and they are never mixed up.

| Keypair | What it is | Private half | Public half |
| --- | --- | --- | --- |
| **vmctl → ESXi helper** | The identity of the vmctl runtime on the ESXi host. The private half signs every helper call; the public half is the one that is authorised for the ESXi helper account. | `<APP_DIR>/secrets/vmctl_ssh_key` (mode `0600`, owned by the runtime user) | `<APP_DIR>/secrets/vmctl_ssh_key.pub` (mode `0644`), installed in the `authorized_keys` of the ESXi helper account (`vmctl-ssh` in the full-stack installation) |
| **guest login** | The login of the operator in the VM that is created. The public half is installed in the `authorized_keys` of the guest user; the private half is used for the SSH access to the guest and for the readiness check of the create. | `<APP_DIR>/secrets/guest_ssh_key` (mode `0600`) when the installer generated it; otherwise the private key of the keypair the operator supplied | `<APP_DIR>/secrets/guest_ssh_key.pub` when the installer generated it; otherwise the file given to `--ssh-key-file`, or to `GUEST_SSH_KEY_FILE` in `install.env` |

`<APP_DIR>` is `/opt/hermes-vmctl` in the full-stack installation — an example
of that deployment, not a requirement.

The helper keypair must never reach a guest, and the guest-login keypair must
never reach the ESXi host. The installer generates the guest-login keypair
only when `install.env` does not name one, and it never rotates a valid
guest-login keypair: the public half of it is already installed in the
guests that were created from it.

The vmctl → ESXi helper keypair is the one exception, and the rotation is
deliberate: **an ed25519 helper key is replaced on every installer run**,
because an ESXi host in FIPS mode rejects ed25519 keys. The old public half
stays in the `authorized_keys` of the ESXi host — the bootstrap only
appends to that file and never removes an entry — so the previous key
remains authorised on the ESXi host after the rotation. A helper key of any
other type is kept, and its public half is rebuilt from the private key
when it is missing or does not belong to it.

## The commands

| Command | What it does |
| --- | --- |
| `create` | Create a VM from a template. |
| `status` | Show the state record of one VM. |
| `list` | List the VMs, one row per VM entity. |
| `delete` | Delete a VM: unregister it and move its directory to the tombstone area. |
| `purge` | Remove the tombstone of a deleted VM for good. |
| `recover` | Reconcile the state with the ESXi inventory. |
| `reconcile` | Reconcile the datastore artifacts of a create that did not finish. |
| `preflight` | Check the configuration, the secrets and the helper. |
| `doctor` | Run the full diagnostics. |
| `mode` | Show the effective mode and the ESXi target. |
| `sync-check` | Compare the configuration with the installer environment. |

Every record of a VM carries its `phase`, `vmctl list` reports one row per VM
entity, and `vmctl status` finds the tombstone of a VM that was deleted.

The [CLI reference](./docs/cli.md) documents every command with its options.

## Output and errors

`preflight` and `doctor` print a human-readable report on a terminal and the
machine-readable JSON when the output is piped or redirected:

```bash
vmctl preflight              # the report
vmctl preflight | tee out    # the JSON
vmctl preflight --format json
vmctl preflight --format text --no-color
```

`--format text` and `--format json` force the format, whatever the stream
is; `--no-color` switches the colour of the report off, and the conventional
`NO_COLOR` environment variable does the same. The JSON is the contract of
the two commands: the same schema (`ok` and `checks`), the same values and
the same exit statuses — `2` when a check failed.

An expected error — a refused request, a bad input, a missing file — is one
concise line on stderr and a non-zero exit status:

```text
vmctl: invalid vm name
```

The exit status is `1` for an error and `2` for a failed check of `preflight`
or `doctor`. An error the tool does not raise deliberately still prints its
traceback, so a defect stays diagnosable.

## Security

- Direct mode is disabled by default
- Forced-command SSH helper with whitelisted commands
- Strict path and name validation
- Protected VM list support (`protected_vms`)
- The vmctl → ESXi helper keypair and the guest-login keypair are separate

## Documentation

### Operator documentation

| Document | Owns |
| --- | --- |
| [Installation guide](./docs/installation.md) | The generic setup of `vmctl` on any Linux host: the requirements, the layout, the runtime identity, the permissions and the secret locations. |
| [Bootstrap guide](./README.bootstrap.md) | The optional full-stack installer and the ESXi-side bootstrap. |
| [CLI reference](./docs/cli.md) | Every command, every option, the output shapes and the exit statuses. |
| [Configuration reference](./docs/configuration.md) | The configuration file, the secrets file and the installer environment. |
| [Operations](./docs/operations.md) | The VM lifecycle, the phases, the limits, the diagnostics and the recovery. |
| [Troubleshooting](./docs/troubleshooting.md) | What to do when a command refuses what it was asked. |
| [Operator skill](./skills/devops/vmctl-ops/SKILL.md) | The post-install procedure for an agent. |

### Developer documentation

| Document | Owns |
| --- | --- |
| [Development guide](./docs/development.md) | The repository, the dependencies, the tests and the release. |
| [Contributing](./CONTRIBUTING.md) | The contribution workflow, the style and the triage labels. |
| [Agent reference](./AGENTS.md) | The rules an agent works by in this repository. |

### History

The changelog and the engineering records are kept apart from the operator
instructions above: they describe one point in time, not the current
release.

- [Changelog](./CHANGELOG.md)
- [Integration and Test Log](./docs/BUGFIX_LIST_TEST_PHASE.md) — the
  chronological record of the fixes, the findings and the test observations of
  the integration and test phase.

---

Made with ❤️ for clean and secure ESXi infrastructure
