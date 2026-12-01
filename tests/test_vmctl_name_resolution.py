"""A name never resolves to the record of another VM.

The records of the state store are named after the entity they belong to: a
live VM is stored under its own name, and a tombstone is stored under the
name of the tombstone. The name of a VM is in the record itself
(`vm_name`), and it is what a name is resolved on.

The name of the file a record is stored in was the second way to resolve a
name, and it is kept for the records of the earlier releases, which carry no
`vm_name` at all. It must not answer for the name of a tombstone file
though: the tombstone of `foo` is stored at `deleted/foo-20260101-000000.json`,
and `vmctl status foo-20260101-000000` asked for a VM of that name. It got
the tombstone of another VM, and `vmctl delete foo-20260101-000000` reported
`already_deleted` for a VM that does not exist.
"""
import argparse
import json

import pytest

from test_vmctl_delete_transitions import FakeHelper

UUID = "11111111-2222-3333-4444-555555555555"
OTHER_UUID = "99999999-8888-7777-6666-555555555555"
TOMBSTONE = "foo-20260101-000000"


def _write(vmctl, zone, filename, record):
    """Write a state record into a zone and return its path."""
    path = vmctl.STATE / zone / f"{filename}.json"
    vmctl.json_write_atomic(path, record)
    return path


def _tombstone(vm_name="foo", deleted_name=TOMBSTONE):
    """The tombstone of a deleted VM."""
    return {
        "vm_name": vm_name,
        "hostname": vm_name,
        "state_uuid": UUID,
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "status": "deleted",
        "phase": "deleted",
        "deleted_name": deleted_name,
        "deleted_path": f"/vmfs/volumes/datastore1/_deleted/{deleted_name}",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }


def _active(vm_name, state_uuid=OTHER_UUID):
    """The record of a running VM."""
    return {
        "vm_name": vm_name,
        "hostname": vm_name,
        "state_uuid": state_uuid,
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "status": "ready",
        "phase": "active",
        "ip": "10.0.0.10",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }


# --- the tombstone of a VM does not shadow the name of a VM -------------------


def test_the_tombstone_of_a_vm_does_not_answer_for_the_name_of_its_file(vmctl, sandbox):
    """The name of a tombstone file is the name of a tombstone, not of a VM."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone())

    with pytest.raises(RuntimeError, match="vm not found in state"):
        vmctl.status_vm(argparse.Namespace(name=TOMBSTONE))


def test_the_delete_of_a_name_that_is_only_a_tombstone_file_is_not_found(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A name that is not a VM is not found - it is not `already_deleted`."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone())
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)

    with pytest.raises(RuntimeError, match="vm not found in state"):
        vmctl.delete_vm(argparse.Namespace(name=TOMBSTONE))


def test_a_live_vm_of_the_name_of_a_tombstone_file_is_found(vmctl, sandbox, capsys):
    """A VM of that name is found, and the tombstone of another VM is not."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone())
    _write(vmctl, "active", TOMBSTONE, _active(TOMBSTONE))

    vmctl.status_vm(argparse.Namespace(name=TOMBSTONE))

    printed = json.loads(capsys.readouterr().out)
    assert printed["name"] == TOMBSTONE
    assert printed["phase"] == "active"


# --- the tombstone is still found under the name of the VM -------------------


def test_the_tombstone_is_still_found_under_the_name_of_the_vm(vmctl, sandbox, capsys):
    """The name of the VM still finds its tombstone."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone())

    vmctl.status_vm(argparse.Namespace(name="foo"))

    printed = json.loads(capsys.readouterr().out)
    assert printed["name"] == "foo"
    assert printed["phase"] == "deleted"
    assert printed["deleted_name"] == TOMBSTONE


def test_the_purge_of_a_tombstone_still_works(vmctl, sandbox, monkeypatch, cfg):
    """The purge finds the tombstone by the name of the tombstone.

    The purge is not a name of a VM: it is the name of the tombstone, and it
    is resolved by the tombstone lookup, not by the name of a VM.
    """
    _write(vmctl, "deleted", TOMBSTONE, _tombstone())
    helper = FakeHelper()
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))

    assert helper.commands()[-1] == "purge"
    assert not (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()


# --- the records of the earlier releases are still found ---------------------


def test_a_record_without_a_vm_name_is_still_found_by_its_file(vmctl, sandbox, capsys):
    """The fallback of the records of the earlier releases is kept."""
    record = {
        "state_uuid": UUID,
        "status": "ready",
        "phase": "active",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }
    _write(vmctl, "active", "legacyvm", record)

    vmctl.status_vm(argparse.Namespace(name="legacyvm"))

    printed = json.loads(capsys.readouterr().out)
    assert printed["name"] == "legacyvm"
    assert printed["phase"] == "active"


def test_a_record_that_names_another_vm_is_never_the_answer(vmctl, sandbox):
    """A record that names a different VM does not answer for a name."""
    _write(vmctl, "active", "other", _active("other"))

    with pytest.raises(RuntimeError, match="vm not found in state"):
        vmctl.status_vm(argparse.Namespace(name="vm1"))
