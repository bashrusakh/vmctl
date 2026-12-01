---
name: vmctl-ops
description: Use when vmctl is already installed and the agent must immediately run safe post-install checks and first lifecycle actions without guessing.
version: 1.1.0
author: Leonid + Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [vmctl, esxi, post-install, validation, operations]
    related_skills: [esxi-standalone-vmctl-delivery]
    required_commands: [vmctl]
    required_paths:
      - /opt/hermes-vmctl/config/vmctl.yaml
      - /opt/hermes-vmctl/state
      - /opt/hermes-vmctl/state/deleted
    credential_expectations:
      - ESXi/helper credentials are preconfigured by the installer.
      - vmctl runtime secrets are available to the execution user.
    minimum_permissions:
      - vmctl mode/preflight/doctor/list for diagnostics
      - vmctl create/status for test VM lifecycle validation
      - vmctl delete/purge/recover for state cleanup/reconciliation
---

# vmctl Post-Install Operations

## Scope

What the agent does **after `vmctl` is installed**: verify that it is
operational, run one safe lifecycle cycle, clean the test artifacts up and
report the result.

**In scope:** the health gate, a smoke create/status cycle, the cleanup of
the test VM, and the check for residual state.

**Out of scope:** installing `vmctl`, managing the accounts or roles of the
ESXi host, and provisioning VMs whose names are not test names.

If `vmctl` is not installed, **stop** and point the operator at
<https://github.com/bashrusakh/vmctl/releases/latest>.

## Safety constraints

- **Use test names only**, of the form `vmctl-test-<purpose>`.
- **`vmctl delete --force` destroys a VM.** It is only allowed for the test
  VM of this procedure, and only after its name was checked against the
  `vmctl-test-` prefix.
- **`vmctl purge` removes the tombstone for good.** The data is gone
  afterwards, and the tombstone name is not the name of the VM.
- **`vmctl recover --apply` and `vmctl reconcile --apply` change the state
  of the installation.** Run them only when the residual-state check asks
  for it, and report what they did.
- **Stop on a red health gate.** A create would fail for the same reason.

## Execution context

Every command of this procedure runs **in the runtime context of the
installation**, as the runtime user:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl <subcommand>
```

`vmctl-runner` and `/opt/hermes-vmctl` are the names of the **full-stack
installation** — an example of one deployment. Replace them with the runtime
user and the application directory of the installation in front of you; the
rules below do not change.

The runtime context is part of the command, not a detail: it decides which
user owns the state, which secrets are readable and which identity reaches
the ESXi host. A command run as the interactive user writes to another state
and signs with another identity.

The plain `vmctl` form is an acceptable alternative **only when it is
verified** to resolve to a wrapper that already runs as the runtime user.
Verify it once, before the first command that changes state:

```bash
command -v vmctl
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl mode
```

**Prerequisites:** `vmctl` is installed and its configuration, secrets and
state are deployed; the ESXi/helper credentials are configured; the runtime
user can read them.

## The procedure

Five steps, in this order. Stop at the first one that fails.

### 1. Health gate

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl mode
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl preflight
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl doctor
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl list --all
```

`preflight` and `doctor` print a report on a terminal and the JSON when the
output is piped. The gate reads the JSON, because it runs them through a
pipe:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl preflight | cat
```

`--format json` forces the JSON and `--format text` forces the report,
whatever the stream is; `--no-color` switches the colour off. The JSON is
the contract of the two commands: `ok` is the overall result and `checks`
carries the checks with their `name`, their `ok` and their `details`. A
failed strict check makes the command exit with the status `2`.

**Stop the procedure** when:

- `preflight` or `doctor` is red. Report the failing check and its details.
- `list --all` shows a `creating` or a `failed` record of an earlier run.
  That is residual state — go to step 5.

### 2. Smoke test

Create one test VM. The defaults of the configuration supply the CPU, the
memory, the disk size, the guest user and the guest-login key, so the
command needs only a name and a template:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl create \
  --name vmctl-test-smoke-<timestamp> \
  --template <template>
```

The template has to be one the configuration of the installation knows. If
the configuration carries no defaults — an installation of an earlier
release — every value has to be given explicitly instead, and a keypair of
its own has to be readable by the runtime user, with its private half at
`0600`:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl create \
  --name vmctl-test-smoke-<timestamp> \
  --template <template> \
  --cpu 2 \
  --ram-mb 4096 \
  --disk-gb 40 \
  --user vmctl \
  --ssh-key-file /path/to/readable/by/vmctl-runner/test_key.pub
```

### 3. Status

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl status vmctl-test-smoke-<timestamp>
```

The create succeeded when the record reports the status `ready` and the phase
`active`, and it reports an IPv4 address, and the command reported no error.

### 4. Cleanup

Delete the test VM and purge its tombstone. **Skip this step only when the
operator asked to keep the test VM.**

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl delete vmctl-test-smoke-<timestamp> --force
```

`purge` takes the **tombstone name**, not the name of the VM. `vmctl status`
of the original name reports it:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl status vmctl-test-smoke-<timestamp> | python3 -c 'import json,sys; print(json.load(sys.stdin)["deleted_name"])'
```

Pass that name to the purge:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl purge <deleted_name>
```

### 5. Residual-state check

The installation has to be clean when the procedure ends:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl list --all
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl reconcile
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl recover --dry-run
```

`reconcile` reports the datastore artifacts of a create that did not finish
and touches nothing without `--apply`. `recover --dry-run` reports the
difference between the state and the ESXi inventory and touches nothing
without `--apply`.

**When the report is not empty**, reconcile it — and only then:

```bash
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl reconcile --apply
sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl recover --apply
```

Both are safe to repeat: an artifact that was already relocated is not moved
twice, and a delete that already converged is not continued twice. Then run
the delete and the purge again, in the same runtime context, for the VM the
report named.

An action of `manual_review` is **not** resolved by the recovery: an
operator has to look at it. Report it with the `reason` the report gives.

## The report

Report these facts, in this order, and nothing else:

```text
health gate:  preflight <pass|fail>, doctor <pass|fail>
create:       <pass|fail> (<vm name>)
cleanup:      deleted <yes|no>, purged <yes|no>  (or: kept, as asked)
residual:     <none | the actions of reconcile and recover>
```

Name the failing check, the failing action or the reason of a
`manual_review` — a report that says "failed" without naming what failed
is not a report.
