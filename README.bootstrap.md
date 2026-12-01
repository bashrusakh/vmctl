# vmctl bootstrap files

This package contains the bootstrap scripts of `vmctl`: the installer for the
vmctl host and the ESXi-side bootstrap that installs the helper on the ESXi
host.

The installer is the **full-stack installation**: it manages the vmctl host,
the ESXi accounts and the helper in one run. It is one deployment of `vmctl`,
not a requirement of it — `vmctl` runs against an ESXi host from any suitable
Linux host, see the [installation guide](./docs/installation.md).

The paths, the users and the wrappers of the full-stack installation
(`/opt/hermes-vmctl`, `vmctl-runner`, the `hermes` user) are examples of that
deployment.

Latest release page: https://github.com/bashrusakh/vmctl/releases/latest

Tip: use the latest release page above to avoid hardcoding a tag in docs. If you need a pinned/reproducible install, use a versioned `vX.Y.Z` archive URL.

## Files

```text
install.env.example
scripts/install-full-stack.sh
scripts/bootstrap-esxi-side.sh
scripts/lib/load-env.sh
tools/render_vmctl_config.py
```

The annotated template of the installer environment is
[`install.env.example`](./install.env.example); the keys it holds are
documented in the [configuration reference](./docs/configuration.md#installenv).

## Install

```bash
# Option A: open latest release in browser and copy the current asset URL
# https://github.com/bashrusakh/vmctl/releases/latest

# Option B: pinned install (example)
curl -L https://github.com/bashrusakh/vmctl/releases/download/v0.1.6/hermes-vmctl-v0.1.6.tar.gz -o hermes-vmctl.tar.gz
tar -xzf hermes-vmctl.tar.gz
cd hermes-vmctl

cp install.env.example install.env
nano install.env
sudo scripts/install-full-stack.sh --env ./install.env

# The tool reads the installer environment from /opt/hermes-vmctl/install.env.
# The installer reads it through --env and does not copy it, so it has to be
# placed where the tool looks for it, readable by the runtime user.
sudo install -m 600 -o vmctl-runner -g vmctl install.env /opt/hermes-vmctl/install.env
```

Dry run:

```bash
sudo scripts/install-full-stack.sh --env ./install.env --dry-run
```

### The installer environment

The installer reads the installer environment through its `--env` option and
**does not copy it**. The tool reads it from `<APP_DIR>/install.env` — in
the full-stack installation `/opt/hermes-vmctl/install.env` — so the file
has to be placed there, and it has to be **readable by the runtime user**:
it belongs to the runtime user, and its mode is `0600`.

```bash
sudo install -m 600 -o vmctl-runner -g vmctl install.env /opt/hermes-vmctl/install.env
```

The file at that path has to be the same environment the installer ran
with: the drift check renders the expected configuration from it and
compares it field by field with the configuration the installer wrote.

When the file is not there, the tool cannot compare the configuration with
the installer environment and says so:

```text
vmctl: install env not found: /opt/hermes-vmctl/install.env
```

`vmctl create` refuses to run with that message, and `vmctl preflight` and
`vmctl doctor` report the check `config_drift_install_env` as failed.

The installer creates:

On the vmctl host (the example of the full-stack installation):

```text
vmctl-runner                       the runtime user of vmctl
/opt/hermes-vmctl                  the application directory
sudoers rule for the agent user
govc runtime env
vmctl.yaml
```

On ESXi:

```text
vmctl-api                          the account govc authenticates with
vmctl-ssh                          the account the helper calls use
VMCTL_API role
restricted authorized_keys
forced-command helper
```

The SSH helper is multi-datastore aware and accepts datastore as an explicit checked argument.

### The two keypairs

The installation holds two keypairs, and they are never mixed up:

```text
secrets/vmctl_ssh_key        the private half of the vmctl -> ESXi helper keypair
secrets/vmctl_ssh_key.pub    its public half: the one installed in the
                             authorized_keys of the ESXi helper account
secrets/guest_ssh_key        the private half of the guest-login keypair
secrets/guest_ssh_key.pub    its public half: the one installed in the
                             authorized_keys of the guest user
```

- The **vmctl → ESXi helper keypair** is the identity of the vmctl runtime on
  the ESXi host. The private half is available to the vmctl runtime and signs
  every helper call; the public half is authorised for the ESXi helper
  account (`vmctl-ssh` in the full-stack installation). It must never reach a
  guest.
- The **guest-login keypair** is the login of the operator in the VM that is
  created. The public half is supplied to `vmctl create --ssh-key-file` (or
  through `defaults.ssh_key_file`) and installed in the guest; the matching
  private half stays with the operator and is used for the SSH access to the
  guest and for the readiness check of the create. It must never reach the
  ESXi host.

The installer generates the guest-login keypair only when `install.env` does
not name one with `GUEST_SSH_KEY_FILE`. It never rotates a valid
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

The two keypairs are described in full in the
[installation guide](./docs/installation.md#the-two-keypairs).

## Upgrading an existing installation

An installation that was made with an earlier release **has to run the
installer again** after the upgrade.

The generated configuration of this release has a `defaults` block — the
per-template create defaults and the global guest user and key source — and
the configuration of an earlier release does not have that block. The drift
check compares the live configuration with the rendered expectation field by
field, and a field that is **absent** from the live configuration counts as a
mismatch. So the configuration of an earlier release is reported as drift,
and `vmctl create` refuses to run:

```text
vmctl: install.env drift detected: defaults.user cfg=None env='vmctl'; defaults.ssh_key_file cfg=None env='/opt/hermes-vmctl/secrets/guest_ssh_key.pub'
```

The remedy is to re-run the installer with the same installer environment.
It re-renders the configuration, and the renderer fills in the values of the
fields the environment does not name — `GUEST_USER` and
`GUEST_SSH_KEY_FILE` — so the configuration and the environment agree
again:

```bash
sudo scripts/install-full-stack.sh --env ./install.env
```

The installer environment at `<APP_DIR>/install.env` has to be the same
environment the installer ran with, because that is the file the drift check
compares against — see
[The installer environment](#the-installer-environment).

The check itself stays strict. It was made strict on purpose (issue #28),
and that strictness is what reports a configuration that was edited by hand
or that was written by an earlier release.

## Updating the ESXi side of an existing installation

The helper on the ESXi host changed substantially:

- `probe-vm <datastore> <vm>` is a new **read-only** command. It reports
  whether the VM directory, the VMX and the disks are there, whether the VM is
  registered and whether the host reports it as powered on. `vmctl recover`
  needs it to continue a delete that was interrupted.
- `mkdir-vm` is **exclusive** now: it refuses to adopt a directory that
  already exists and reports the path it found. A create that has to retry
  fails with `vm dir already exists: <path> (not created by this run; remove
  or reconcile it before retrying)` instead of taking over a directory it
  cannot prove it owns. `vmctl reconcile` moves the artifacts of an
  interrupted create into the tombstone area.
- `soft-delete` and `purge` are **idempotent**: a delete or a purge that is
  retried after a dropped connection reports `status=already-moved` or
  `status=already-purged` instead of failing.

**An ESXi host that still runs the helper of an earlier release does not have
them.** Re-run the ESXi-side bootstrap on that host before using this release
against it:

```bash
# the simplest way: the installer re-copies the script and re-runs it
sudo scripts/install-full-stack.sh --env ./install.env
```

To run only the ESXi-side part, copy `scripts/bootstrap-esxi-side.sh` to the
ESXi host and run it there as root, with the environment the installer used
(`API_USER`, `API_PASS`, `SSH_USER`, `SSH_PASS`, `SSH_PUBKEY`, `HERMES_IP`,
`DATASTORES`, `DEFAULT_DATASTORE`, `SSH_ROLE`, `INSTALL_HELPER`):

```bash
# on the ESXi host, as root
set -a; . /path/to/your/private/env/file; set +a
sh /path/to/bootstrap-esxi-side.sh
```

The script expects the environment in a file of its own, the way the installer
passes it: the credentials of the bootstrap must not be readable by every
local user of the ESXi host.

## Networking/MAC policy

- MAC addresses are generated by ESXi (`ethernet0.addressType = "generated"`).
- Static MAC pool is deprecated and not used in v1 create/delete/purge flows.

## Agent skill (post-install)

For agent automation after install, use the
[operator skill](./skills/devops/vmctl-ops/SKILL.md). It defines the exact
post-install gate (`mode`/`preflight`/`doctor`), the smoke create-test, the
cleanup and the recovery flow. Every command of the procedure runs in the
installer-managed `vmctl-runner` context, and the gate reads the JSON of
`preflight` and `doctor`, because it runs them through a pipe.

## Known limitations

- No vCenter support is required or used.
- Standalone ESXi 7 Enterprise is the supported target for v0.1.0-rc1.
- Create-flow supports powered-off VM templates already stored on datastore.
- OVF/OVA import is not supported in create-flow.
- Snapshot-chain templates are not supported.
- Static IP provisioning is disabled/forbidden in v1.
- MAC addresses are generated by ESXi.
- Production backend is ESXi forced-command helper.
- Direct ESXi backend is break-glass/legacy only and disabled by default.
- Non-root SSH behavior on ESXi may require re-bootstrap after ESXi reboot depending on access.conf persistence.
