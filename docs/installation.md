# Installing vmctl

This guide describes a manual installation on a Linux management host. It covers the runtime files, identity, configuration and permissions. The optional installer that also prepares the ESXi host is documented in the [full-stack bootstrap guide](../README.bootstrap.md).

`vmctl` can run on any suitable Linux management host; it does not require a separate management product or vCenter.

## Requirements

| Requirement | Detail |
| --- | --- |
| ESXi | 7.0 Enterprise or newer, standalone. |
| Linux host | A supported Linux distribution with Python 3.15 or newer. |
| PyYAML | Runtime dependency imported by the CLI. |
| `govc` | vSphere CLI available on the runtime user's `PATH`. |
| SSH | Connectivity from the management host to the ESXi helper account. |

## Fixed runtime directory

The current CLI uses the fixed base directory `/opt/vmctl`, defined in `bin/vmctl`. The installer environment must use the same path:

```bash
APP_DIR="/opt/vmctl"
```

The installer rejects a different `APP_DIR`. Do not relocate the runtime tree without changing the CLI and its tests as well.

## Application layout

The CLI imports `legacy_direct_esxi.py` from beside the executable, even when direct mode is disabled. Both files must come from the same release.

```text
/opt/vmctl/
├── bin/
│   ├── vmctl
│   └── legacy_direct_esxi.py
├── config/
│   └── vmctl.yaml
├── install.env
├── secrets/
│   ├── esxi.env
│   ├── vmctl_ssh_key
│   ├── vmctl_ssh_key.pub
│   ├── guest_ssh_key
│   └── guest_ssh_key.pub
├── state/
├── locks/
└── logs/
```

`state`, `locks` and `logs` hold runtime data. The CLI creates and updates state, locks and the audit log there.

## Runtime account and permissions

Run the CLI as a dedicated local system account with no interactive login shell. The full-stack installer uses `vmctl-runner` in group `vmctl`; those names can also be used for a manual deployment.

The runtime account must own the application directory, be able to read the configuration and secrets, and be able to write state, locks and logs.

| Path | Mode | Purpose |
| --- | --- | --- |
| `/opt/vmctl` | `0750` | Application root. |
| `bin/` | `0750` | CLI and companion module. |
| `state/`, `logs/` | `0750` | Runtime state and audit log. |
| `secrets/` | `0700` | Private credentials and keys. |
| `secrets/esxi.env` | `0600` | ESXi and `govc` credentials. |
| Private SSH keys | `0600` | Helper and guest-login identities. |
| Public SSH keys | `0644` | Public halves of the keypairs. |
| `config/vmctl.yaml` | `0640` | Runtime configuration. |
| `install.env` | `0600` | Source used by the configuration drift check. |

Do not place the guest-login private key on ESXi. Do not place the helper private key inside a guest.

## Configuration and installer environment

The CLI reads three files:

- `config/vmctl.yaml` — the active configuration.
- `secrets/esxi.env` — the SSH helper connection and `govc` credentials.
- `install.env` — the environment from which the active configuration was rendered.

The renderer is `tools/render_vmctl_config.py`. It delegates to the canonical renderer inside `bin/vmctl`; do not maintain a second configuration generator.

From the release tree at `/opt/vmctl`, render the configuration from the same environment file that the CLI will later read:

```bash
cd /opt/vmctl

cp install.env.example install.env
nano install.env

# Keep APP_DIR=/opt/vmctl and set AGENT_USER to an existing local account.
set -a
. ./install.env
set +a
python3 tools/render_vmctl_config.py > config/vmctl.yaml
```

Install the environment and configuration with the runtime account as owner:

```bash
sudo chown -R vmctl-runner:vmctl /opt/vmctl
sudo chmod 750 /opt/vmctl
sudo chmod 700 /opt/vmctl/secrets
sudo chmod 600 /opt/vmctl/install.env
sudo chmod 640 /opt/vmctl/config/vmctl.yaml
```

Replace `vmctl-runner:vmctl` with the runtime account and group of the manual installation.

The file at `/opt/vmctl/install.env` must remain the same environment used to render `config/vmctl.yaml`. The drift check compares them. If the file is missing, the CLI reports:

```text
vmctl: install env not found: /opt/vmctl/install.env
```

`vmctl create` refuses to run without this comparison; `preflight` and `doctor` report `config_drift_install_env` as failed.

The names and meanings of all configuration fields are in the [configuration reference](./configuration.md).

## SSH identities

The installation uses two keypairs:

| Keypair | Private key | Public key |
| --- | --- | --- |
| vmctl → ESXi helper | `secrets/vmctl_ssh_key` | `secrets/vmctl_ssh_key.pub`, installed for the ESXi helper account. |
| Guest login | `secrets/guest_ssh_key` | `secrets/guest_ssh_key.pub`, injected into created VMs. |

Generate the helper key as the runtime user, then install its public half in the `authorized_keys` of the ESXi helper account:

```bash
sudo -u vmctl-runner -H ssh-keygen -t rsa -b 3072 \
  -f /opt/vmctl/secrets/vmctl_ssh_key -N '' -C 'vmctl@host'
```

A guest-login keypair may be generated the same way, or supplied through `GUEST_SSH_KEY_FILE` / `--ssh-key-file`. The CLI expects a **public** key file; the matching private key must be next to it without the `.pub` suffix, readable by the runtime user and mode `0600`. The two halves must match.

The ESXi account setup and forced-command helper are part of the [bootstrap guide](../README.bootstrap.md#updating-only-the-esxi-side).

## ESXi connection secrets

The runtime reads `secrets/esxi.env` as `export NAME='value'` entries. It contains the helper account connection and the credentials used by `govc`. Keep it owned by the runtime account and mode `0600`.

The exact variables are documented in the [configuration reference](./configuration.md#secretsesxienv). Do not store these credentials in shell history or commit the file.

## Verify the installation

Run diagnostics as the runtime user, not as root or as an unrelated interactive account:

```bash
sudo -u vmctl-runner -H /opt/vmctl/bin/vmctl mode
sudo -u vmctl-runner -H /opt/vmctl/bin/vmctl preflight
sudo -u vmctl-runner -H /opt/vmctl/bin/vmctl doctor
```

`preflight` checks configuration, secrets, drift, `govc` and the helper. `doctor` adds runtime diagnostics. A failed check exits with status `2`.

For a one-step setup of the management host and ESXi side, use the [full-stack installer](../README.bootstrap.md).
