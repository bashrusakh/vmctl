"""The reconciliation of the datastore artifacts of a failed create.

A create that fails after the VM directory was created leaves the artifacts
of the provisioning on the datastore: the directory, the cloned disk and the
VMX. The failed record says how far the create got. The reconciliation finds
those artifacts, decides whether they belong to the failed create, and moves
the ones that do into the tombstone area - it never deletes them, that stays
with `vmctl purge`.

The defects covered here (issue #26):

* the artifacts of a failed create were left on the datastore and nothing
  ever found them: the recovery only scans the registered VMs, so an
  unregistered directory or disk of an interrupted create stayed invisible;
* an artifact whose ownership cannot be proven must not be moved and must
  not be deleted: it is reported for manual review and its failed record is
  kept;
* the failed record must never be retired before the tombstone exists, and
  it must survive a failure of the tombstone write.

The ESXi helper is replaced by the fake of the delete-transition suite, so no
host is needed.
"""
import argparse
import json
import pathlib

import pytest

from test_vmctl_delete_transitions import FakeHelper

UUID = "11111111-2222-3333-4444-555555555555"
TOMBSTONE = "vm1-20260101-000000"


# --- the state ----------------------------------------------------------------


def _failed_record(stage="disk_cloned", origin="created", **overrides):
    """The record a failed create leaves behind.

    `origin` is the ownership evidence the create collected: the VM
    directory did not exist before the create started (`created`), it did
    exist (`preexisting`), the create could not tell (`unknown`), or the
    record was written before the evidence existed (None).
    """
    record = {
        "vm_name": "vm1",
        "hostname": "vm1",
        "state_uuid": UUID,
        "instance_id": "vmctl-vm1-11111111",
        "template": "alma10",
        "template_datastore": "datastore1",
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "vm_dir": "/vmfs/volumes/datastore1/vm1",
        "vmx_path": "/vmfs/volumes/datastore1/vm1/vm1.vmx",
        "mac": None,
        "vmid": None,
        "ip": None,
        "status": stage,
        "last_stage": stage,
        "phase": "failed",
        "last_error": "ESXi helper clone-disk failed: injected",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }
    if origin is not None:
        record["vm_dir_origin"] = origin
    record.update(overrides)
    return record


def _write(vmctl, zone, filename, record):
    """Write a state record into a zone and return its path."""
    path = vmctl.STATE / zone / f"{filename}.json"
    vmctl.json_write_atomic(path, record)
    return path


def _read(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


# --- the host -----------------------------------------------------------------


def _probe(dir="1", vmx="0", vmdk="0", flat="0", registered="0"):
    """The line the ESXi helper's `probe-vm` reports."""
    return (
        f"ds=datastore1 vm=vm1 dir={dir} vmx={vmx} vmdk={vmdk} flat={flat} "
        f"registered={registered}\n"
    ).encode("utf-8")


def _install_seams(vmctl, monkeypatch, cfg, helper):
    """Replace every seam the reconciliation reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    return helper


def _create_args(name="vm1", **overrides):
    args = argparse.Namespace(
        name=name, hostname=None, template="alma10", cpu=2, ram_mb=1024,
        disk_gb=20, network=None, datastore=None, user="hermes",
        ssh_key_file="/nonexistent/key.pub", ip="dhcp", gateway=None, dns=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _install_create_seams(vmctl, monkeypatch, cfg, helper):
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
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    return helper


# --- the artifacts of a failed create are relocated ----------------------------


def test_the_artifacts_of_a_failed_create_after_the_mkdir_are_relocated(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that failed right after the mkdir left a directory behind."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="dir_created"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert actions[0]["result"] == "relocated"
    assert actions[0]["reason"] == "owned_artifacts_relocated"
    # The artifacts were moved into the tombstone area, not deleted.
    assert helper.commands() == ["probe-vm", "soft-delete"]
    assert helper.calls[1][0] == [
        "soft-delete", "datastore1", "vm1", actions[0]["deleted_name"]
    ]
    # The tombstone exists and the failed record is gone.
    tombstone = vmctl.STATE / "deleted" / f"{actions[0]['deleted_name']}.json"
    assert tombstone.exists()
    assert _read(tombstone)["phase"] == "deleted"
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_artifacts_of_a_failed_create_after_the_disk_clone_are_relocated(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that failed after the clone left a directory and a disk."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert actions[0]["result"] == "relocated"
    assert helper.commands() == ["probe-vm", "soft-delete"]
    assert (vmctl.STATE / "deleted" / f"{actions[0]['deleted_name']}.json").exists()
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_artifacts_of_a_failed_create_after_the_vmx_upload_are_relocated(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that failed after the VMX upload left a complete directory."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="vmx_generated"))
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")}
    )
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert actions[0]["result"] == "relocated"
    assert helper.commands() == ["probe-vm", "soft-delete"]
    assert (vmctl.STATE / "deleted" / f"{actions[0]['deleted_name']}.json").exists()
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_failed_create_after_the_register_does_not_destroy_the_vm(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A registered VM is a VM, not a leftover: it is not touched."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="registered", vmid=42))
    helper = FakeHelper(
        stdout={
            "probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1", registered="1")
        }
    )
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "registered_vm_present"
    # Nothing was moved, and the record of the VM is kept.
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_the_reconciliation_never_deletes_anything_on_the_datastore(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The only destructive step stays with `vmctl purge`."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert "purge" not in helper.commands()
    assert helper.commands() == ["probe-vm", "soft-delete"]


def test_the_tombstone_of_a_reconciled_create_can_be_purged(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The relocated artifacts are removed by the operator, not by the tool."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)
    deleted_name = actions[0]["deleted_name"]

    vmctl.purge_vm(argparse.Namespace(name=deleted_name))

    assert helper.commands()[-1] == "purge"
    assert not (vmctl.STATE / "deleted" / f"{deleted_name}.json").exists()


def test_a_reconciled_create_releases_the_name_of_the_vm(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The name of a VM whose artifacts were reconciled can be used again."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    entity = vmctl._canonical_by_name(vmctl._canonical_entities(), "vm1")
    assert entity["phase"] == "deleted"
    assert entity["phase"] not in vmctl.CURRENT_PHASES


# --- the ownership rule -------------------------------------------------------


def test_a_legacy_failed_record_is_reported_and_left_untouched(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A record of an earlier release cannot prove that it owns the artifacts.

    Its create ran against a helper that adopted an existing directory
    instead of creating it, so the directory may be somebody else's.
    """
    record = _failed_record(stage="disk_cloned", origin=None)
    # The status of a record written before the stage existed.
    record["status"] = "failed"
    record.pop("last_stage")
    _write(vmctl, "failed", "vm1", record)
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "legacy_record_ownership_unproven"
    # The artifact was not touched and the record is kept.
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_a_directory_that_existed_before_the_create_is_not_moved(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that adopted an existing directory does not own it."""
    _write(
        vmctl, "failed", "vm1",
        _failed_record(stage="dir_created", origin="preexisting"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "directory_preexisting_ownership_unproven"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_create_without_ownership_evidence_is_not_moved(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that could not tell whether the directory existed owns nothing."""
    _write(
        vmctl, "failed", "vm1",
        _failed_record(stage="dir_created", origin="unknown"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "ownership_evidence_missing"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_registered_vm_is_reported_even_when_the_stage_is_before_the_registration(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The host wins over the stage: a registered VM is not moved."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="vmx_generated"))
    helper = FakeHelper(
        stdout={
            "probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1", registered="1")
        }
    )
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "registered_vm_present"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_an_unknown_registration_state_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """An unreadable inventory means the VM may be registered: nothing moves."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1", registered="unknown")}
    )
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "registration_unknown"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_directory_that_holds_a_vmx_the_create_did_not_upload_is_not_moved(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A VMX that is there before the create uploaded one is foreign content."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="dir_created"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "artifact_shape_unexpected"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_failed_record_that_cannot_be_probed_is_kept(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A probe that cannot be run leaves the record alone."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(fail_on={"probe-vm": "ESXi helper probe-vm failed: injected"})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "probe_failed"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_an_incomplete_failed_record_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A record without a datastore has nothing to reconcile."""
    record = _failed_record(stage="disk_cloned")
    record.pop("vm_dir")
    _write(vmctl, "failed", "vm1", record)
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "failed_record_incomplete"
    assert helper.commands() == []
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_failed_record_that_points_outside_its_datastore_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The directory of the record has to be the directory of the VM."""
    record = _failed_record(stage="disk_cloned")
    record["vm_dir"] = "/vmfs/volumes/datastore2/other"
    _write(vmctl, "failed", "vm1", record)
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "unsafe_vm_path"
    assert helper.commands() == []
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_failed_record_with_an_unsafe_name_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A name that is not a safe path leaf is never used as one."""
    record = _failed_record(stage="disk_cloned", vm_name="../escape")
    _write(vmctl, "failed", "vm1", record)
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "unsafe_vm_name"
    assert helper.commands() == []
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_reconciliation_can_be_limited_to_one_vm(vmctl, sandbox, monkeypatch, cfg):
    """Only the failed create of the named VM is reconciled."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    _write(
        vmctl, "failed", "vm2",
        _failed_record(stage="disk_cloned", vm_name="vm2", state_uuid="u-vm2",
                       vm_dir="/vmfs/volumes/datastore1/vm2",
                       vmx_path="/vmfs/volumes/datastore1/vm2/vm2.vmx"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True, vm="vm1")

    assert [a["vm_name"] for a in actions] == ["vm1"]
    assert (vmctl.STATE / "failed" / "vm2.json").exists()


# --- nothing to reconcile -----------------------------------------------------


def test_a_failed_record_without_a_directory_has_nothing_to_clean_up(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that never created the directory leaves nothing behind."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="creating"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="0")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["retire_failed_record"]
    assert actions[0]["reason"] == "nothing_to_reconcile"
    assert actions[0]["result"] == "retired"
    assert helper.commands() == ["probe-vm"]
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_directory_that_a_create_never_created_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A directory that is there although the create never made one is not ours."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="creating"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "dir_present_without_creation"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_vm_that_is_not_failed_is_not_reconciled(
    vmctl, sandbox, monkeypatch, cfg,
):
    """Only the failed creates are reconciled."""
    _write(
        vmctl, "active", "vm1",
        _failed_record(stage="ready", phase="active", status="ready"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert actions == []
    assert helper.calls == []
    assert (vmctl.STATE / "active" / "vm1.json").exists()


# --- the order of the steps ---------------------------------------------------


def test_the_tombstone_exists_before_the_failed_record_is_retired(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A crash between the two leaves the tombstone as the canonical record."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="dir_created"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)
    writes = []
    real = vmctl.json_write_atomic

    def guarded(path, obj):
        path = pathlib.Path(path)
        writes.append((path.parent.name, (vmctl.STATE / "failed" / "vm1.json").exists()))
        real(path, obj)

    monkeypatch.setattr(vmctl, "json_write_atomic", guarded)

    vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    # The tombstone is written while the failed record is still there.
    assert writes[-1] == ("deleted", True)
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_failed_record_survives_a_failure_of_the_tombstone_write(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A tombstone that cannot be written keeps the record of the VM."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="dir_created"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)
    real = vmctl.json_write_atomic

    def guarded(path, obj):
        path = pathlib.Path(path)
        if path.parent.name == "deleted":
            raise RuntimeError("state write failed: injected")
        real(path, obj)

    monkeypatch.setattr(vmctl, "json_write_atomic", guarded)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "tombstone_write_failed"
    # The record of the VM is kept, and it says where the artifacts went.
    record = _read(vmctl.STATE / "failed" / "vm1.json")
    assert record["phase"] == "failed"
    assert record["reconcile_deleted_name"]
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_the_failed_record_survives_a_failure_of_the_move(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A move that fails keeps the record and reports the failure."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")},
        fail_on={"soft-delete": "ESXi helper soft-delete failed: injected"},
    )
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "soft_delete_failed"
    assert "injected" in actions[0]["error"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


# --- the reconciliation is idempotent -----------------------------------------


def test_the_reconciliation_is_idempotent(vmctl, sandbox, monkeypatch, cfg):
    """A second run finds nothing left to reconcile."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    first = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)
    assert [a["action"] for a in first] == ["reconcile_failed_create"]

    second = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert second == []
    assert len(list((vmctl.STATE / "deleted").glob("*.json"))) == 1
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_reconciliation_after_a_dropped_connection_finishes_the_move(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A retry moves the directory to the tombstone of the first attempt."""
    record = _failed_record(stage="disk_cloned")
    record["reconcile_deleted_name"] = TOMBSTONE
    record["reconcile_deleted_path"] = f"/vmfs/volumes/datastore1/_deleted/{TOMBSTONE}"
    _write(vmctl, "failed", "vm1", record)
    # The directory is gone: the move of the first attempt happened.
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="0", vmdk="0", flat="0")},
    )
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert actions[0]["deleted_name"] == TOMBSTONE
    assert actions[0]["result"] == "relocated"
    # The tombstone of the first attempt is the record of the VM now.
    tombstone = vmctl.STATE / "deleted" / f"{TOMBSTONE}.json"
    assert tombstone.exists()
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_reconciliation_leaves_one_record_for_the_entity(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The stale half of the create that an earlier release left is retired too."""
    _write(
        vmctl, "pending", "vm1",
        _failed_record(stage="creating", phase="creating", status="creating"),
    )
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    files = sorted(
        path
        for zone in vmctl.STATE_ZONES
        for path in (vmctl.STATE / zone).glob("*.json")
    )
    assert len(files) == 1
    assert files[0].parent.name == "deleted"


def test_a_dry_run_reports_without_acting(vmctl, sandbox, monkeypatch, cfg):
    """Without `apply` the reconciliation only reports what it would do."""
    _write(vmctl, "failed", "vm1", _failed_record(stage="disk_cloned"))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=False)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert "result" not in actions[0]
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


# --- the create records the ownership evidence --------------------------------


def test_the_create_records_that_it_created_the_vm_directory(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The ownership evidence of the reconciliation is collected by the create."""
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="0")},
        fail_on={"clone-disk": "ESXi helper clone-disk failed: injected"},
    )
    _install_create_seams(vmctl, monkeypatch, cfg, helper)

    with pytest.raises(RuntimeError):
        vmctl.create_vm(_create_args("vm1"))

    record = _read(vmctl.STATE / "failed" / "vm1.json")
    assert record["phase"] == "failed"
    assert record["last_stage"] == "dir_created"
    assert record["vm_dir_origin"] == "created"
    # The directory was probed before it was created.
    assert helper.commands()[:2] == ["probe-vm", "mkdir-vm"]


def test_the_create_records_a_directory_that_existed_before_it_started(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that found the directory already there does not own it."""
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="1")},
        fail_on={"mkdir-vm": "ESXi helper mkdir-vm failed: vm dir already exists"},
    )
    _install_create_seams(vmctl, monkeypatch, cfg, helper)

    with pytest.raises(RuntimeError):
        vmctl.create_vm(_create_args("vm1"))

    record = _read(vmctl.STATE / "failed" / "vm1.json")
    assert record["vm_dir_origin"] == "preexisting"


def test_the_create_records_that_it_could_not_tell_whether_the_directory_existed(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A helper that cannot answer the probe leaves the ownership unproven."""
    helper = FakeHelper(
        stdout={},
        fail_on={"probe-vm": "ESXi helper probe-vm failed: injected"},
    )
    _install_create_seams(vmctl, monkeypatch, cfg, helper)

    with pytest.raises(RuntimeError):
        vmctl.create_vm(_create_args("vm1"))

    record = _read(vmctl.STATE / "failed" / "vm1.json")
    assert record["vm_dir_origin"] == "unknown"
