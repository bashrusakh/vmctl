"""The canonical state model of `bin/vmctl`.

The CLI keeps the state of a VM in the four-zone layout (`pending`, `active`,
`deleted`, `failed`). The authoritative phase travels inside the record, in
its `phase` field; the zone is a derived index. One record per VM entity is
the canonical record, and it is selected by the phase rank:

    creating(10) < failed(20) < active(30) < deleting(40) < deleted(50)
                < purged(60)

The defects covered here:

* issue #19 - a failed create wrote a second record and left the pending one
  behind, so the same VM was represented in two zones and the stage the create
  reached was lost.
* issue #24 - `recover --apply` wrote the active record but never retired the
  failed record it replaced.
* issue #25 - a failed inventory made `recover` exit 0.
* the canonical reader - the zone order of the old lookup reported the wrong
  record for a failed create and never found a tombstone at all.

The ESXi helper and govc are replaced by fakes that record the calls they
received, so no host is needed.
"""
import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import sys

import pytest

UUID = "11111111-2222-3333-4444-555555555555"
OTHER_UUID = "99999999-8888-7777-6666-555555555555"

# The step that fails during the create, and the stage the create had reached
# when it failed. The stage is the progress value of the last step that
# succeeded; it is what the failed record has to keep.
FAILURE_POINTS = [
    ("mkdir-vm", "creating"),
    ("clone-disk", "dir_created"),
    ("expand-disk", "disk_cloned"),
    ("register", "vmx_generated"),
    ("power-on", "guestinfo_injected"),
    ("vm.ip", "powered_on"),
    ("cloudinit", "ip_detected"),
    ("ssh", "cloudinit_done"),
]

HELPER_STEPS = ("mkdir-vm", "clone-disk", "expand-disk", "register", "power-on")


# --- the fakes ----------------------------------------------------------------


class FakeHelper:
    """A fake ESXi helper that records the calls it received."""

    def __init__(self, stdout=b"OK\n", fail_on=()):
        self.calls = []
        self.stdout = stdout
        self.fail_on = set(fail_on)

    def __call__(self, env, args, stdin=None, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command in self.fail_on:
            raise RuntimeError(f"ESXi helper {command} failed: injected")
        out = b"42\n" if command == "register" else self.stdout
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=out, stderr=b"")


class FakeGovc:
    """A fake govc that records the calls it received."""

    def __init__(self, stdout=None, fail_on=()):
        self.calls = []
        self.stdout = stdout or {}
        self.fail_on = set(fail_on)

    def __call__(self, env, args, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command in self.fail_on:
            raise RuntimeError(f"govc {command} failed: injected")
        out = self.stdout.get(command, "")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=out, stderr="")


def _write(vmctl, zone, filename, record):
    """Write a state record into a zone and return its path."""
    path = vmctl.STATE / zone / f"{filename}.json"
    vmctl.json_write_atomic(path, record)
    return path


def _state_files(vmctl):
    """Every state file of the four zones."""
    return sorted(
        path
        for zone in vmctl.STATE_ZONES
        for path in (vmctl.STATE / zone).glob("*.json")
    )


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _create_args(name="vm1", **overrides):
    args = argparse.Namespace(
        name=name, hostname=None, template="alma10", cpu=2, ram_mb=1024, disk_gb=20,
        network=None, datastore=None, user="hermes",
        ssh_key_file="/nonexistent/key.pub", ip="dhcp", gateway=None, dns=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _recover_args(apply=False, vm=None):
    return argparse.Namespace(apply=apply, dry_run=not apply, vm=vm)


def _install_create_seams(vmctl, monkeypatch, cfg, fail_step=None):
    """Replace every seam the create path reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    # The guest-login keypair is validated before any state is written; the
    # key material is not what this suite is about.
    monkeypatch.setattr(
        vmctl, "_validate_guest_ssh_keypair", lambda path: "ssh-ed25519 AAAATEST vmctl-test"
    )

    helper = FakeHelper(fail_on=[fail_step] if fail_step in HELPER_STEPS else [])
    govc = FakeGovc(
        stdout={"vm.ip": "10.0.0.5\n"},
        fail_on=["vm.ip"] if fail_step == "vm.ip" else [],
    )
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    monkeypatch.setattr(vmctl, "run_govc", govc)
    monkeypatch.setattr(vmctl, "_govc_checked", lambda env, op, args: govc(env, args))
    monkeypatch.setattr(vmctl, "_wait_cloudinit_ready", lambda *a, **k: fail_step != "cloudinit")
    monkeypatch.setattr(vmctl, "_ssh_ready", lambda *a, **k: fail_step != "ssh")
    monkeypatch.setattr(vmctl, "_refresh_mac_from_esxi", lambda *a, **k: "00:0c:29:aa:bb:cc")
    return helper, govc


def _marker_blob(vm_name="vm1", state_uuid=UUID, instance_id="vmctl-vm1-11111111"):
    return (
        "guestinfo.vmctl.managed: true\n"
        "guestinfo.vmctl.owner: hermes\n"
        f"guestinfo.vmctl.name: {vm_name}\n"
        f"guestinfo.vmctl.state_uuid: {state_uuid}\n"
        f"guestinfo.vmctl.instance_id: {instance_id}\n"
    )


def _inventory(vm_name="vm1", datastore="datastore1"):
    return (
        "Vmid   Name   Annotation\n"
        f"42     {vm_name}    [{datastore}] {vm_name}/{vm_name}.vmx\n"
    ).encode("utf-8")


def _install_recover_seams(vmctl, monkeypatch, cfg, inventory=None, marker=None, fail_inventory=False):
    """Replace every seam the recovery path reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})

    helper = FakeHelper(
        stdout=inventory if inventory is not None else _inventory(),
        fail_on=["getallvms"] if fail_inventory else [],
    )
    govc = FakeGovc(stdout={"vm.info": marker if marker is not None else _marker_blob(),
                            "vm.ip": "10.0.0.5\n"})
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    monkeypatch.setattr(vmctl, "run_govc", govc)
    monkeypatch.setattr(vmctl, "_govc_checked", lambda env, op, args: govc(env, args))
    monkeypatch.setattr(vmctl, "_refresh_mac_from_esxi", lambda *a, **k: "00:0c:29:aa:bb:cc")
    return helper, govc


def _failed_record(vm_name="vm1", state_uuid=UUID, **overrides):
    """The record a failed create leaves behind."""
    record = {
        "vm_name": vm_name,
        "hostname": vm_name,
        "state_uuid": state_uuid,
        "instance_id": "vmctl-vm1-11111111",
        "template": "alma10",
        "template_datastore": "datastore1",
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "vm_dir": f"/vmfs/volumes/datastore1/{vm_name}",
        "vmx_path": f"/vmfs/volumes/datastore1/{vm_name}/{vm_name}.vmx",
        "mac": None,
        "vmid": None,
        "ip": None,
        "status": "disk_cloned",
        "last_stage": "disk_cloned",
        "last_error": "ESXi helper clone-disk failed: injected",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }
    record.update(overrides)
    return record


# --- the canonical reader -----------------------------------------------------


def test_a_legacy_pending_and_failed_pair_resolves_to_failed(vmctl, sandbox):
    """The failed record outranks the in-flight record it replaced."""
    _write(vmctl, "pending", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "disk_cloned",
        "updated_at": "2026-01-01T00:00:00Z",
    })
    _write(vmctl, "failed", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "failed",
        "updated_at": "2026-01-01T00:00:01Z",
    })

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "failed"
    assert entities[0]["zone"] == "failed"
    assert entities[0]["record"]["status"] == "failed"


def test_an_active_record_beats_a_failed_record_with_the_same_uuid(vmctl, sandbox):
    """A recovery outranks the failed record it replaced."""
    _write(vmctl, "failed", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "failed",
        "updated_at": "2026-01-01T00:00:01Z",
    })
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "ready", "phase": "active",
        "updated_at": "2026-01-01T00:10:00Z",
    })

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "active"
    assert entities[0]["zone"] == "active"


def test_a_deleted_tombstone_is_found_by_the_original_vm_name(vmctl, sandbox, capsys):
    """The deleted zone is keyed by the tombstone name, not by the VM name."""
    _write(vmctl, "deleted", "vm1-20260101-000000", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "deleted", "phase": "deleted",
    })

    vmctl.status_vm(argparse.Namespace(name="vm1"))

    printed = json.loads(capsys.readouterr().out)
    assert printed["name"] == "vm1"
    assert printed["state_zone"] == "deleted"
    assert printed["phase"] == "deleted"


def test_a_purge_receipt_beats_the_tombstone_it_replaced(vmctl, sandbox):
    """The purge receipt is the canonical record of a purged VM."""
    _write(vmctl, "deleted", "vm1-20260101-000000", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "deleted", "phase": "deleted",
        "updated_at": "2026-01-01T00:00:00Z",
    })
    _write(vmctl, "failed", "vm1-20260101-000000.purged", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "purged", "phase": "purged",
        "updated_at": "2026-01-01T00:01:00Z",
    })

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "purged"
    assert entities[0]["zone"] == "failed"


def test_a_purge_receipt_is_recognized_without_a_phase_field(vmctl, sandbox):
    """A legacy purge receipt is recognized by its file name."""
    _write(vmctl, "failed", "vm1-20260101-000000.purged", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "deleted",
    })

    entities = vmctl._canonical_entities()

    assert entities[0]["phase"] == "purged"


def test_two_entities_sharing_a_vm_name_resolve_deterministically(vmctl, sandbox):
    """A deleted VM and a later VM of the same name are two entities."""
    _write(vmctl, "deleted", "vm1-20260101-000000", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "deleted", "phase": "deleted",
        "updated_at": "2026-01-01T00:00:00Z",
    })
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": OTHER_UUID, "status": "ready", "phase": "active",
        "updated_at": "2026-01-01T05:00:00Z",
    })

    entities = vmctl._canonical_entities()
    assert len(entities) == 2

    found = vmctl._canonical_by_name(entities, "vm1")
    # The current incarnation of the name wins: a historical record never
    # outranks a live VM of the same name.
    assert found["key"] == "uuid:" + OTHER_UUID
    assert found["phase"] == "active"
    # The lookup is deterministic: the same answer on every call.
    assert vmctl._canonical_by_name(entities, "vm1")["key"] == found["key"]


def test_a_live_vm_wins_over_an_older_tombstone_of_the_same_name(vmctl, sandbox, capsys):
    """A deleted incarnation of a name never outranks a live VM of that name."""
    _write(vmctl, "deleted", "web-20260105-000000", {
        "vm_name": "web", "state_uuid": UUID, "status": "deleted", "phase": "deleted",
        "updated_at": "2026-01-05T00:00:00Z",
    })
    _write(vmctl, "active", "web", {
        "vm_name": "web", "state_uuid": OTHER_UUID, "status": "ready", "phase": "active",
        "updated_at": "2026-02-01T00:00:00Z",
    })

    entities = vmctl._canonical_entities()

    assert len(entities) == 2
    found = vmctl._canonical_by_name(entities, "web")
    assert found["key"] == "uuid:" + OTHER_UUID
    assert found["phase"] == "active"

    vmctl.status_vm(argparse.Namespace(name="web"))
    printed = json.loads(capsys.readouterr().out)
    assert printed["phase"] == "active"
    assert printed["state_uuid"] == OTHER_UUID
    assert printed["state_zone"] == "active"


def test_a_historical_tombstone_is_found_when_it_is_the_only_incarnation(vmctl, sandbox, capsys):
    """The only record of a name is still found, even when it is historical."""
    _write(vmctl, "deleted", "web-20260105-000000", {
        "vm_name": "web", "state_uuid": UUID, "status": "deleted", "phase": "deleted",
    })

    entities = vmctl._canonical_entities()
    found = vmctl._canonical_by_name(entities, "web")
    assert found["key"] == "uuid:" + UUID
    assert found["phase"] == "deleted"

    vmctl.status_vm(argparse.Namespace(name="web"))
    printed = json.loads(capsys.readouterr().out)
    assert printed["phase"] == "deleted"
    assert printed["state_zone"] == "deleted"


def test_a_purged_record_does_not_outrank_a_live_vm_of_the_same_name(vmctl, sandbox):
    """A purge receipt is history too."""
    _write(vmctl, "failed", "web-20260105-000000.purged", {
        "vm_name": "web", "state_uuid": UUID, "status": "purged", "phase": "purged",
    })
    _write(vmctl, "active", "web", {
        "vm_name": "web", "state_uuid": OTHER_UUID, "status": "ready", "phase": "active",
    })

    found = vmctl._canonical_by_name(vmctl._canonical_entities(), "web")

    assert found["key"] == "uuid:" + OTHER_UUID
    assert found["phase"] == "active"


def test_a_record_without_a_usable_state_uuid_is_never_merged(vmctl, sandbox):
    """A record that cannot be identified keeps a key of its own."""
    _write(vmctl, "active", "vm1", {"vm_name": "vm1", "status": "ready"})
    _write(vmctl, "failed", "vm1", {"vm_name": "vm1", "state_uuid": UUID, "status": "failed"})

    entities = vmctl._canonical_entities()

    assert len(entities) == 2
    assert {e["key"] for e in entities} == {"file:active/vm1.json", "uuid:" + UUID}


def test_the_legacy_phase_of_a_record_is_derived_from_its_zone(vmctl, sandbox):
    """A record without a `phase` field is read through its zone and status."""
    cases = [
        ("pending", "creating", "creating"),
        ("pending", "disk_cloned", "creating"),
        ("active", "ready", "active"),
        ("active", "powered_on", "active"),
        ("active", "failed", "failed"),
        ("deleted", "deleted", "deleted"),
        ("deleted", "purged", "deleted"),
        ("failed", "failed", "failed"),
        ("failed", "disk_cloned", "failed"),
        ("failed", "creating", "failed"),
        ("failed", "purged", "purged"),
    ]
    for index, (zone, status, expected) in enumerate(cases):
        _write(vmctl, zone, f"vm{index}", {
            "vm_name": f"vm{index}", "state_uuid": f"u-{index}", "status": status,
        })
    # A purge receipt is recognized by its file name as well.
    _write(vmctl, "failed", "vm9-20260101-000000.purged", {
        "vm_name": "vm9", "state_uuid": "u-purge", "status": "deleted",
    })

    phases = {e["record"]["state_uuid"]: e["phase"] for e in vmctl._canonical_entities()}

    for index, (zone, status, expected) in enumerate(cases):
        assert phases[f"u-{index}"] == expected, (zone, status)
    assert phases["u-purge"] == "purged"


# --- the list -----------------------------------------------------------------


def _list_rows(vmctl, capsys, **flags):
    options = {"all": False, "pending": False, "deleted": False, "failed": False}
    options.update(flags)
    vmctl.list_vms(argparse.Namespace(**options))
    return json.loads(capsys.readouterr().out)


def test_list_all_shows_one_row_per_entity_for_a_legacy_duplicate_pair(vmctl, sandbox, capsys):
    _write(vmctl, "pending", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "disk_cloned",
    })
    _write(vmctl, "failed", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "failed",
    })

    rows = _list_rows(vmctl, capsys, all=True)

    assert len(rows) == 1
    assert rows[0]["vm_name"] == "vm1"
    assert rows[0]["phase"] == "failed"
    assert rows[0]["zone"] == "failed"
    assert rows[0]["state_uuid"] == UUID
    # The fields the list already had are still there.
    for field in ("zone", "vm_name", "status", "ip", "mac", "state_uuid"):
        assert field in rows[0]


def test_the_phase_filters_select_on_the_canonical_phase(vmctl, sandbox, capsys):
    _write(vmctl, "pending", "vm1", {
        "vm_name": "vm1", "state_uuid": "u-creating", "status": "creating",
    })
    _write(vmctl, "active", "vm2", {
        "vm_name": "vm2", "state_uuid": "u-active", "status": "ready", "phase": "active",
    })
    _write(vmctl, "deleted", "vm3-20260101-000000", {
        "vm_name": "vm3", "state_uuid": "u-deleted", "status": "deleted", "phase": "deleted",
    })
    _write(vmctl, "failed", "vm4", {
        "vm_name": "vm4", "state_uuid": "u-failed", "status": "disk_cloned", "phase": "failed",
    })
    _write(vmctl, "failed", "vm3-20260101-000000.purged", {
        "vm_name": "vm3", "state_uuid": "u-purged", "status": "purged", "phase": "purged",
    })

    assert [r["phase"] for r in _list_rows(vmctl, capsys)] == ["active"]
    assert [r["phase"] for r in _list_rows(vmctl, capsys, pending=True)] == ["creating"]
    assert [r["phase"] for r in _list_rows(vmctl, capsys, deleted=True)] == ["deleted"]
    assert sorted(r["phase"] for r in _list_rows(vmctl, capsys, failed=True)) == ["failed", "purged"]
    assert sorted(r["phase"] for r in _list_rows(vmctl, capsys, all=True)) == [
        "active", "creating", "deleted", "failed", "purged",
    ]


# --- issue #19: a failed create leaves exactly one record ---------------------


@pytest.mark.parametrize("failing_step, expected_stage", FAILURE_POINTS)
def test_a_failure_at_a_create_stage_leaves_exactly_one_record(
    vmctl, sandbox, monkeypatch, cfg, failing_step, expected_stage,
):
    _install_create_seams(vmctl, monkeypatch, cfg, fail_step=failing_step)

    with pytest.raises(RuntimeError):
        vmctl.create_vm(_create_args("vm1"))

    files = _state_files(vmctl)
    assert len(files) == 1
    assert files[0].parent.name == "failed"
    record = _read(files[0])
    assert record["phase"] == "failed"
    # The stage the create reached is kept.
    assert record["status"] == expected_stage
    assert record["last_stage"] == expected_stage
    assert record["last_error"]


@pytest.mark.parametrize("failing_step, expected_stage", FAILURE_POINTS)
def test_the_audit_log_records_the_stage_the_create_failed_at(
    vmctl, sandbox, monkeypatch, cfg, failing_step, expected_stage,
):
    _install_create_seams(vmctl, monkeypatch, cfg, fail_step=failing_step)

    with pytest.raises(RuntimeError):
        vmctl.create_vm(_create_args("vm1"))

    entries = [
        json.loads(line)
        for line in (sandbox / "logs" / "audit.log").read_text(encoding="utf-8").splitlines()
    ]
    assert entries[-1]["operation"] == "create"
    assert entries[-1]["result"] == "error"
    assert entries[-1]["stage"] == expected_stage


def test_a_failed_create_is_reported_consistently_by_list_and_status(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    _install_create_seams(vmctl, monkeypatch, cfg, fail_step="clone-disk")

    with pytest.raises(RuntimeError):
        vmctl.create_vm(_create_args("vm1"))

    rows = _list_rows(vmctl, capsys, all=True)
    assert len(rows) == 1
    assert rows[0]["phase"] == "failed"
    assert rows[0]["status"] == "dir_created"

    vmctl.status_vm(argparse.Namespace(name="vm1"))
    printed = json.loads(capsys.readouterr().out)
    assert printed["phase"] == "failed"
    assert printed["state_zone"] == "failed"
    assert printed["status"] == "dir_created"


def test_a_crash_at_the_final_transition_leaves_a_record(vmctl, sandbox, monkeypatch, cfg):
    """A crash in the transition must not leave the VM without a record."""
    _install_create_seams(vmctl, monkeypatch, cfg, fail_step="clone-disk")
    real_replace = os.replace

    def crashing_replace(src, dst, **kwargs):
        if str(dst).endswith("failed/vm1.json"):
            raise OSError("simulated crash")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(vmctl.os, "replace", crashing_replace)

    with pytest.raises(OSError):
        vmctl.create_vm(_create_args("vm1"))

    files = _state_files(vmctl)
    assert len(files) == 1
    record = _read(files[0])
    # The record that survived already carries the failed phase.
    assert record["phase"] == "failed"
    assert record["status"] == "dir_created"


# --- issue #24: a recovery retires the record it replaces ---------------------


def test_a_successful_recovery_leaves_one_canonical_record(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))

    files = _state_files(vmctl)
    assert len(files) == 1
    assert files[0].parent.name == "active"

    record = _read(files[0])
    assert record["phase"] == "active"
    # The useful content of the failed record is carried over.
    assert record["template"] == "alma10"
    assert record["template_datastore"] == "datastore1"
    assert record["created_at"] == "2026-01-01T00:00:00Z"
    # ... and so is the failure history.
    assert record["failure_history"][-1]["stage"] == "disk_cloned"
    assert record["failure_history"][-1]["error"] == "ESXi helper clone-disk failed: injected"


def test_a_recovery_retires_the_failed_record_only_after_the_active_record_is_written(
    vmctl, sandbox, monkeypatch, cfg,
):
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)
    seen = {}
    original = vmctl._retire_superseded_records

    def spy(state_uuid, vm_name):
        seen["active_written"] = (vmctl.STATE / "active" / "vm1.json").exists()
        seen["failed_present"] = (vmctl.STATE / "failed" / "vm1.json").exists()
        return original(state_uuid, vm_name)

    monkeypatch.setattr(vmctl, "_retire_superseded_records", spy)

    vmctl.recover_vm(_recover_args(apply=True))

    assert seen == {"active_written": True, "failed_present": True}
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_failed_record_survives_a_failed_active_write(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A failed write is reported in the action list, and the record survives."""
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)
    real_write = vmctl.json_write_atomic

    def failing_write(path, obj):
        if "active" in str(path):
            raise RuntimeError("state write failed: injected")
        return real_write(path, obj)

    monkeypatch.setattr(vmctl, "json_write_atomic", failing_write)

    vmctl.recover_vm(_recover_args(apply=True))

    # The report of the recovery is not lost because one of its actions
    # failed: the failure is collected into the action list.
    report = json.loads(capsys.readouterr().out)
    manual = [a for a in report["actions"] if a["action"] == "manual_review"]
    assert manual, report
    assert manual[0]["reason"] == "active_record_write_failed"
    assert "state write failed: injected" in manual[0]["error"]

    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


def test_a_recovery_is_idempotent(vmctl, sandbox, monkeypatch, cfg, capsys):
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))
    first = json.loads(capsys.readouterr().out)

    vmctl.recover_vm(_recover_args(apply=True))
    second = json.loads(capsys.readouterr().out)

    assert first["actions"][0]["action"] == "restore_active_from_marker"
    assert second["actions"][0]["action"] == "skip"
    assert second["actions"][0]["reason"] == "already_active"

    files = _state_files(vmctl)
    assert len(files) == 1
    assert files[0].parent.name == "active"


def test_a_recovery_reconciles_a_vm_with_a_stale_pending_record(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The pending record of a failed create must not block the recovery."""
    _write(vmctl, "pending", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "disk_cloned",
        "updated_at": "2026-01-01T00:00:00Z",
    })
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))

    actions = json.loads(capsys.readouterr().out)["actions"]
    assert actions[0]["action"] == "restore_active_from_marker"
    assert not (vmctl.STATE / "pending" / "vm1.json").exists()
    assert len(_state_files(vmctl)) == 1


def test_a_recovery_reports_a_uuid_collision_with_another_vm(vmctl, sandbox, monkeypatch, cfg, capsys):
    """A pending record of a *different* VM with the same uuid is a conflict."""
    _write(vmctl, "pending", "other", {
        "vm_name": "other", "state_uuid": UUID, "status": "disk_cloned",
    })
    _install_recover_seams(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))

    actions = json.loads(capsys.readouterr().out)["actions"]
    assert actions[0]["action"] == "manual_review"
    assert actions[0]["reason"] == "state_uuid_in_pending_other_vm"


def test_a_recovery_does_not_resurrect_a_deleted_vm(vmctl, sandbox, monkeypatch, cfg, capsys):
    """The operator deleted the VM: the recovery reports it, it does not undo it."""
    _write(vmctl, "deleted", "vm1-20260101-000000", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "deleted", "phase": "deleted",
        "deleted_name": "vm1-20260101-000000",
    })
    _install_recover_seams(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))

    actions = json.loads(capsys.readouterr().out)["actions"]
    assert actions[0]["action"] == "manual_review"
    assert actions[0]["reason"] == "state_uuid_deleted_or_purged"
    assert actions[0]["phase"] == "deleted"
    # The tombstone is kept and no active record is written.
    assert (vmctl.STATE / "deleted" / "vm1-20260101-000000.json").exists()
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


def test_a_recovery_does_not_resurrect_a_purged_vm(vmctl, sandbox, monkeypatch, cfg, capsys):
    _write(vmctl, "failed", "vm1-20260101-000000.purged", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "purged", "phase": "purged",
    })
    _install_recover_seams(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))

    actions = json.loads(capsys.readouterr().out)["actions"]
    assert actions[0]["action"] == "manual_review"
    assert actions[0]["reason"] == "state_uuid_deleted_or_purged"
    assert actions[0]["phase"] == "purged"
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


def test_recover_refuses_an_unsafe_inventory_vm_name(vmctl, sandbox, monkeypatch, cfg, capsys):
    """A name from the inventory never becomes a path outside the state store."""
    _install_recover_seams(vmctl, monkeypatch, cfg, inventory=_inventory(vm_name="../evil"))
    vmctl.recover_vm(_recover_args(apply=True))

    actions = json.loads(capsys.readouterr().out)["actions"]
    assert actions[0]["action"] == "manual_review"
    assert actions[0]["reason"] == "unsafe_vm_name"
    assert not (vmctl.STATE / "evil.json").exists()
    assert not (vmctl.STATE / "active" / "evil.json").exists()
    assert not (vmctl.LOCKS.parent / "evil.lock").exists()


# --- issue #25: a failed inventory is not a success ---------------------------


def test_recover_exits_non_zero_when_the_inventory_fails(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    _install_recover_seams(vmctl, monkeypatch, cfg, fail_inventory=True)
    monkeypatch.setattr(sys, "argv", ["vmctl", "recover"])

    with pytest.raises(SystemExit) as excinfo:
        vmctl.main()

    assert excinfo.value.code == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["actions"][0]["action"] == "getallvms_failed"
    assert printed["actions"][0]["error"]


def test_a_successful_dry_run_exits_zero(vmctl, sandbox, monkeypatch, cfg, capsys):
    _install_recover_seams(vmctl, monkeypatch, cfg)
    monkeypatch.setattr(sys, "argv", ["vmctl", "recover", "--dry-run"])

    assert vmctl.main() is None

    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is True
    assert printed["actions"][0]["action"] == "restore_active_from_marker"
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


def test_a_successful_apply_exits_zero(vmctl, sandbox, monkeypatch, cfg, capsys):
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)
    monkeypatch.setattr(sys, "argv", ["vmctl", "recover", "--apply"])

    assert vmctl.main() is None

    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is False
    assert (vmctl.STATE / "active" / "vm1.json").exists()


# --- a corrupt state record stays visible -------------------------------------


def _write_broken(vmctl, zone, filename, content="{not json"):
    path = vmctl.STATE / zone / f"{filename}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_a_corrupt_state_record_stays_visible_in_the_list(vmctl, sandbox, capsys):
    """One corrupt file must not hide the other VMs, and it must stay visible."""
    _write_broken(vmctl, "active", "broken")
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "ready", "phase": "active",
    })

    rows = _list_rows(vmctl, capsys, all=True)

    broken = [r for r in rows if r["state_error"]]
    assert len(broken) == 1
    assert "broken.json" in broken[0]["state_error"]
    assert "invalid json" in broken[0]["state_error"]
    # The healthy record is still reported, and the fields are unchanged.
    healthy = [r for r in rows if not r["state_error"]]
    assert [r["vm_name"] for r in healthy] == ["vm1"]
    for field in ("zone", "vm_name", "status", "ip", "mac", "state_uuid", "phase"):
        assert field in healthy[0]


def test_a_corrupt_state_record_stays_visible_in_the_status(vmctl, sandbox, capsys):
    _write_broken(vmctl, "active", "broken")

    vmctl.status_vm(argparse.Namespace(name="broken"))

    printed = json.loads(capsys.readouterr().out)
    assert printed["state_error"]
    assert "broken.json" in printed["state_error"]
    assert "invalid json" in printed["state_error"]


def test_a_state_record_that_is_not_an_object_stays_visible(vmctl, sandbox, capsys):
    _write_broken(vmctl, "active", "broken", content="[1, 2, 3]")

    rows = _list_rows(vmctl, capsys, all=True)

    assert len(rows) == 1
    assert "broken.json" in rows[0]["state_error"]
    assert "not a json object" in rows[0]["state_error"]


# --- the create refuses a name that is held -----------------------------------


def test_a_create_is_refused_when_a_live_vm_holds_the_name(
    vmctl, sandbox, monkeypatch, cfg,
):
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "ready", "phase": "active",
    })
    _install_create_seams(vmctl, monkeypatch, cfg)

    with pytest.raises(RuntimeError, match="vm state already exists in zone=active for name=vm1"):
        vmctl.create_vm(_create_args("vm1"))


def test_a_create_is_refused_when_a_purge_receipt_outranks_a_live_vm(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The purge receipt ranks highest, but the live VM still holds the name."""
    _write(vmctl, "failed", "vm1-20260101-000000.purged", {
        "vm_name": "vm1", "state_uuid": OTHER_UUID, "status": "purged", "phase": "purged",
    })
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "ready", "phase": "active",
    })
    _install_create_seams(vmctl, monkeypatch, cfg)

    with pytest.raises(RuntimeError, match="vm state already exists in zone=active for name=vm1"):
        vmctl.create_vm(_create_args("vm1"))


def test_a_create_may_reuse_the_name_of_a_deleted_vm(vmctl, sandbox, monkeypatch, cfg):
    """A deleted VM does not hold its name: a later VM is a different entity."""
    _write(vmctl, "deleted", "vm1-20260101-000000", {
        "vm_name": "vm1", "state_uuid": OTHER_UUID, "status": "deleted", "phase": "deleted",
    })
    _install_create_seams(vmctl, monkeypatch, cfg)

    vmctl.create_vm(_create_args("vm1"))

    assert (vmctl.STATE / "active" / "vm1.json").exists()
    assert len(_state_files(vmctl)) == 2


# --- the quota counts entities, not files -------------------------------------


def test_a_legacy_duplicate_pair_is_one_entity(vmctl, sandbox):
    _write(vmctl, "pending", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "disk_cloned",
    })
    _write(vmctl, "failed", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "failed",
    })

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "failed"
    # A failed create holds no VM slot, exactly as the failed zone never did:
    # the stale pending record must not consume a slot of its own.
    assert vmctl._count_quota_entities() == 0


def test_the_quota_counts_every_entity_once(vmctl, sandbox):
    _write(vmctl, "pending", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "disk_cloned",
    })
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "ready", "phase": "active",
    })

    assert len(vmctl._canonical_entities()) == 1
    assert vmctl._count_quota_entities() == 1


def test_the_quota_counts_every_active_vm_once(vmctl, sandbox):
    for name in ("vm1", "vm2"):
        _write(vmctl, "active", name, {
            "vm_name": name, "state_uuid": f"u-{name}", "status": "ready", "phase": "active",
        })
    _write(vmctl, "deleted", "vm3-20260101-000000", {
        "vm_name": "vm3", "state_uuid": "u-vm3", "status": "deleted", "phase": "deleted",
    })

    assert vmctl._count_quota_entities() == 2


# --- the recovery takes the per-VM lock ---------------------------------------


def test_recover_holds_the_per_vm_lock_while_it_works(vmctl, sandbox, monkeypatch, cfg):
    _write(vmctl, "failed", "vm1", _failed_record())
    _install_recover_seams(vmctl, monkeypatch, cfg)

    acquired = []
    original_acquire = vmctl.acquire_flock

    @contextlib.contextmanager
    def recording_acquire(path):
        acquired.append(str(path))
        with original_acquire(path):
            yield

    monkeypatch.setattr(vmctl, "acquire_flock", recording_acquire)

    def check_lock(env, vm_name):
        lock_path = vmctl.LOCKS / "vm" / f"{vm_name}.lock"
        assert lock_path.exists(), "the per-VM lock was not taken"
        with open(lock_path, "a+", encoding="utf-8") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "00:0c:29:aa:bb:cc"
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        raise AssertionError("the per-VM lock was not held while the VM was reconciled")

    monkeypatch.setattr(vmctl, "_refresh_mac_from_esxi", check_lock)

    vmctl.recover_vm(_recover_args(apply=True))

    assert str(vmctl.LOCKS / "vm" / "vm1.lock") in acquired
