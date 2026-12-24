# Changelog

## Unreleased

## v0.1.7 - 2026-12-25

### Added
- Every VM created from a template is tuned for its disk once, at creation: `render_userdata()`
  carries the zram/zswap-off tuning script in `write_files`, runs it before the
  `guestinfo.vmctl.cloudinit_status=ready` marker, and starts the zram unit with a daemon-reload
  instead of a reboot - `zswap` is off by default on the AlmaLinux 10 kernel, so the tuning is live
  without one.
- A test suite for the repository, with the files that run it:
  - `tests/` holds the pytest suite. It needs no ESXi host, no credentials and no network access: the ESXi helper and govc are replaced by fakes that record the calls they received. The tests that need a live host are marked `integration` and are skipped unless `VMCTL_RUN_INTEGRATION=1` is set.
  - `pytest.ini` points pytest at `tests/` and declares the `integration` marker.
  - `requirements-dev.txt` pins the test dependencies: `pytest==9.1.0` and `PyYAML==6.0.4`. The pins cover the whole Python range the suite runs on, from 3.15 to 3.15.2: PyYAML 6.0.4 ships a wheel for every interpreter of that range, so the install never has to build it from the source.
  - `.github/workflows/tests.yml` runs the suite on every supported interpreter, from 3.15 to 3.15.2, and a second time under busybox ash - the shell the ESXi helper runs under on the host - so the ESXi-faithful conformance check of the helper is never silently skipped.
- Two documentation guards, so the documentation cannot drift away from the code silently:
  - `tests/test_docs_links.py` checks that every relative Markdown link of the repository resolves to a file and a heading that exist.
  - `tests/test_docs_commands.py` checks that every `vmctl <subcommand>` the documentation names is a command of the CLI, and that every option it names for a command is an option of that command. The names are derived from the parser of `bin/vmctl` itself, through `tests/vmctl_parser.py`, so the guard follows every change of the CLI instead of comparing the documentation with a second, hand-written list.

### Changed
- The documentation is restructured around one canonical location per topic, and the README is the entry point that maps them:
  - `README.md` is the entry point: what the tool does, its standalone execution model, the requirements, a quick start and the documentation map.
  - `docs/installation.md` is the generic setup of `vmctl` on any Linux host - the layout, the runtime identity, the permissions and the secret locations - and it is separate from the optional full-stack installer.
  - `docs/cli.md` is the CLI reference: every command, every option, the output shapes and the exit statuses.
  - `docs/configuration.md` is the configuration reference: the configuration file, the secrets file and the installer environment.
  - `docs/operations.md` is the operations reference: the VM lifecycle, the phases, the limits, the diagnostics and the recovery.
  - `docs/troubleshooting.md` is the troubleshooting guide: what to do when a command refuses what it was asked.
  - `docs/development.md` is the developer guide: the repository, the dependencies, the tests and the release.
- `skills/devops/vmctl-ops/SKILL.md` is now a short, unambiguous operational playbook: the scope and the safety constraints, the one canonical execution context with its prerequisites, one ordered procedure - the health gate, the smoke test, the status check, the cleanup and the residual-state check - the recovery for the case where it is needed, and the report format. The duplicated health-gate block and the checklist that repeated the success conditions of the procedure are gone; the destructive-action warnings and the required preconditions stay.
- `skills/devops/vmctl-ops/README.md` is now a brief publication and installation page: it links to `SKILL.md` for the execution contract instead of repeating the safety model, the workflow, the prerequisites and the execution context.
- The tombstone lookup of the skill is a short, directly usable command now - `vmctl status <name>` reports the tombstone of a deleted VM - instead of an embedded script that searched the state directory itself.
- `AGENTS.md` and `CONTRIBUTING.md` no longer carry the generated placeholders: they state the actual repository structure, the dependencies and the test and release commands, and the `AGENTS.md` placeholder that said the testing expectations were "Not found in repository" is gone.
- The documentation presents vmctl as an independent ESXi management tool. The management host and agent account are deployment choices, not product requirements.
- The two keypairs of the tool are now documented separately: the vmctl -> ESXi helper keypair, whose private half is available to the vmctl runtime and whose public half is authorised for the ESXi helper account, and the guest-login keypair, whose public half is supplied to `vmctl create --ssh-key-file` and installed in the guest while the matching private half stays with the operator and is used for the SSH access to the guest and for the readiness check of the create.
- `skills/devops/vmctl-ops/SKILL.md` uses one canonical invocation for the whole procedure - the installer-managed `vmctl-runner` context - for the lifecycle commands (`create`, `status`, `delete`, `purge`, `recover` and the tombstone lookup) as well as for the health gate. The plain `vmctl` form is an explicit alternative now, and it is only acceptable when it is verified to resolve to a wrapper that executes as `vmctl-runner`. The skill also states that the health gate reads the JSON of `preflight` and `doctor`, because it runs them through a pipe.
- `skills/devops/vmctl-ops/README.md` points at `v0.1.6` - the latest published release and the one the repository README and the bootstrap guide point at - in its release-tag example, instead of `v0.1.4`. The compatibility boundary of that release is documented: its skill runs the health gate in the runner context, while the lifecycle phases still use a bare `vmctl`.
- Removed `docs/BUGFIX_LIST_TEST_PHASE.md`, a one-off integration log tied to an earlier test environment. Its observations were historical rather than current operator guidance; release history remains in this changelog.
- The installation guide states that an existing deployment has to run the ESXi-side bootstrap again: the helper on the ESXi host gained the read-only `probe-vm` command, an exclusive `mkdir-vm` and idempotent `soft-delete`/`purge`, and a host that still runs the helper of an earlier release does not have them.
- The README documents the concise create path (`vmctl create --name <name> --template <template>` with the defaults of the configuration) next to the explicit example, the output format of `preflight` and `doctor` (a report on a terminal, JSON when piped, `--format text|json` and `--no-color` to force either) and the one-line error format of the tool (`vmctl: <message>` on stderr with a non-zero exit status).
- The runtime base directory is now `/opt/vmctl`. The CLI, configuration renderer, sample configuration and installer agree on this fixed path; the installer rejects a different `APP_DIR`.
- The full-stack installer now uses the generic `AGENT_USER` and `VMCTL_HOST_IP` environment variables. The former Hermes-specific variable names are no longer accepted; the bootstrap guide includes the migration steps for an existing `install.env`.
- The installer no longer creates a placeholder executable when the real CLI is missing. It verifies `bin/vmctl`, its companion module and the configuration renderer before changing the host.
- New VMs are written with the `vmctl` owner marker. Recovery still recognises the former `hermes` marker when reading VMs created by earlier releases, so an upgrade does not orphan their ownership metadata.
- The example protected-VM list no longer contains the Hermes-specific VM name. Other sample infrastructure names remain protected; operators should adjust `PROTECTED_VMS` to match their own environment.
- The protocol note of the program now states the deviation of the output convention of the helper: "success is exit 0 with exactly one line on stdout" holds for `preflight`, `probe-vm`, `soft-delete` and `purge` and for every argument-validation failure, but not for `mkdir-vm`, which prints nothing, nor for `clone-disk` and `expand-disk`, which print the output of the tool. The client does not depend on the deviation: it requires a `status=` line only from `soft-delete` and `purge`, and exactly `OK` from `preflight`.
- The ESXi-side bootstrap now states its deviation from POSIX in the script itself: it uses `local`, which is not in POSIX, in its functions. Busybox ash - the shell `/bin/sh` of the ESXi host - supports it, and the script has used it since it was written, so it is left as it is; the forced-command helper it installs, which runs on every operation of the tool, stays POSIX-clean.

### Fixed
- An existing installation now has a documented upgrade path. The generated configuration gained a `defaults` block - the per-template create defaults and the global guest user and key source - and the drift check compares the live configuration with the rendered expectation field by field, so a field that is absent from the configuration of an earlier release counts as a mismatch. Such an installation was reported as drift and `vmctl create` refused to run:
  ```
  vmctl: install.env drift detected: defaults.user cfg=None env='vmctl'; defaults.ssh_key_file cfg=None env='/opt/hermes-vmctl/secrets/guest_ssh_key.pub'
  ```
  - The remedy is documented in the README and in the bootstrap guide: an existing installation has to run the installer again after the upgrade. The installer re-renders the configuration, and the renderer fills in the values of the fields the environment does not name (`GUEST_USER` and `GUEST_SSH_KEY_FILE`).
  - The drift check itself stays strict. The strict comparison is what issue #28 asked for, and it is what reports a configuration that was edited by hand or written by an earlier release.
- The documentation now states where the installer environment has to be and who has to be able to read it. `bin/vmctl` reads it from `<APP_DIR>/install.env`, the runtime user has to be able to read that file, and the installer reads the environment through its `--env` option and does not copy it. The bootstrap guide and the installation guide name the path, the mode, the command that places the file there, and what the tool reports when it is not there: `vmctl: install env not found: <path>`, and the check `config_drift_install_env` reported as failed by `preflight` and `doctor`.
- The claim that the installer never rotates a valid keypair is now true of the documentation. An ed25519 vmctl -> ESXi helper key is replaced on every installer run, because an ESXi host in FIPS mode rejects ed25519 keys; the README and the installation guide state the rotation, its reason and its consequence - the old public half stays in the authorized_keys of the ESXi host, because the bootstrap only appends to that file and never removes an entry.
- The integration and test log now states the dependency check of the installer as it runs: as the runtime user, not as root. The check is `sudo -u "$VMCTL_USER" python3 -c 'import yaml'`, because a dependency that only root can import is of no use to the runtime that starts the tool.
- The installer now validates the guest-login keypair of the VMs that are created the way it validates the vmctl -> ESXi helper keypair: a private key that cannot be read is replaced, a missing public half is rebuilt from the private key, and a public half that does not belong to the private key is corrected from it.
  - The defect it fixes: a deleted `guest_ssh_key.pub` made the `chmod` of the missing file fail and aborted the installer, so an installation could neither be completed nor repeated.
  - A valid guest keypair is never rotated: the public half of it is already installed in the authorized_keys of the guests that were created from it.
  - The two keypairs stay two keypairs: the guest-login keypair is never mixed up with the vmctl -> ESXi helper keypair, and the validation of one does not touch the other.
- The installer now validates the vmctl -> ESXi helper keypair instead of accepting every existing key: a private key that cannot be read is replaced, a missing public half is rebuilt from the private key, and a public half that does not belong to the private key is corrected from it before the ESXi bootstrap.
  - A helper keypair of a type the ESXi host accepts is never rotated: the identity of the runner is already installed in the authorized_keys of the ESXi host, and a new identity would have to be installed there again. The guest-login keypair of the VMs that are created stays a keypair of its own and is never mixed up with the helper keypair.
  - An ed25519 helper key is the one exception, and the rotation is deliberate: it is replaced on every installer run, because an ESXi host in FIPS mode rejects ed25519 keys. The old public half stays in the authorized_keys of the ESXi host, because the bootstrap only appends to that file and never removes an entry.
  - The installer now stops when the helper access of the runtime user fails, instead of printing `DONE` while the identity of the runner on the ESXi host is broken.
- The installer now installs the dependency of the tool so that the runtime user can import it: the dependency used to be installed with `pip install --user` as root, which put it into the user site of root, and that site is not on the import path of the runtime user that runs the tool.
  - The package of the distribution is tried first (`python3-pyyaml` and `python3-yaml`), because it installs into the site-packages of the system interpreter, which every user shares, and because it works on a system whose Python is externally managed (PEP 668) where a plain `pip install` is refused. `pip install --break-system-packages` is the fallback, and the user site of the runtime user the last one.
  - Every strategy is checked with the interpreter of the runtime user, as the runtime user; the installation stays idempotent, and a dependency that is already importable is not installed again.
- The Python baseline of the tool is now the latest stable release of Python: the README advertised Python 3.8+, and the version the syntax of the program needs is 3.10, but the project targets the current stable release, which is 3.15.2.
  - The minimum is declared in one place, as the `MIN_PYTHON_VERSION` constant of `bin/vmctl`, and the program checks it when it starts, so an interpreter that is too old gets a clear message instead of a `TypeError` from inside the module.
  - The installer states the interpreter it uses, takes the baseline from the program, and refuses to go on with an interpreter that is older than the baseline; the message names what has to be installed.
  - No current enterprise distribution ships Python 3.15 by default: the newest interpreter they ship is 3.14, and there it is an add-on package rather than the `python3` of the system. The README and the installation guide document the version each of them ships, name the source of every claim, and say that the operator has to install the current stable release itself and make it the `python3` the runtime user resolves.
- `vmctl create` no longer requires `--cpu`, `--ram-mb`, `--disk-gb`, `--user` and `--ssh-key-file` on every invocation: `vmctl create --name <name> --template <template>` provisions a VM from the documented defaults, and an explicit flag always wins over a default.
  - The cpu, the ram and the size of the disk come from the selected template (`templates.<template>.defaults`), and the guest user and the guest-login key come from the global defaults (`defaults`); the target datastore, the network and the DHCP address mode keep coming from the global settings.
  - The defaults are resolved and validated before the state of the VM is written and before the datastore is touched, and a default that is not configured is reported by name instead of being guessed.
  - A default guest key is validated exactly like a key given on `--ssh-key-file`: private key material, a key pair whose halves do not match and insecure permissions of the private half are refused before any provisioning call.
  - The defaults are part of the generated configuration: the installer writes them from `GUEST_USER` and `GUEST_SSH_KEY_FILE` of `install.env`, and the per-template resources are supplied in `VMCTL_TEMPLATES_JSON`. When `GUEST_SSH_KEY_FILE` is empty, the installer generates a dedicated guest-login keypair, separate from the vmctl -> ESXi helper keypair.
- The template descriptor is now read through a bounded transfer: the download of the disk file is streamed and stopped at the head of the file, so a template disk that holds its descriptor in the data file - the monolithic layout - is not transferred in full any more; the whole virtual size of the template disk used to be transferred to the client on every create.
  - The measured capacity still wins over the declared one: a measurement is the capacity of the disk itself and cannot be stale, while a declared capacity is used only where no measurement is available, and it is used as a floor, because ESXi grows a disk and never shrinks one.
  - A descriptor that cannot be read is reported with the name of the template, and the capacity the template declares stays the fallback.
- The test that compares the commands of the ESXi helper with the commands `bin/vmctl` calls now derives both sides from the sources instead of comparing them with a hand-written list: a list that is maintained by hand cannot detect the drift it exists to prevent.
- `vmctl create` now refuses a `--disk-gb` value that is smaller than the disk of the selected template, before the state of the VM is written and before the VM directory and the disk exist on the datastore; the request used to reach ESXi, which refuses to shrink a disk, and the create left the artifacts of a half-finished provisioning behind.
  - The capacity of the template disk is read from the VMDK descriptor of that disk, and it is the virtual capacity of the disk - the size ESXi compares a request with - not the space the disk occupies on the datastore, which is smaller for a thin or sparse disk.
  - The capacity is compared in GiB (1024^3), the unit of `--disk-gb` and of the `-X` option of `vmkfstools`; the error names the template, the smallest size that can be created and the requested size.
  - The no-shrink check of the ESXi helper stays in place as the final safeguard.
- A template can now declare the virtual capacity of its disk in the `disk_gb` field, in GiB; the declared capacity is the fallback that is used when the VMDK descriptor of the template disk cannot be read, and a template whose capacity is neither declared nor readable is reported instead of guessed.
- `tools/render_vmctl_config.py` now renders the configuration with the same logic as `bin/vmctl`, so it produces the `delete` block of the configuration the installer writes; a configuration the tool rendered was reported as drift, and `vmctl create` refuses to run when the configuration drifts.
- `vmctl create` now rejects a zero or negative `--cpu`, `--ram-mb` or `--disk-gb` value before any provisioning call is made.
- `vmctl purge` now accepts the tombstone name that `vmctl delete` generates for every valid VM name; the tombstone is checked against the ESXi helper's deleted-name rule (up to 91 characters) instead of the 63-character VM-name rule.
- VM names with a trailing newline are now rejected, matching the hostname rule.
- The ESXi helper now rejects `..` path components in template paths, so a crafted template path can no longer clone an arbitrary file from the ESXi host into a guest disk.
- `vmctl create --ssh-key-file` now requires a valid OpenSSH public key and verifies it against the matching private key; private key files are rejected before provisioning, so private key material can no longer reach cloud-init / GuestInfo.
  - A passphrase-protected private key is now rejected with an explicit error instead of a late generic SSH readiness failure.
  - A missing `ssh-keygen` is now reported as an explicit error instead of leaving the key pair unverified.
- `vmctl status` now rejects a name that is not a valid VM name instead of reading a file outside the state directory.
- A VM name containing `..` is now rejected by the VM-name rule itself, so `vmctl create` and `vmctl delete` refuse it with `invalid vm name` before the path check.
- The installer and the ESXi-side bootstrap no longer write to fixed paths under `/tmp`; temporary files are created in a private directory with a random name and `0600`/`0700` permissions, and the directory is removed when the run ends, on success and on failure.
- The ESXi bootstrap credentials are no longer written to the fixed path `/tmp/vmctl-bootstrap.env` on the ESXi host; the credential file and the bootstrap script are copied into a private directory that is removed after the bootstrap run.
- The ESXi helper command `write-vmx-b64`, which had no caller, was removed.
- The default hostname derived from a VM name now keeps the dots of a dotted name (for example `dozzle.itc.local`), instead of replacing every dot with a hyphen.
- Every state record now carries the phase of the VM in a `phase` field; a record written before that field existed is read through its zone and its status.
- `vmctl status` and `vmctl list` now report the canonical record of a VM: the records of one VM entity (its `state_uuid`) are ranked by phase, and the most advanced one is reported.
- When several VM entities share a name, the current incarnation of the name now wins: a deleted or purged record of an older VM never outranks a live VM of the same name.
- `vmctl list --all` now reports one row per VM entity instead of one row per state file.
- `vmctl status` now finds the tombstone of a deleted VM, which the zone lookup never did.
- A state record that cannot be parsed no longer stops the readers, and it is no longer silent: `vmctl list` and `vmctl status` report it in a `state_error` field.
- A failed `vmctl create` now leaves exactly one state record: the pending record is moved into the failed zone, and the stage the create reached is kept in the record and in the audit log.
- `vmctl recover --apply` now retires the failed record it replaces, after the active record is written, and carries the template, the creation time and the failure history of the failed record over into the active record.
- `vmctl recover` now reports a VM whose state record says that it was deleted or purged as `manual_review` with the reason `state_uuid_deleted_or_purged`, instead of restoring it.
- `vmctl recover` now reports a VM name from the ESXi inventory that is not a safe path leaf as `manual_review` with the reason `unsafe_vm_name`, instead of building a state path from it.
- `vmctl recover` now exits 2 when the ESXi inventory cannot be read, instead of reporting success.
- `vmctl recover` now takes the per-VM lock, like `vmctl create` and `vmctl delete` do.
- `vmctl recover` now skips a VM that has a canonical active record, instead of skipping a VM because a stale pending record of it exists.
- The VM quota now counts VM entities instead of state files, so the duplicate record of a failed create no longer consumes a VM slot.
- The ESXi helper command `mkdir-vm` now fails when the VM directory already exists instead of adopting it, and reports the existing path.
- The ESXi helper commands `soft-delete` and `purge` are now idempotent: `soft-delete` reports `status=already-moved` when the VM directory is gone and the tombstone is already there, and still fails when both or neither are there; `purge` reports `status=already-purged` when the tombstone is already gone. They report `status=moved` and `status=purged` when they do the work.
- The ESXi helper has a new read-only command `probe-vm <datastore> <vm>` that reports the presence of the VM directory, the VMX file, the VMDK and its `-flat.vmdk` companion, and whether the VM is registered, as `key=value` pairs on one line.
- `vmctl delete` now persists the intent of the delete before its first destructive step: the record carries the phase `deleting`, the stage the delete reached, the tombstone name and the tombstone path the delete decided, and the time the delete started.
- `vmctl delete` now tracks the stage of the delete (`registered`, `unregistered`, `moved`), so a failure leaves a record that says how far the delete got.
- `vmctl delete` now decides the tombstone name before it unregisters the VM and persists it, so a retry after a dropped connection moves the directory to the tombstone of the first attempt instead of orphaning it.
- `vmctl delete` now resolves the VM through the canonical state reader: a second delete reports that the VM is deleted already instead of failing with `active state not found`, and it does not create a second tombstone.
- `vmctl delete` now writes the tombstone before it removes the deleting record, so a crash in between leaves the tombstone as the canonical record of the VM.
- `vmctl purge` now writes the purge intent before the destructive call and the receipt before it removes the tombstone record; a second purge reports that the VM is purged already instead of failing with `deleted tombstone not found`.
- `vmctl recover` now continues a delete that was interrupted: it determines how far the delete got from the ESXi host and finishes it, so that the VM converges to the phase `deleted`.
- `vmctl recover` now reports a delete that cannot be completed as `manual_review`, with the reason `delete_source_missing`, `delete_ambiguous` or `vm_powered_on`, and keeps the record of the VM.
- `vmctl recover` now reports a VM that is being deleted as `skip` with the reason `delete_in_progress`, instead of restoring it as active.
- A state record of a purge that is in flight now carries the phase `purging`.
- `vmctl create` now checks whether the VM directory already exists before it creates it and records the result in the state record (`vm_dir_origin`), so that the artifacts of a failed create can be attributed to the create that made them.
- The reconciliation of the datastore artifacts a failed create leaves behind relocates the ones whose ownership it can prove into the tombstone area and reports the ones it cannot prove as `manual_review`, with the failed record kept; it never deletes anything, and the removal stays with `vmctl purge`.
- The ESXi helper now refuses a template path that contains a symbolic link, and refuses a template root that is not a real directory.
- The ESXi helper now refuses to move or purge through a symbolic link at the tombstone directory.
- The ESXi helper is now installed without writing through a pre-existing symbolic link at its path.
- The `access.conf` backup is now private instead of a predictable file with the default mode.
- The installer now validates the remote temporary path it captured before using it as an `rm -rf` operand.
- The `preflight` command of the ESXi helper now creates nothing on the datastore; the tombstone directory is created by the `soft-delete` command that needs it.
- A helper call that reports no status the client knows is now an error instead of a success, for the `soft-delete`, the `purge` and the `probe-vm` commands.
- The reconciliation of the datastore artifacts of a failed create now also covers a create that was killed: the record in the `creating` phase is reconciled by the same ownership rule, its artifacts are relocated and never deleted, and its record is kept when the ownership cannot be proven.
- Every action of the reconciliation now also carries the `phase` of the record it is about.
- The reconciliation now reads the `guestinfo.vmctl.state_uuid` marker from the VMX of the VM directory as the ownership evidence of the failed records of the earlier releases, which carry no ownership evidence of their own; a record whose VMX does not carry its own uuid is still reported for manual review.
- A state record of an earlier release whose file name ends in `.purged` is no longer read as a purge receipt: the record of a failed create of a VM that is named `*.purged` keeps the phase `failed`, so it holds the name of the VM and is reconciled like every other failed create.
- `vmctl reconcile` is a new command that reconciles the datastore artifacts of the creates that did not finish: it reports what it would do, `vmctl reconcile --apply` performs the reconciliation, and `vmctl reconcile --vm <name>` limits it to one VM. It prints the actions as a JSON document and exits 0 when it completed, also when it reported a create for manual review.
- The ESXi helper's `probe-vm` command now also reports the power state of the VM (`powered=on|off|unknown`), and `vmctl recover` now classifies a delete that could not be continued from the structured output of the probe instead of from the wording of the helper's error message.
- The coupling of `vmctl` to the raw `vim-cmd` output of the ESXi helper's `register` and `power-state` commands is now documented where the client parses it: the helper relays the output of the tool for those commands on purpose, because the shape of that output cannot be verified without a live ESXi host.
- The installer now confirms the removal of the private directory it created on the ESXi host: a removal that fails is retried and reported, and the run fails instead of reporting success while the credentials of the bootstrap are still on the host.
- The rollback copy of `/etc/security/access.conf` that the ESXi bootstrap makes now outlives the run: it is kept in a private directory next to the file, with mode `0600` and an unpredictable name, instead of being removed together with the temporary directory of the run.
- The ESXi helper no longer expands the pathname patterns of the command line it is called with, like every other path-splitting loop of the script already did.
- `vmctl recover` no longer loses its machine-readable report when the write of a state record fails: the failure of the action is collected into the action list.
- The drift check against `install.env` now compares every field the installer generates from it, instead of a hand-written subset of them: a changed allowed network, resource limit, protected VM name, default network, disk format, datastore or template setting is now reported by `vmctl sync-check`, `vmctl preflight` and `vmctl doctor`, and `vmctl create` refuses to run.
  - The comparison is driven by the configuration the installer renders, so a field the installer generates is covered without a second list of fields to keep in sync.
  - The generated lists (the allowed networks, the protected VM names, the allowed datastores of a template) are compared without their order, and a generated list that is absent from the configuration is the same as an empty one.
  - The fields that only the live configuration has, for example the `guest_os`, `cpu_hot_add` and `memory_hot_add` of a template, are operator-managed and are not reported as drift.
- `vmctl preflight` and `vmctl doctor` now print a compact report for a terminal instead of a large JSON document: the report names the overall result and groups the checks into the ones that passed, the ones that failed, the ones that were skipped and the ones that are only advisory.
  - The format follows the output stream: a terminal gets the report and a pipe gets the machine-readable JSON, so a script or an agent that reads the JSON keeps working unchanged. The new `--format text` and `--format json` flags force either of them, and `--no-color` switches the colour of the report off.
  - The JSON is not changed by the report: the same schema, the same keys, the same values and the same exit statuses. The colour of the report is only used on a terminal, and the conventional `NO_COLOR` environment variable switches it off.
  - An advisory check - the cloud-init VMware datasource hint of the doctor and the warnings of the direct mode - is reported as an advisory and never turns the run into a failure; a failed strict check still fails the command with the exit status 2 it always had.
  - The details of a check stay available under its name, so a long detail does not drown the summary.
- An expected error is now one concise line on stderr and a non-zero exit status, instead of a Python traceback with the absolute paths of the server: an invalid VM name, an unknown template, a resource that is not positive, a key pair whose halves do not match and a missing configuration file are reported as `vmctl: <the reason>`.
  - The reasons themselves are not reworded: they are the contract of the tool, and the code and the tests that depend on them keep working.
  - An error the tool does not raise deliberately still produces its traceback, so a defect in the tool stays diagnosable.
  - The exit status of a failed command is the one it always had: 1 for an error, 2 for a failed check of `preflight` or `doctor`.
- The reconciliation of the artifacts of a failed create no longer moves a directory it cannot prove it owns: a record of an earlier release carries no ownership evidence of its own - its create adopted a directory that was already there - and the marker of the VMX proved only that the VMX was the record's own, not that the directory was.
  - The helper moves the whole VM directory, so the ownership that has to be proven is the ownership of the directory, and the ownership of a file inside it is not the ownership of the directory it sits in. Such a record is reported as `manual_review` with the reason `legacy_record_directory_ownership_unproven`: the artifact is untouched and the record is kept.
  - The marker is still read, and it still tells the operator that the VMX of the directory is theirs - it just no longer authorizes the move.
- The installer renders the configuration with the one renderer of the tool, `render_cfg_from_install_env()` of `bin/vmctl`, through `tools/render_vmctl_config.py`; it rendered it with an inline copy of its own, which had already drifted once - the copy was extended with the `defaults` block while the renderer of the tool grew its own.
  - A change of the schema of the configuration now reaches the installation, the tool and the drift check at the same time, instead of reaching the drift check first.
  - The interface of the installer is unchanged: the same arguments, the same environment variables, the same installed files and the same modes. The configuration it installs is the same one; the `security` block is written in the order of the renderer, and the file no longer ends with an empty line.
- The operator skill names the success criterion of a create the way the program writes it: the record reports the status `ready` and the phase `active`. It named a phase `ready` that the program never writes, so an agent that followed it read a healthy create as a failed one and deleted the VM.
- The name of the VMX of a template is now checked as a single safe path component, the way the name of its disk is: a configuration that carried `"vmx": "../../otherds/_templates/x/x.vmx"` made the client read a datastore file outside the template root, and the unknown lines of that file were copied into the VMX of the new VM.
  - The rule is the one the ESXi helper's `safe_file()` enforces, so the client and the helper agree on it.
  - The name of the tombstone directory of a datastore is checked the same way: it is operator-supplied and it becomes a path component, and a name that climbs out of the datastore made the check of the tombstone path vacuous.
  - `vmctl preflight` reports a name it cannot use as a failed check, instead of building a path of the datastore from it.
- A name never resolves to the record of another VM any more: the tombstone of `foo` is stored at `deleted/foo-20260101-000000.json`, and `vmctl status foo-20260101-000000` reported the tombstone of `foo`, while `vmctl delete foo-20260101-000000` reported `already_deleted` for a VM that does not exist.
  - The name of the VM in the record (`vm_name`) is what a name is resolved on. The name of the file a record is stored in stays the fallback of the records of the earlier releases, which carry no `vm_name` - and it is not the fallback of the records of the deleted zone and of the purge receipts, whose files are named after the tombstone.
  - The tombstone of a deleted VM is still found under the name of the VM, and `vmctl purge` still finds it by the name of the tombstone.
- The error of `vmctl status` for a name that is not in the state is now one line with the prefix of the tool (`vmctl: vm not found in state`), like every other error: it was the one error that carried no prefix, and a script that matches on the prefix did not match it.
- A state record that was corrupted by hand is now reported as a failure instead of ending the run in a traceback: a `reconcile_deleted_path` that is not a path reached `os.path.normpath(None)` and raised a `TypeError` that the error handling of the tool does not catch.
  - The reconciliation reports it as `manual_review` with the reason `invalid_reconcile_intent` and keeps the record of the VM.
- `vmctl recover` no longer overwrites the record of an interrupted delete. A record in the `deleting` phase lives in the active zone, at the very path the recovery writes, and the name guard of the recovery only knew the `active` phase: a deleting record whose `state_uuid` is not the one of the guestinfo marker was overwritten. The record of the delete - its tombstone name, its tombstone path and its stage - was lost with it, the VM was resurrected as `active`, and the delete could never converge: the next delete computed a new tombstone name, the helper found neither the source nor the tombstone, and the data on the datastore became unreachable for the tool.
  - The guard is a property of the path, not of the phase: the recovery establishes that `active/<name>.json` is free before it writes, and it establishes it again right before the write, after the calls to the host that the record is built from.
  - A record of another entity that holds the path is reported as `manual_review` with the reason `state_uuid_mismatch_with_target_record`, and it is left alone. The delete the record describes is still continued by the delete pass of the recovery.
- An installer environment that exists but cannot be read is now reported in the style of the module. `vmctl sync-check` and `vmctl create` ended in a `PermissionError` traceback, while `preflight` and `doctor`, which catch the failure of the check, degraded gracefully. Every command that reads the file now prints one line on stderr - `vmctl: install env not readable: <path>: <reason>` - and exits with the status 1 of an expected error.
  - The message of the file that is not there is not reworded: it is still `install env not found: <path>`.
- The installer no longer writes into the secrets directory through a symbolic link. The secrets directory belongs to the runtime user - the installer chowns it and sets it to `0700` - so the runtime user can put a symbolic link at the name of a file the installer writes there, and the root write of the installer landed on a file of the runtime user's choice. `esxi.env` and `generated-passwords.txt` were written that way before, and so is the public half of the helper keypair, which this change set rebuilds when it is missing or stale.
  - The files of the secrets directory are written into a private directory of the installer and moved into place: a move renames the file over the name, so a symbolic link at the destination is replaced by the file and is never followed.
  - The installed files, their modes and their content are the ones they always were.

## v0.1.6 - 2026-11-25

### Fixed
- Clarified `skills/devops/vmctl-ops` execution contract for hardened installs: authoritative validation must run in the installer-managed `vmctl-runner` context, not by executing `/opt/hermes-vmctl/bin/vmctl` directly as the interactive user.
- Updated `skills/devops/vmctl-ops/SKILL.md` health-gate examples to use:
  - `sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl mode`
  - `sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl preflight`
  - `sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl doctor`
  - `sudo -u vmctl-runner -H /opt/hermes-vmctl/bin/vmctl list --all`
- Updated `skills/devops/vmctl-ops/README.md` to describe the hardened-install runner model and remove misleading guidance that implied plain interactive-user `vmctl` execution was authoritative.
- `vmctl create --hostname` now accepts dot-separated FQDN hostnames (for example `vless.itc.local`) in addition to single DNS labels, and rejects hostnames containing control characters such as a trailing newline.
- `vmctl create --disk-gb N` no longer fails when `N` equals the template disk size.
- Helper failures now report the ESXi-side helper's own reason instead of a generic non-zero exit status; the ssh key path, host and port are no longer included.
- The helper reports an undeterminable disk capacity instead of failing without a reason, and `preflight` now requires `awk`.
- The bootstrap resolves datastore entities for UUID-style, NFS, composite and vCenter-side identifiers, so it no longer aborts before installing the helper. The v0.1.4 note on UUID-style identifiers did not take effect.

## v0.1.5 - 2026-05-13

### Added
- Template-level hot-add controls in `config/vmctl.yaml`:
  - `templates.<name>.cpu_hot_add` (boolean, default `true`)
  - `templates.<name>.memory_hot_add` (boolean, default `true`)

### Changed
- VMX rendering now enforces hot-add flags from template config in both VMX generation paths:
  - template-VMX sanitize path
  - minimal VMX fallback path
- `vcpu.hotadd` and `mem.hotadd` are now explicitly set from template config instead of being always-on constants.

### Verified
- End-to-end `vmctl create` smoke test passed after the change (`status: ready`), confirming provisioning remains stable with configurable hot-add behavior.

## v0.1.4 - 2026-05-12

### Fixed
- ESXi bootstrap datastore permission assignment now correctly resolves datastore entities from `vim-cmd hostsvc/datastore/listsummary` when ESXi returns UUID-style IDs (`vim.Datastore:<uuid>`), not only legacy `datastore-XX` IDs.
- `vmctl create` govc auth path now normalizes split credentials (`GOVC_USERNAME`/`GOVC_PASSWORD`) into URL userinfo when needed, preventing `govc datastore.download` failures with `open <user>: permission denied` on affected govc builds.
- `vmctl create` now fails fast on insecure or missing private SSH key files used for readiness checks, with explicit remediation (`chmod 600 ...`) instead of a late generic SSH readiness failure.

### Changed
- Runtime govc invocation now applies auth normalization consistently before every govc call.

## v0.1.3 - 2026-05-12

### Added
- New `vmctl sync-check` command to explicitly validate config sync between installer source (`/opt/hermes-vmctl/install.env`) and runtime config (`/opt/hermes-vmctl/config/vmctl.yaml`).

### Changed
- `vmctl create` now performs a strict install-env drift check before helper operations and fails fast with an actionable remediation hint.
- `vmctl preflight` now includes strict `config_drift_install_env` validation.
- `vmctl doctor` now includes strict `config_drift_install_env` validation.

### Fixed
- `install.env` parsing in runtime drift checks now supports multiline quoted values (required for `VMCTL_TEMPLATES_JSON`).

### Notes
- This release prevents silent config/helper drift (for example, mismatched source datastore allowlists) from reaching VM create execution.

## v0.1.2 - 2026-05-12

### Fixed
- Installer now handles `ESXI_HOST` values provided as hostnames on systems where `ip route get <hostname>` fails: it resolves hostname to IPv4 and retries route-source detection.
- ESXi bootstrap SSH/SCP calls now use `StrictHostKeyChecking=accept-new` to avoid interactive host-key confirmation hangs during first connection.
- ESXi-side bootstrap privilege detection no longer relies only on `id`/`USER`; it now probes effective privileges and logs the reason when root-equivalent access is detected.

### Notes
- These changes harden canonical installation/bootstrap reliability on real-world ESXi environments without changing vmctl lifecycle command semantics.

## v0.1.1 - 2026-05-08

### Changed
- Renamed skill from `vmctl-post-install-ops` to `vmctl-ops`.
- Added publication-focused skill README at `skills/devops/vmctl-ops/README.md`.
- Standardized project docs and skill docs to English-only content.
- Updated release links to `v0.1.1` archive.

### Notes
- This release is documentation + skill packaging refresh; core vmctl runtime behavior is unchanged.

### v0.1.0 - 2026-05-07 (Post-RC fixes)

Technical hardening
- Fixed potential UnboundLocalError in temporary file cleanup (both template download and VMX upload).
- Quota lock now properly held until pending state is written (race condition eliminated).
- delete operation is now quota-independent.
- VMX sanitizer improved value parsing and banned prefix list.
- Preflight now performs runtime existence checks for templates when possible.
- Doctor emits clearer warnings for direct mode configuration.
- Minor cleanups and improved error messages.

## v0.1.0-rc1 - 2026-05-07

### Added
- Standalone ESXi 7 Enterprise support without vCenter.
- Hermes-side bootstrap with `vmctl-runner`.
- ESXi-side bootstrap with `vmctl-api` and `vmctl-ssh`.
- Forced-command ESXi helper backend.
- Multi-datastore config model.
- Template-based VM create from powered-off VM directory on datastore.
- cloud-init provisioning via VMware GuestInfo.
- E2E lifecycle: create, status, list, delete, purge.
- Recover from `guestinfo.vmctl.*` markers.
- Strict preflight and doctor checks.
- Release archive hygiene checks.

### Security
- Hermes user cannot read vmctl secrets.
- Production ESXi operations go through helper whitelist.
- Direct ESXi backend disabled by default.
- Path validation for VM/delete/purge flows.
- Protected VM names.
- No static MAC pool; MAC is generated by ESXi.
- No plaintext guest passwords in userdata.

### Fixed during integration testing
- `govc about` replaced by `govc version` for health checks.
- VMX upload moved to `govc datastore.upload`.
- IPv4-only `govc vm.ip -v4`.
- cloud-init readiness requires marker and SSH login.
- ESXi account password sync in bootstrap.
- Quoted heredoc helper generation.
- Recover inventory parsing and marker-based restoration.
- UUID validation clarified: ESXi-generated UUIDs are allowed, inherited template UUIDs are not.

### Post-gate fixes (code review)
- `render_metadata` signature cleaned for DHCP-only v1; removed unused static-IP args.
- Temporary file cleanup hardened (`local_tpl` initialized safely before `finally`).
- Quota race fixed: `quota.lock` is held through pending-state creation.
- `delete` no longer checks `max_vms_total` (delete is quota-independent).
- VMX sanitizer value handling cleaned (`key, value = split('=', 1)` preserving value format).
- Recover inventory parser now emits diagnostics for unparsed `getallvms` lines.
- `doctor` warns when direct mode is effective and when config allows break-glass direct mode.
- Preflight template checks strengthened (path prefix + VMX/disk existence checks).

### Known limitations
- No vCenter.
- No OVF/OVA import.
- No snapshot-chain templates.
- Static IP disabled in v1.
- MAC generated by ESXi.
