# Troubleshooting vmctl

What to do when a command refuses what it was asked. The messages below are
the ones `bin/vmctl` prints.

## The command refused

An expected error is one line on stderr with a non-zero exit status:

```text
vmctl: invalid vm name
```

Read the message: it names the value that was refused.

| Message | Cause | What to do |
| --- | --- | --- |
| `vmctl: invalid vm name` | The name has a character that is not allowed, or it is a path fragment. | Use letters, digits, dots, dashes and underscores. A name may not contain `..`. |
| `vmctl: template not found: <name>` | The template is not in `templates` of the configuration. | Use the name of a template of the installation, or add it to `VMCTL_TEMPLATES_JSON`. |
| `vmctl: unknown datastore: <name>` | The datastore is not in `datastores` of the configuration. | Use the name of a datastore of the installation, or add it to `DATASTORES`. |
| `vmctl: network not allowed: <name>` | The port group is not in `allowed_networks`. | Use a port group of `ALLOWED_NETWORKS`. |
| `vmctl: template placement denied: <name> not in allowed_datastores` | The template may not be placed on that datastore. | Use a datastore of `allowed_datastores` of the template, or widen the list. |
| `vmctl: cpu above limit` (and the same for `ram`, `disk`) | The request is above the limits of the installation. | Lower the request or raise the limit in `install.env`. |
| `vmctl: max_vms_total reached: <n>/<max>` | The installation holds as many VMs as it may. | Delete a VM, or raise `MAX_VMS_TOTAL`. |
| `vmctl: protected VM cannot be deleted` | The name is in `protected_vms`. | These names are never deleted. |
| `vmctl: static IP is not supported in v1. Use --ip dhcp and omit --gateway/--dns` | The request asked for a static address. | Use `--ip dhcp` and leave the gateway and the DNS out. |
| `vmctl: ssh key pair mismatch: <public> does not match its private key` | The public key and the private key are not a pair. | Point `--ssh-key-file` at the public key of the keypair whose private key is next to it. |
| `vmctl: vm state already exists in zone=<zone> for name=<name>` | A VM of that name exists. A deleted VM does not hold its name, so this means a live one does. | Delete the VM, or use another name. |
| `vmctl: VM powered on, use --force` | The VM is running. | Stop the VM, or delete it with `--force`. |
| `vmctl: vm not deletable in phase <phase>` | The VM is being created, or its create failed. | Reconcile the leftovers with `vmctl reconcile` instead of deleting it. |

## The configuration and the installer environment drift apart

```text
vmctl: install.env drift detected: <what differs>. Run: sudo scripts/install-full-stack.sh --env /opt/hermes-vmctl/install.env
```

The configuration and the installer environment are two views of the same
installation, and `vmctl` refuses to run when they disagree. Change them
together: edit `install.env`, then run the installer again with it. The
remediation is in the message.

`vmctl sync-check` reports the drift without changing anything, and
`vmctl preflight` and `vmctl doctor` report it as a check.

## The helper does not answer

The check `esxi_helper_preflight` (in `preflight`) or `helper_preflight_strict`
(in `doctor`) failed. The helper is the forced-command program on the ESXi
host; the call goes over SSH as the helper account.

| Cause | What to do |
| --- | --- |
| The helper of an earlier release is still installed. It does not have `probe-vm`, an exclusive `mkdir-vm` and the idempotent `soft-delete` and `purge`. | Run the ESXi-side bootstrap again — see the [bootstrap guide](../README.bootstrap.md#updating-the-esxi-side-of-an-existing-installation). |
| The public half of the vmctl → ESXi helper keypair is not the one in the `authorized_keys` of the helper account. | Install it, or point `ESXI_SSH_KEY` at the private key that belongs to it. |
| The helper account was locked, or its password changed. | Synchronise the account on the ESXi host and check the credentials. |
| The `from=` restriction of the `authorized_keys` names another address. | Set `HERMES_IP` to the address of the vmctl host and run the bootstrap again. |

## The guest never becomes ready

A create that times out waiting for the guest fails with the stage it
reached in the record. The stages are listed in the
[operations reference](./operations.md#the-stages-of-a-create).

| Stage | Meaning |
| --- | --- |
| `ip_detected` | The VM has an address, but cloud-init did not report that it is ready. |
| `cloudinit_done` | cloud-init is ready, but the login with the injected key failed. |

The `cloudinit_vmware_datasource_hint` check of `vmctl doctor` names the
cause of the first case: the template has to enable the VMware datasource,
otherwise cloud-init never runs. The second case is usually a keypair that
does not match: the private key next to the public key has to be the one
that belongs to it, and it has to have `0600` permissions.

## A create left artifacts behind

A create that fails after the VM directory was created leaves the directory,
the cloned disk and the VMX on the datastore. The next create of the same
name refuses with `vm dir already exists`, because it cannot prove that the
directory belongs to it.

Reconcile the leftovers:

```bash
vmctl reconcile          # report what it would do
vmctl reconcile --apply  # move the artifacts into the tombstone area
```

Nothing is deleted on the datastore by the reconciliation — the removal of a
tombstone stays with `vmctl purge`. An artifact whose ownership cannot be
proven is left untouched and reported as `manual_review`.

## A delete or a purge was interrupted

A delete that was interrupted leaves the record of the VM in the `deleting`
phase; a retry of the delete continues it. A purge that was interrupted
leaves the tombstone in the `purging` phase; a retry of the purge continues
it.

```bash
vmctl recover --dry-run   # report what would be reconciled
vmctl recover --apply     # perform the reconciliation
```

## The state and the ESXi host disagree

`vmctl recover` reconciles the two. It restores a state record for a VM that
exists on the host and was managed by `vmctl`, and it continues a delete
that was interrupted.

A VM that `vmctl recover` reports as `manual_review` is one that has to be
looked at by an operator. The `reason` says why: the name is not a safe
path leaf, the markers are incomplete, the owner does not match, the name
does not match its markers, or the entity was deleted or purged.

## The program does not start

| Message | What to do |
| --- | --- |
| `vmctl: Python 3.15 or newer is required, but this interpreter is <version>` | The interpreter is older than the baseline. Install a newer one and make it the `python3` of the runtime user. |
| `vmctl: config not found: <path>` | The configuration is not where the program expects it. |
| `vmctl: secrets file not found: <path>` | The secrets are not where the program expects them, or the runtime user cannot read them. |
| `vmctl: config is not valid YAML: <path>` | The configuration is broken. The message carries the error of the parser. |

## The health gate of the operator skill

The [operator skill](../skills/devops/vmctl-ops/SKILL.md) runs a health
gate before it touches anything. The gate fails when the configuration, the
secrets, `govc` or the helper is not usable — the same checks as
`vmctl preflight` and `vmctl doctor`. Fix what the gate names and run it
again; the skill stops on a red gate on purpose.
