"""The reading of a legacy record whose file name ends in `.purged`.

A purge receipt is stored as `failed/<tombstone>.purged.json`, and the record
of a failed create of a VM that is literally named `*.purged` is stored under
the very same name. The name of the file alone cannot tell the two apart: a
receipt is history, a failed create is a current phase that holds the name of
the VM.

The record itself decides. A receipt holds the tombstone it replaced, and the
record of a failed create holds the name of the VM.
"""
import argparse

import pytest

# The create seams and the arguments of the create path are the ones of the
# canonical state model suite, so that the two suites cannot drift apart.
from test_vmctl_state_model import _create_args, _install_create_seams

UUID = "11111111-2222-3333-4444-555555555555"
OTHER_UUID = "99999999-8888-7777-6666-555555555555"
TOMBSTONE = "vm1-20260101-000000"


def _write(vmctl, zone, filename, record):
    """Write a state record into a zone and return its path."""
    path = vmctl.STATE / zone / f"{filename}.json"
    vmctl.json_write_atomic(path, record)
    return path


def _legacy_failed_create(vm_name):
    """The record of a failed create, as an earlier release wrote it.

    The record carries no `phase` field, so its phase is read through its
    zone and its status.
    """
    return {
        "vm_name": vm_name,
        "state_uuid": UUID,
        "status": "disk_cloned",
        "last_error": "ESXi helper clone-disk failed: injected",
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "vm_dir": f"/vmfs/volumes/datastore1/{vm_name}",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }


def _legacy_receipt(vm_name="vm1", deleted_name=TOMBSTONE, **overrides):
    """The receipt of a purge, as an earlier release wrote it.

    The record carries no `phase` field, so its phase is read through its
    zone and its status.
    """
    record = {
        "vm_name": vm_name,
        "state_uuid": OTHER_UUID,
        "status": "purged",
        "deleted_name": deleted_name,
        "deleted_path": f"/vmfs/volumes/datastore1/_deleted/{deleted_name}",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:10Z",
    }
    record.update(overrides)
    return record


# --- the failed create is not a receipt ---------------------------------------


def test_a_legacy_failed_create_of_a_dotted_name_is_not_read_as_a_receipt(
    vmctl, sandbox,
):
    """The record of a failed create stays a failed record."""
    _write(vmctl, "failed", "foo.purged", _legacy_failed_create("foo.purged"))

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "failed"
    assert entities[0]["zone"] == "failed"


def test_the_name_of_a_legacy_failed_create_is_held(vmctl, sandbox, monkeypatch, cfg):
    """A failed create holds the name of the VM: a later VM may not take it."""
    _write(vmctl, "failed", "foo.purged", _legacy_failed_create("foo.purged"))
    _install_create_seams(vmctl, monkeypatch, cfg)

    with pytest.raises(
        RuntimeError, match="vm state already exists in zone=failed for name=foo.purged"
    ):
        vmctl.create_vm(_create_args("foo.purged"))


def test_a_legacy_failed_create_of_a_dotted_name_is_reconciled(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The record is one of the phases the reconciliation looks at."""
    _write(vmctl, "failed", "foo.purged", _legacy_failed_create("foo.purged"))
    _install_create_seams(vmctl, monkeypatch, cfg)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=False)

    assert [a["vm_name"] for a in actions] == ["foo.purged"]
    assert actions[0]["phase"] == "failed"


def test_a_purge_does_not_report_a_legacy_failed_create_as_purged(
    vmctl, sandbox, monkeypatch, cfg,
):
    """`vmctl purge` must not report a VM that was never deleted as purged."""
    _write(vmctl, "failed", "foo.purged", _legacy_failed_create("foo.purged"))
    _install_create_seams(vmctl, monkeypatch, cfg)

    with pytest.raises(RuntimeError, match="deleted tombstone not found"):
        vmctl.purge_vm(argparse.Namespace(name="foo.purged"))


# --- a genuine receipt is still a receipt -------------------------------------


def test_a_legacy_purge_receipt_is_still_read_as_a_receipt(vmctl, sandbox):
    """The receipt of an earlier release stays history."""
    _write(vmctl, "failed", f"{TOMBSTONE}.purged", _legacy_receipt())

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "purged"


def test_a_legacy_purge_receipt_without_a_status_is_still_read_as_a_receipt(
    vmctl, sandbox,
):
    """The tombstone the record holds identifies the receipt."""
    record = _legacy_receipt()
    del record["status"]
    _write(vmctl, "failed", f"{TOMBSTONE}.purged", record)

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "purged"


def test_a_purge_receipt_of_a_dotted_tombstone_is_still_read_as_a_receipt(
    vmctl, sandbox,
):
    """The name of the tombstone decides, not the name of the file."""
    _write(
        vmctl, "failed", "vm1.purged.purged",
        _legacy_receipt(vm_name="vm1.purged", deleted_name="vm1.purged"),
    )

    entities = vmctl._canonical_entities()

    assert len(entities) == 1
    assert entities[0]["phase"] == "purged"
