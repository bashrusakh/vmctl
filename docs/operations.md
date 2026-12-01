# vmctl operations

The lifecycle of a VM, the state it is kept in and the commands that drive
it. The syntax of the commands is in the [CLI reference](./cli.md); the
files they read are in the [configuration reference](./configuration.md).

## The lifecycle

```text
create ──▶ active ──▶ deleting ──▶ deleted ──▶ purging ──▶ purged
   │                      ▲
   └──▶ failed            └── a resumed delete
```

A create that fails leaves one record in the `failed` phase. A delete that
is interrupted leaves one record in the `deleting` phase, and a retry
continues it.

## The phases

Every state record carries the phase of the VM in a `phase` field. A record
that was written before the field existed is read through its directory and
its status.

| Phase | Meaning |
| --- | --- |
| `creating` | The create is in flight. |
| `failed` | The create failed. The record carries the stage it reached. |
| `active` | The VM exists and runs. |
| `deleting` | The delete is in flight. The record carries the stage it reached. |
| `deleted` | The VM is a tombstone. The directory is moved, the data is still there. |
| `purging` | The purge is in flight. |
| `purged` | The tombstone is gone. The record is the receipt of the purge. |

The state is kept in four directories below `/opt/vmctl/state`: `pending`,
`active`, `deleted` and `failed`. The phase is the source of truth; the
directory is the index of it.

## The state model

A VM entity is identified by its `state_uuid`, not by its name: a deleted VM
and a later VM with the same name are two different entities.

When several records belong to one entity, the most advanced phase wins. A
current incarnation always wins over a historical one: the tombstone of an
older VM of the same name never outranks a live VM of that name.

`vmctl list` reports one row per VM entity, and `vmctl status` finds the
tombstone of a deleted VM.

## The stages of a create

A create that fails keeps the stage it reached, in the `last_stage` field of
the record and in the audit log. The stages in the order they are reached:

```text
creating → dir_created → disk_cloned → disk_resized → vmx_generated
         → guestinfo_injected → registered → powered_on → ip_detected
         → cloudinit_done → ssh_ready → ready
```

A create is `ready` when the cloud-init marker was observed and the login
with the injected key succeeded.

## The stages of a delete

A delete is a sequence of destructive steps. The stage says how far it got:
the VM is still registered, it is unregistered but its directory is still in
place, or its directory was moved to the tombstone.

```text
registered → unregistered → moved
```

The intent of the delete — the phase, the stage, the tombstone name and the
tombstone path — is persisted before the first destructive step, so a retry
after a dropped connection continues the delete instead of starting a new
one.

## The limits

The limits of the installation are in `limits` of the configuration. A
request above a limit is refused before anything is created.

The number of VMs that may exist at the same time counts **entities**, not
records: the failed record of a failed create belongs to the same entity as
the pending record it replaced and does not consume a slot of its own.

The names in `protected_vms` are never deleted.

## The diagnostics

| Command | Answers |
| --- | --- |
| `vmctl mode` | Which backend is effective, and which ESXi host is the target. |
| `vmctl preflight` | Is the configuration, the secrets, `govc` and the helper usable? |
| `vmctl doctor` | The same, plus the runtime checks: the environment of the connection, the effective mode, the cloud-init datasource hint. |
| `vmctl sync-check` | Does the configuration still match the installer environment? |

`preflight` and `doctor` print a report on a terminal and JSON when the
output is piped. The JSON is the contract: the same schema, the same values
and the same exit statuses. A failed check exits with `2`.

The check that usually fails first is `config_drift_install_env`: the
configuration and the installer environment have to be changed together. The
remediation is to run the installer again with the current environment.

## The recovery

### A create that did not finish

A create that fails after the VM directory was created leaves the directory,
the cloned disk and the VMX on the datastore. `vmctl reconcile` finds those
artifacts, decides whether they belong to the create that left them, and
relocates the ones it can prove into the tombstone area:

```bash
vmctl reconcile            # report what it would do; nothing is touched
vmctl reconcile --apply    # perform the reconciliation
vmctl reconcile --vm <name>   # limit it to one VM
```

The report is a JSON document with one action per create that was
considered: `reconcile_failed_create` (the artifacts were relocated),
`retire_failed_record` (nothing was left to clean up) or `manual_review` (an
operator has to look at it).

Nothing is ever deleted on the datastore — the removal of a tombstone stays
with `vmctl purge` — and an artifact whose ownership cannot be proven is
left untouched.

### A delete that did not finish

A delete that was interrupted leaves the record of the VM in the `deleting`
phase. `vmctl recover` continues it:

```bash
vmctl recover --dry-run    # report what would be reconciled
vmctl recover --apply      # perform the reconciliation
```

The recovery also reconciles a state record that is missing for a VM that
exists on the ESXi host, and reports a VM whose state says that it was
deleted or purged as `manual_review` instead of restoring it.

### The report of a recovery

The report is a JSON document with one action per VM that was considered.
The actions are `restore_active_from_marker` (a VM whose state was missing
was restored), `resume_delete` (an interrupted delete was continued),
`retire_failed_record`, `skip` (the VM is not managed by `vmctl`) and
`manual_review` (an operator has to look at it, with the `reason` that says
why).

A VM whose name is not a safe path leaf, whose markers are incomplete, whose
owner does not match or whose name does not match its markers is reported
as `manual_review` and left alone.

## The audit log

Every create, delete and purge is written to `/opt/vmctl/logs/audit.log`, one
JSON object per line, with the time, the operation, the VM, the entity, the
stage and the result.
