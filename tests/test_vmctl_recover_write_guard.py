"""The write guard of the recovery.

The recovery reconciles a VM of the host with the state store: it writes the
record of the VM at `active/<name>.json`, under the name of the VM. That path
is not free for every phase that holds the name: a record in the `deleting`
phase lives in the active zone, at the very path the recovery writes.

The defect covered here: the name guard of the recovery only knew the
`active` phase, so a record in the `deleting` phase whose `state_uuid` is not
the one of the guestinfo marker was overwritten. The record of the
interrupted delete was lost with its tombstone name, the VM was resurrected
as active, and the delete could never converge: the next delete computed a
new tombstone name, the helper found neither the source nor the tombstone,
and the data on the datastore became unreachable for the tool.

The guard is a property of the path, not of the phase: the recovery never
writes over a record that belongs to another entity, and it establishes that
the path is free again right before it writes.
"""
import argparse
import json
import subprocess

import pytest

from test_vmctl_delete_transitions import (
    FakeGovc,
    FakeHelper,
    TOMBSTONE,
    UUID,
    _deleting_record,
    _helper_failure,
    _install_seams,
    _recover_args,
    _write,
)

# The `state_uuid` of the guestinfo marker of the VM on the host. It is not
# the one of the record in the state store: the two are different entities.
MARKER_UUID = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"


def _marker_blob(state_uuid=MARKER_UUID, vm_name="vm1"):
    return (
        "guestinfo.vmctl.managed: true\n"
        "guestinfo.vmctl.owner: hermes\n"
        f"guestinfo.vmctl.name: {vm_name}\n"
        f"guestinfo.vmctl.state_uuid: {state_uuid}\n"
        f"guestinfo.vmctl.instance_id: vmctl-{vm_name}-11111111\n"
    )


def _inventory(vm_name="vm1"):
    return (
        "Vmid   Name   Annotation\n"
        f"42     {vm_name}    [datastore1] {vm_name}/{vm_name}.vmx\n"
    ).encode("utf-8")


def _install(vmctl, monkeypatch, cfg, stdout=None, marker=None):
    """The seams of the recovery, with a host that knows the VM."""
    helper = FakeHelper(stdout=stdout if stdout is not None else {
        "getallvms": _inventory(),
        "probe-vm": b"ds=datastore1 vm=vm1 dir=0 vmx=0 vmdk=0 flat=0 registered=0\n",
        "soft-delete": b"status=moved\n",
    })
    govc = FakeGovc(stdout={"vm.info": marker if marker is not None else _marker_blob(),
                            "vm.ip": "10.0.0.5\n"})
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)
    return helper, govc


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _actions(capsys):
    return json.loads(capsys.readouterr().out)["actions"]


# --- the record of an interrupted delete is not overwritten --------------------


def test_the_recovery_does_not_overwrite_a_deleting_record_with_another_uuid(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A record of another entity is never overwritten, whatever its phase."""
    _write(vmctl, "active", "vm1", _deleting_record(state_uuid=UUID, stage="unregistered"))
    helper, _govc = _install(vmctl, monkeypatch, cfg)
    # The delete cannot converge, so the record it left behind stays there
    # and can be looked at.
    helper.fail_on["soft-delete"] = _helper_failure("soft-delete", "vm dir not found")

    vmctl.recover_vm(_recover_args(apply=True))
    actions = _actions(capsys)

    # The conflict is reported, not resolved by overwriting the record.
    manual = [a for a in actions if a["action"] == "manual_review"]
    assert manual, actions
    assert manual[0]["reason"] == "state_uuid_mismatch_with_target_record"
    assert manual[0]["phase"] == "deleting"
    assert manual[0]["record_state_uuid"] == UUID
    assert not any(a["action"] == "restore_active_from_marker" for a in actions)

    # The record of the interrupted delete is still there, with everything it
    # says about the delete.
    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "deleting"
    assert record["status"] == "unregistered"
    assert record["state_uuid"] == UUID
    assert record["deleted_name"] == TOMBSTONE
    assert record["deleted_path"]


def test_the_recovery_continues_the_interrupted_delete_after_it_refuses_the_write(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The refused write does not stop the recovery from finishing the delete."""
    _write(vmctl, "active", "vm1", _deleting_record(state_uuid=UUID, stage="unregistered"))
    _install(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = _actions(capsys)

    # The delete pass of the recovery still finds the record it has to
    # continue, and it converges to the tombstone name the delete decided.
    resumed = [a for a in actions if a["action"] == "resume_delete"]
    assert resumed, actions
    assert resumed[0]["deleted_name"] == TOMBSTONE
    assert resumed[0]["result"] == "deleted"

    # The tombstone is the one the record named, not a new one.
    assert (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


def test_the_recovery_does_not_overwrite_a_failed_record_of_another_uuid(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The guard is a property of the path, not of the `deleting` phase."""
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "failed", "phase": "failed",
        "updated_at": "2026-01-01T00:00:00Z",
    })
    _install(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = _actions(capsys)

    manual = [a for a in actions if a["action"] == "manual_review"]
    assert manual, actions
    assert manual[0]["reason"] == "state_uuid_mismatch_with_target_record"
    assert _read(vmctl.STATE / "active" / "vm1.json")["state_uuid"] == UUID


def test_the_guard_reports_a_record_it_cannot_read_as_a_conflict(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A record that cannot be read is not proof of anything: it is kept."""
    path = vmctl.STATE / "active" / "vm1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    conflict = vmctl._target_record_conflict(path, MARKER_UUID, "vm1", 42)

    assert conflict is not None
    assert conflict["action"] == "manual_review"
    assert conflict["reason"] == "state_uuid_mismatch_with_target_record"
    assert conflict["error"]
    assert path.read_text(encoding="utf-8") == "{not json"


# --- the paths that stay the way they were ------------------------------------


def test_the_recovery_does_not_overwrite_an_active_record_of_another_uuid(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A live VM of that name is reconciled already: the recovery skips it."""
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": UUID, "status": "ready", "phase": "active",
        "updated_at": "2026-01-01T00:00:00Z",
    })
    _install(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = _actions(capsys)

    assert actions[0]["action"] == "skip"
    assert actions[0]["reason"] == "already_active"
    assert _read(vmctl.STATE / "active" / "vm1.json")["state_uuid"] == UUID


def test_the_recovery_replaces_the_record_of_the_entity_it_reconciles(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The record of the entity itself is not a conflict: it is replaced."""
    _write(vmctl, "active", "vm1", {
        "vm_name": "vm1", "state_uuid": MARKER_UUID, "status": "failed", "phase": "failed",
        "template": "alma10", "updated_at": "2026-01-01T00:00:00Z",
    })
    _install(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = _actions(capsys)

    assert actions[0]["action"] == "restore_active_from_marker"
    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "active"
    assert record["state_uuid"] == MARKER_UUID
    # The useful content of the replaced record is carried over.
    assert record["template"] == "alma10"


# --- the path is established free right before the write ----------------------


def test_the_recovery_refuses_to_write_when_the_path_is_taken_after_the_check(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The path is read again before the write, not only before it starts."""
    _install(vmctl, monkeypatch, cfg)

    # The record appears while the recovery is talking to the host: the
    # write must not overwrite it.
    def take_the_path(env, op, args):
        _write(vmctl, "active", "vm1", {
            "vm_name": "vm1", "state_uuid": UUID, "status": "deleting", "phase": "deleting",
            "deleted_name": TOMBSTONE, "updated_at": "2026-01-01T00:00:00Z",
        })
        return subprocess.CompletedProcess(args=list(args), returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(vmctl, "_govc_checked", take_the_path)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = _actions(capsys)

    manual = [a for a in actions if a["action"] == "manual_review"]
    assert manual, actions
    assert manual[0]["reason"] == "state_uuid_mismatch_with_target_record"
    assert not any(a["action"] == "restore_active_from_marker" for a in actions)

    # The record that took the path is the one that is there.
    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "deleting"
    assert record["state_uuid"] == UUID
    assert record["deleted_name"] == TOMBSTONE


def test_the_recovery_reports_the_conflict_in_a_dry_run_without_acting(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A dry run reports the conflict and leaves the record alone."""
    _write(vmctl, "active", "vm1", _deleting_record(state_uuid=UUID, stage="unregistered"))
    _install(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=False))
    actions = _actions(capsys)

    manual = [a for a in actions if a["action"] == "manual_review"]
    assert manual, actions
    assert manual[0]["reason"] == "state_uuid_mismatch_with_target_record"
    assert not any(a["action"] == "restore_active_from_marker" for a in actions)
    assert (vmctl.STATE / "active" / "vm1.json").exists()


@pytest.mark.parametrize("apply", [True, False])
def test_the_recovery_still_restores_a_vm_whose_path_is_free(
    vmctl, sandbox, monkeypatch, cfg, capsys, apply,
):
    """The guard does not get in the way of the recovery it is there for."""
    _install(vmctl, monkeypatch, cfg)

    vmctl.recover_vm(_recover_args(apply=apply))
    actions = _actions(capsys)

    assert actions[0]["action"] == "restore_active_from_marker"
    assert not any(a["action"] == "manual_review" for a in actions)
    assert (vmctl.STATE / "active" / "vm1.json").exists() == apply


def test_the_recovery_command_keeps_its_report_shape(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The conflict is an action of the report, not a change of the report."""
    _write(vmctl, "active", "vm1", _deleting_record(state_uuid=UUID, stage="unregistered"))
    _install(vmctl, monkeypatch, cfg)
    monkeypatch.setattr("sys.argv", ["vmctl", "recover", "--apply"])

    assert vmctl.main() is None

    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is False
    assert printed["actions"][0]["action"] == "manual_review"
    assert printed["actions"][0]["reason"] == "state_uuid_mismatch_with_target_record"


def test_the_recovery_takes_the_per_vm_lock_of_the_vm_it_guards(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The guard is inside the lock, so the write cannot race a create."""
    _write(vmctl, "active", "vm1", _deleting_record(state_uuid=UUID, stage="unregistered"))
    _install(vmctl, monkeypatch, cfg)
    seen = {}
    original = vmctl._target_record_conflict

    def spy(target_path, state_uuid, vm_name, vmid):
        seen["locked"] = (vmctl.LOCKS / "vm" / "vm1.lock").exists()
        return original(target_path, state_uuid, vm_name, vmid)

    monkeypatch.setattr(vmctl, "_target_record_conflict", spy)

    vmctl.recover_vm(_recover_args(apply=True))

    assert seen["locked"] is True
