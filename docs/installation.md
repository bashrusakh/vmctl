# Installing vmctl

`vmctl` is a Python program that talks to one ESXi host over SSH. It needs
neither a Hermes host nor the full-stack installer: a standalone deployment
provides the same files the installer would have created, in the same layout,
because the program reads them from fixed paths.

There are two ways to install it:

- **[Generic setup](#generic-setup)** — you provide the files yourself. This
  is the way to install `vmctl` on a host that is not a Hermes host.
- **[The full-stack installer](#the-full-stack-installer)** — one script
  creates the accounts, the helper and the configuration on both hosts. This
  is the deployment of the [bootstrap guide](../README.bootstrap.md), and it
  is optional.

## Requirements

| Requirement | Detail |
| --- | --- |
| ESXi | 7.0 or newer, standalone. vCenter is not used. |
| Linux host | Any host with Python 3.15 or newer. |
| PyYAML | The only runtime dependency of the program. |
| `govc` | The vSphere CLI, on the `PATH` of the runtime user. |
| SSH | From the vmctl host to the ESXi host, as the helper account. |

### The Python version

`vmctl` needs **Python 3.15 or newer**. The project targets the latest
stable release of Python, and **3.15.2** is the current stable release. The
minimum is declared once, as the `MIN_PYTHON_VERSION` constant of
`bin/vmctl`, and the program checks it when it starts — before the
annotations of the module are evaluated — so an older interpreter gets a
clear message and not a `TypeError` from inside the module.

The annotations of the program (`bytes | None`, `list[str]`) need 3.10, so
the syntax of the program does not decide the baseline: the baseline is a
decision of the project, and the CI runs the suite on the whole declared
range.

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

Because no distribution ships 3.15, the operator installs the current stable
release itself: the source release of
[Python 3.15.2](https://www.python.org/downloads/release/python-3152/), or a
vendor build that provides it.

The interpreter has to be the `python3` that the **runtime user** resolves,
because the runtime starts the program through `python3`. Check it before
the tool is used:

```bash
sudo -u vmctl-runner python3 --version   # has to report 3.15 or newer
```

On Enterprise Linux `sudo` resolves commands through its `secure_path`,
which does not include `/usr/local/bin` by default: an interpreter that is
installed there is only found when the `secure_path` of `sudo` includes its
directory, or when it is installed as `/usr/bin/python3`. The dependency has
to be importable by that same user: a dependency only root can import is of
no use to the runtime.

## Generic setup

The program reads everything from one application directory. Below it is
called `<APP_DIR>`; the full-stack installation uses `/opt/hermes-vmctl`.

### The layout

```text
<APP_DIR>/
├── bin/vmctl                 # the program
├── config/vmctl.yaml         # the configuration
├── install.env               # the installer environment the configuration is checked against
├── secrets/
│   ├── esxi.env              # the ESXi connection and the govc credentials
│   ├── vmctl_ssh_key(.pub)   # the vmctl → ESXi helper keypair
│   └── guest_ssh_key(.pub)   # the guest-login keypair
└── state/                    # the state of the VMs (vmctl creates it)
```

### The runtime identity

`vmctl` writes its state, its locks and its audit log below the application
directory, so the **runtime user** has to own that directory and be able to
read the configuration and the secrets.

The runtime user is a local system account with no login shell. The
full-stack installation calls it `vmctl-runner`; that name is an example of
that deployment, not a requirement of the tool.

### The installer environment

`vmctl` reads the installer environment from `<APP_DIR>/install.env`, and
the **runtime user** has to be able to read it: the file belongs to the
runtime user, and its mode is `0600`.

The installer of the full-stack installation reads the environment through
its `--env` option and **does not copy it**, so the file has to be placed
at that path:

```bash
sudo install -m 600 -o vmctl-runner -g vmctl install.env /opt/hermes-vmctl/install.env
```

The file at that path has to be the same environment the configuration was
rendered from: the drift check renders the expected configuration from it
and compares it field by field with the live configuration.

When the file is not there, the tool cannot compare the configuration with
the installer environment and says so:

```text
vmctl: install env not found: /opt/hermes-vmctl/install.env
```

`vmctl create` refuses to run with that message, and `vmctl preflight` and
`vmctl doctor` report the check `config_drift_install_env` as failed.

### The two keypairs

`vmctl` uses two SSH keypairs, and they are never mixed up.

| Keypair | What it is | Private half | Public half |
| --- | --- | --- | --- |
| **vmctl → ESXi helper** | The identity of the vmctl runtime on the ESXi host. The private half signs every helper call; the public half is the one that is authorised for the ESXi helper account. | `<APP_DIR>/secrets/vmctl_ssh_key` (mode `0600`, owned by the runtime user) | `<APP_DIR>/secrets/vmctl_ssh_key.pub` (mode `0644`), installed in the `authorized_keys` of the ESXi helper account |
| **guest login** | The login of the operator in the VM that is created. The public half is installed in the `authorized_keys` of the guest user; the private half is used for the SSH access to the guest and for the readiness check of the create. | `<APP_DIR>/secrets/guest_ssh_key` (mode `0600`) when the installer generated it; otherwise the private key of the keypair the operator supplied | `<APP_DIR>/secrets/guest_ssh_key.pub` when the installer generated it; otherwise the file given to `--ssh-key-file`, or to `GUEST_SSH_KEY_FILE` in `install.env` |

The helper keypair must never reach a guest, and the guest-login keypair
must never reach the ESXi host.

### The steps

```bash
# the layout the program reads
sudo install -d -m 750 /opt/hermes-vmctl/{bin,config,secrets,state}

# the vmctl → ESXi helper keypair: the public half is the one that is
# authorised for the helper account on the ESXi host
ssh-keygen -t rsa -b 3072 -f /opt/hermes-vmctl/secrets/vmctl_ssh_key -N '' -C 'vmctl@host'

# the guest-login keypair: the public half is the one that goes into the guest
ssh-keygen -t rsa -b 3072 -f /opt/hermes-vmctl/secrets/guest_ssh_key -N '' -C 'vmctl-guest@host'

# the installer environment, and the configuration it renders
cp install.env.example /opt/hermes-vmctl/install.env   # and edit it
set -a; . /opt/hermes-vmctl/install.env; set +a
python3 tools/render_vmctl_config.py > /opt/hermes-vmctl/config/vmctl.yaml

# the secrets of the connection
cat > /opt/hermes-vmctl/secrets/esxi.env <<'EOF'
export ESXI_HOST='esxi.example.test'
export ESXI_USER='vmctl-ssh'
export ESXI_SSH_PORT='22'
export ESXI_SSH_KEY='/opt/hermes-vmctl/secrets/vmctl_ssh_key'
export GOVC_URL='https://esxi.example.test/sdk'
export GOVC_USERNAME='vmctl-api'
export GOVC_PASSWORD='...'
export GOVC_INSECURE=1
export GOVC_DATASTORE='datastore1'
export GOVC_NETWORK='VM Network'
EOF
chmod 600 /opt/hermes-vmctl/secrets/esxi.env
```

Then hand the directory to the runtime user, which has to own it:

```bash
sudo chown -R vmctl-runner:vmctl /opt/hermes-vmctl
sudo chmod 700 /opt/hermes-vmctl/secrets
```

`vmctl create` compares the configuration with `install.env` and refuses to
run when the two drift apart, so they have to be changed together.

### On the ESXi host

The ESXi host needs the forced-command helper, the API account `govc`
authenticates with and the helper account the SSH calls use.
`scripts/bootstrap-esxi-side.sh` installs all three. It needs root on the
ESXi host and the environment of the installation (`API_USER`, `API_PASS`,
`SSH_USER`, `SSH_PASS`, `SSH_PUBKEY`, `HERMES_IP`, `DATASTORES`,
`DEFAULT_DATASTORE`, `SSH_ROLE`, `INSTALL_HELPER`).

The [bootstrap guide](../README.bootstrap.md#updating-the-esxi-side-of-an-existing-installation)
describes how to run it and what it needs.

### The check

```bash
vmctl preflight
vmctl doctor
```

`preflight` checks the configuration, the secrets, the drift against
`install.env`, `govc` and the helper. `doctor` adds the runtime checks. A
failed check exits with the status `2` and names what failed.

## The full-stack installer

The installer is one script that manages the vmctl host, the ESXi accounts
and the helper in one run. It is one deployment of `vmctl`, not a
requirement of it.

```bash
cp install.env.example install.env
nano install.env
sudo scripts/install-full-stack.sh --env ./install.env
```

Add `--dry-run` to see what it would do without changing anything.

The installer creates the runtime user, the application directory, the
sudoers rule, the two keypairs, the configuration and the secrets on the
vmctl host, and the API account, the helper account, the role and the
forced-command helper on the ESXi host. It also installs `govc` and the
dependency of the program.

The paths, the users and the wrappers of that deployment are examples of it:
`vmctl` does not need a Hermes host, a Hermes user or these names. The
[bootstrap guide](../README.bootstrap.md) documents the deployment in
detail.

An installation that was made with an earlier release has to run the
installer again after the upgrade, because the generated configuration of
this release has fields that the configuration of an earlier release does
not have. The [bootstrap guide](../README.bootstrap.md#upgrading-an-existing-installation)
describes the symptom and the remedy.

## The permissions

| Path | Mode | Owner |
| --- | --- | --- |
| `<APP_DIR>` | `750` | the runtime user |
| `<APP_DIR>/bin` | `750` | the runtime user |
| `<APP_DIR>/state` | `750` | the runtime user |
| `<APP_DIR>/logs` | `750` | the runtime user |
| `<APP_DIR>/secrets` | `700` | the runtime user |
| `<APP_DIR>/secrets/esxi.env` | `600` | the runtime user |
| `<APP_DIR>/secrets/vmctl_ssh_key` | `600` | the runtime user |
| `<APP_DIR>/secrets/guest_ssh_key` | `600` | the runtime user |
| `<APP_DIR>/secrets/*.pub` | `644` | the runtime user |
| `<APP_DIR>/config/vmctl.yaml` | `640` | the runtime user |
| `<APP_DIR>/install.env` | `600` | the runtime user |

The secrets are readable by the runtime user only. The private key of the
guest-login keypair needs `0600` — a key with looser permissions is
refused before anything is provisioned.

## The secret locations

| Secret | Where |
| --- | --- |
| The connection to the ESXi host and the `govc` credentials | `<APP_DIR>/secrets/esxi.env` |
| The private half of the vmctl → ESXi helper keypair | `<APP_DIR>/secrets/vmctl_ssh_key` |
| The public half of the vmctl → ESXi helper keypair | `<APP_DIR>/secrets/vmctl_ssh_key.pub` — also in the `authorized_keys` of the ESXi helper account |
| The private half of the guest-login keypair | `<APP_DIR>/secrets/guest_ssh_key`, or the private key of the keypair the operator supplied |
| The public half of the guest-login keypair | `<APP_DIR>/secrets/guest_ssh_key.pub`, or the file given to `--ssh-key-file` — also in the `authorized_keys` of the guest user |
| The generated passwords of the ESXi accounts | `<APP_DIR>/secrets/generated-passwords.txt` |
| The installer environment | `<APP_DIR>/install.env` |

The guest-login keypair is never rotated by the installer: the public half
of it is already installed in the guests that were created from it.

The vmctl → ESXi helper keypair is the one exception, and the rotation is
deliberate: an ed25519 helper key is replaced on every installer run,
because an ESXi host in FIPS mode rejects ed25519 keys. The old public half
stays in the `authorized_keys` of the ESXi host — the bootstrap only
appends to that file and never removes an entry — so the previous key
remains authorised on the ESXi host after the rotation.
