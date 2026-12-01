# vmctl CLI reference

Every command of `vmctl`, with the options it accepts and what it prints.
The commands and the options are the ones `bin/vmctl` defines; the test
suite checks this document against the parser of the program, so a command or
an option that does not exist fails the suite.

## Global options

| Option | Meaning |
| --- | --- |
| `--version` | Print the version and exit. |
| `--allow-direct-esxi` | Allow the break-glass direct ESXi backend. It has an effect only when `security.allow_direct_esxi` is also `true` in the configuration — the flag alone never enables it. |

The direct backend is a break-glass path for a broken helper, not a normal
mode. The supported backend is the forced-command helper on the ESXi host.

## The commands

| Command | What it does |
| --- | --- |
| `create` | Create a VM from a template. |
| `status` | Show the state record of one VM. |
| `list` | List the VMs of the state store, one row per VM entity. |
| `delete` | Delete a VM: unregister it and move its directory to the tombstone area. |
| `purge` | Remove the tombstone of a deleted VM for good. |
| `recover` | Reconcile the state with the ESXi inventory. |
| `reconcile` | Reconcile the datastore artifacts of a create that did not finish. |
| `preflight` | Check the configuration, the secrets and the helper. |
| `doctor` | Run the full diagnostics. |
| `mode` | Show the effective mode and the ESXi target. |
| `sync-check` | Compare the configuration with the installer environment. |

## `vmctl create`

```text
vmctl create --name <name> --template <template> [options]
```

`--name` and `--template` are required. Every other option has a default,
so a create needs only those two when the configuration carries the defaults.

| Option | Default | Meaning |
| --- | --- | --- |
| `--name` | — | The name of the new VM. It becomes a directory on the datastore and a hostname, so it is restricted to letters, digits, dots, dashes and underscores. |
| `--template` | — | The name of the template in `templates`. |
| `--hostname` | derived from `--name` | The hostname of the VM. A dotted name keeps its dots. |
| `--cpu` | `templates.<template>.defaults.cpu` | The number of virtual CPUs. |
| `--ram-mb` | `templates.<template>.defaults.ram_mb` | The memory of the VM in MiB. |
| `--disk-gb` | `templates.<template>.defaults.disk_gb`, otherwise the capacity the template declares | The size of the disk in GiB. A request below the capacity of the template disk is refused before anything is created. |
| `--network` | `esxi.default_network` | The port group of the VM. It has to be in `allowed_networks`. |
| `--datastore` | `esxi.default_datastore` | The target datastore. The template has to allow it in `allowed_datastores`. |
| `--user` | `defaults.user` | The guest user cloud-init creates in the VM. |
| `--ssh-key-file` | `defaults.ssh_key_file` | The **public** key of the guest-login keypair that is installed in the VM. The matching private key is the same path without the trailing `.pub`; it has to exist, be readable and have `0600` permissions, and the two halves have to belong together. |
| `--ip` | `dhcp` | The addressing of the VM. Only `dhcp` is supported. |
| `--gateway` | — | Not supported in this version. A create with it is refused. |
| `--dns` | — | Not supported in this version. A create with it is refused. |

An explicit flag always wins over a default. A default that is not
configured is an error that names the missing key instead of a guess.

The create waits for the cloud-init marker and for a successful login with
the injected key. A create that fails leaves exactly one state record, in
the `failed` phase, with the stage it reached.

## `vmctl status`

```text
vmctl status <name>
```

Prints the state record of the VM as JSON. It finds the tombstone of a
deleted VM as well, so it answers for a name whose VM is gone.

## `vmctl list`

```text
vmctl list [--all] [--deleted] [--pending] [--failed]
```

Prints one row per VM entity as JSON. Without a flag it lists the VMs that
are active or being deleted.

| Option | Lists |
| --- | --- |
| `--all` | Every VM entity. |
| `--deleted` | The tombstones and the purges in flight. |
| `--pending` | The creates that are in flight. |
| `--failed` | The failed creates and the purge receipts. |

## `vmctl delete`

```text
vmctl delete <name> [--force]
```

Unregisters the VM, powers it off and moves its directory to the tombstone
area. The tombstone name is `<name>-<YYYYMMDD-HHMMSS>`.

`--force` is needed for a VM that is powered on. A VM whose name is in
`protected_vms` is never deleted.

The delete is resumable: the intent and the tombstone name are persisted
before the first destructive step, so a delete that is retried after a
dropped connection continues where it stopped.

## `vmctl purge`

```text
vmctl purge <deleted-name>
```

Removes the tombstone of a deleted VM for good. The argument is the
**tombstone name**, not the name of the VM:

```bash
vmctl delete web-prod-01 --force
vmctl purge web-prod-01-20240101-120000
```

The tombstone name is in the output of the delete, and `vmctl status` of the
original name reports it as well.

## `vmctl recover`

```text
vmctl recover [--dry-run] [--apply] [--vm <name>]
```

Compares the state with the ESXi inventory and reconciles the difference.

| Option | Meaning |
| --- | --- |
| `--dry-run` | Report what would be reconciled. This is the default. |
| `--apply` | Perform the reconciliation. |
| `--vm` | Limit the recovery to one VM. |

Without `--apply` the command reports and changes nothing. The report is a
JSON document with one action per VM that was considered.

## `vmctl reconcile`

```text
vmctl reconcile [--apply] [--vm <name>]
```

Reconciles the datastore artifacts of a create that did not finish: the VM
directory, the cloned disk and the VMX are moved into the tombstone area.

| Option | Meaning |
| --- | --- |
| `--apply` | Perform the reconciliation. Without it the command only reports. |
| `--vm` | Limit the reconciliation to one VM. |

Nothing is ever deleted on the datastore — the removal of a tombstone stays
with `vmctl purge` — and an artifact whose ownership cannot be proven is
left untouched and reported for review.

## `vmctl preflight`

```text
vmctl preflight [--format text|json] [--no-color]
```

Checks the configuration, the secrets, the drift against the installer
environment, `govc` and the helper.

| Option | Meaning |
| --- | --- |
| `--format` | `text` for the human-readable report, `json` for the machine-readable one. Without it a terminal gets the report and a pipe gets the JSON. |
| `--no-color` | Never colour the report. The `NO_COLOR` environment variable does the same. |

## `vmctl doctor`

```text
vmctl doctor [--format text|json] [--no-color]
```

Runs the checks of `preflight` and adds the runtime ones: the environment of
the ESXi connection, the effective mode and the cloud-init datasource hint.

| Option | Meaning |
| --- | --- |
| `--format` | `text` for the human-readable report, `json` for the machine-readable one. Without it a terminal gets the report and a pipe gets the JSON. |
| `--no-color` | Never colour the report. The `NO_COLOR` environment variable does the same. |

The JSON is the contract of the two commands: the same schema (`ok` and
`checks`), the same values and the same exit statuses. A failed check makes
the command exit with the status `2`.

## `vmctl mode`

```text
vmctl mode
```

Prints the effective mode, the source of that decision and the ESXi target
as JSON.

## `vmctl sync-check`

```text
vmctl sync-check
```

Compares the configuration with the configuration the installer environment
renders and reports the drift as JSON. A drift makes the command exit with
the status `2`.

## Output and exit statuses

Every command prints JSON on stdout, except `preflight` and `doctor`, which
print the report or the JSON as described above.

An expected error — a refused request, a bad input, a missing file — is one
concise line on stderr and a non-zero exit status:

```text
vmctl: invalid vm name
```

| Status | Meaning |
| --- | --- |
| `0` | The command did what it was asked. |
| `1` | The command refused the request or could not do it. |
| `2` | A check failed (`preflight`, `doctor`, `sync-check`) or the inventory could not be read (`recover`). |

An error the tool does not raise deliberately still prints its traceback, so
a defect stays diagnosable.
