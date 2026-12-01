# Full-stack installation and ESXi bootstrap

This guide covers the optional full-stack installer. It prepares the Linux management host, provisions the ESXi accounts and installs the restricted SSH helper.

For a manual deployment without the full-stack installer, see the [generic installation guide](./docs/installation.md).

## Before you start

- A standalone VMware ESXi 7.0 Enterprise host or newer.
- A Linux management host supported by the installer (a system with `dnf` or `apt-get`).
- Root access on the Linux management host.
- An existing local Linux account for the automation agent (`AGENT_USER`).
- SSH access to the ESXi host as its bootstrap account, normally `root`.
- Network access from the management host to ESXi over SSH and the vSphere API.

The current CLI uses the fixed runtime directory `/opt/vmctl`. Keep `APP_DIR=/opt/vmctl`.

## Install

Download the latest release archive from [GitHub Releases](https://github.com/bashrusakh/vmctl/releases/latest), extract it and place the release tree at `/opt/vmctl`. The latest published v0.1.6 asset has a historical filename; the installation path is independent of that name.

```bash
curl -fL https://github.com/bashrusakh/vmctl/releases/download/v0.1.6/hermes-vmctl-v0.1.6.tar.gz \
  -o /tmp/vmctl-release.tar.gz
tar -xzf /tmp/vmctl-release.tar.gz -C /tmp

# The release archive expands into /tmp/hermes-vmctl.
sudo install -d -m 750 /opt/vmctl
sudo cp -a /tmp/hermes-vmctl/. /opt/vmctl/
cd /opt/vmctl

# Confirm the executable, companion module and renderer are present.
test -x bin/vmctl
test -f bin/legacy_direct_esxi.py
test -f tools/render_vmctl_config.py

cp install.env.example install.env
nano install.env

# Set AGENT_USER to an existing local account. Do not change APP_DIR.
sudo scripts/install-full-stack.sh --env ./install.env

# vmctl reads install.env here; the installer does not copy it.
sudo chown vmctl-runner:vmctl /opt/vmctl/install.env
sudo chmod 600 /opt/vmctl/install.env

sudo -u vmctl-runner -H /opt/vmctl/bin/vmctl preflight
sudo -u vmctl-runner -H /opt/vmctl/bin/vmctl doctor
```

For a newer release, use the matching tag and asset filename from the [Releases page](https://github.com/bashrusakh/vmctl/releases).

**Do not run the installer from a source tree outside `/opt/vmctl`.** The installer requires the real CLI and its companion module at the runtime path. It no longer creates a placeholder command when they are missing.

### Dry run

To print the installation plan without applying it:

```bash
sudo scripts/install-full-stack.sh --env ./install.env --dry-run
```

## What the installer configures

On the Linux management host, the installer:

- Installs the host packages required by the deployment and installs `govc` when it is missing.
- Creates the runtime group and user.
- Prepares the application directories and permissions.
- Generates or validates the helper and guest-login keypairs.
- Writes `secrets/esxi.env` and renders `config/vmctl.yaml` through the project renderer.
- Installs a sudoers rule that lets `AGENT_USER` run the CLI as the runtime user.
- Verifies `govc` and SSH helper access.

On ESXi, the bootstrap:

- Creates or synchronises the API account used by `govc`.
- Creates or synchronises the SSH helper account.
- Installs the role and restricted `authorized_keys` entry.
- Installs the forced-command helper.

The default runtime account and group are `vmctl-runner` and `vmctl`. The agent account is supplied by `AGENT_USER` and must already exist.

## Installer environment

`install.env` is the source used to render the configuration. The installer reads it through `--env` but **does not copy it**. The CLI independently reads it from `/opt/vmctl/install.env` and compares it with the live configuration.

Keep the same file at that path, owned by the runtime user and mode `0600`:

```bash
sudo chown vmctl-runner:vmctl /opt/vmctl/install.env
sudo chmod 600 /opt/vmctl/install.env
```

If the file is absent, the CLI reports:

```text
vmctl: install env not found: /opt/vmctl/install.env
```

`vmctl create` refuses to run when it cannot verify the configuration against the installer environment. `preflight` and `doctor` report the failed check as `config_drift_install_env`.

All installer variables are documented in the [configuration guide](./docs/configuration.md#installenv); `install.env.example` is the annotated template.

## Upgrading an existing installation

After updating the release tree, run the installer again with the same current `install.env`:

```bash
cd /opt/vmctl
sudo scripts/install-full-stack.sh --env ./install.env
sudo chown vmctl-runner:vmctl /opt/vmctl/install.env
sudo chmod 600 /opt/vmctl/install.env
```

The installer regenerates the configuration and refreshes the ESXi-side helper. Do not edit the generated configuration by hand to silence a drift report; change the installer environment and rerun the installer.

An installation created before the configuration `defaults` block was introduced may report drift. Rerunning the installer generates the missing fields.

The ESXi helper has these recovery and retry guarantees:

- `probe-vm <datastore> <vm>` is a read-only inventory and datastore probe used by recovery.
- `mkdir-vm` refuses to adopt a directory that already exists.
- `soft-delete` and `purge` are idempotent, so retries after a dropped connection report when the operation has already completed.

A host running an earlier helper must be bootstrapped again before the updated CLI uses these operations. Running the full-stack installer updates both sides.

### Updating only the ESXi side

Use this when the Linux management host is already current and only the ESXi helper needs to be refreshed. Copy `scripts/bootstrap-esxi-side.sh` to the ESXi host and run it as root with the private bootstrap environment used by the installer:

```sh
set -a
. /path/to/private-bootstrap.env
set +a
sh /path/to/bootstrap-esxi-side.sh
```

The environment must contain the values required by the bootstrap, including the API and helper account credentials, the helper public key, the management-host source address (`VMCTL_HOST_IP`), datastore allowlist, default datastore, role and helper-install setting. Keep this file private; it contains credentials.

The full-stack installer creates a private temporary directory on ESXi, transfers the bootstrap script and environment there, runs them, and removes that temporary directory.

## Migrating to /opt/vmctl

Earlier versions used `/opt/hermes-vmctl`. The current CLI uses `/opt/vmctl` and the old installer variable names are no longer accepted.

Stop any agent or automation that may run `vmctl`, then move the complete application directory so that its state, logs, configuration and keypairs stay together:

```bash
sudo mv /opt/hermes-vmctl /opt/vmctl
sudo sed -i \
  -e 's|^APP_DIR=.*|APP_DIR="/opt/vmctl"|' \
  -e 's|^HERMES_USER=|AGENT_USER=|' \
  -e 's|^HERMES_IP=|VMCTL_HOST_IP=|' \
  -e 's|/opt/hermes-vmctl|/opt/vmctl|g' \
  /opt/vmctl/install.env

# Regenerate configuration and install the current helper and sudoers rule.
cd /opt/vmctl
sudo scripts/install-full-stack.sh --env ./install.env

# Remove the obsolete sudoers entry after the new one has been installed.
sudo rm -f /etc/sudoers.d/hermes-vmctl
sudo chown vmctl-runner:vmctl /opt/vmctl/install.env
sudo chmod 600 /opt/vmctl/install.env
```

The migration preserves VM state and both SSH keypairs because the entire application directory is moved. Review `GUEST_SSH_KEY_FILE` in `install.env` if it points to a custom path inside the old directory; the replacement above updates references containing the old base path.

The existing ESXi VM ownership marker used by older releases is still recognised for recovery. New VMs are tagged with the `vmctl` owner marker.

## Keypairs and secrets

The installation uses two independent SSH keypairs:

| Keypair | Used for | Must not be used for |
| --- | --- | --- |
| `vmctl_ssh_key` | vmctl authenticating to the ESXi forced-command helper. | Guest login. |
| `guest_ssh_key` | Guest access and the create readiness check. | ESXi helper access. |

The helper private key stays on the Linux management host; its public half is authorised for the ESXi helper account. The guest public key is injected into created VMs; its matching private key remains available to the runtime for the readiness check.

When `GUEST_SSH_KEY_FILE` is empty, the installer generates a guest-login keypair. A valid guest-login keypair is not rotated because its public half may already be installed in existing VMs.

An ed25519 helper key is replaced on each installer run because ESXi hosts in FIPS mode reject ed25519 keys. The bootstrap appends the new public key and does not remove older entries from `authorized_keys`. A helper key of another supported type is retained; a missing or mismatched public half is rebuilt from its private half.

For the complete runtime layout and permissions, see [installation](./docs/installation.md#runtime-account-and-permissions).

## Operational boundaries

- Templates must already exist on an allowed datastore and be powered off.
- OVF/OVA import is not part of the create flow.
- Snapshot-chain templates are not supported.
- Static IP provisioning is not supported; use DHCP.
- ESXi assigns generated MAC addresses to new VMs.
- The forced-command helper is the supported backend. Direct ESXi mode remains a break-glass path and is disabled by default.

See the [CLI reference](./docs/cli.md), [operations guide](./docs/operations.md) and [troubleshooting guide](./docs/troubleshooting.md) for day-to-day use.
