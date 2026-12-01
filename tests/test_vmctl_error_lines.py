"""Every error of the tool is one line, with the prefix of the tool.

Two defects are covered here:

* `vmctl status` of a name that is not in the state raised a `SystemExit`
  with a message of its own, so the line it printed on stderr carried no
  `vmctl: ` prefix. A script that matches on the prefix did not match this
  one line;
* a record that was corrupted by hand - a `reconcile_deleted_path` that is
  not a path at all - reached `os.path.normpath(None)` and raised a
  `TypeError` that the error handling of the tool does not catch. The run
  ended in a traceback instead of in one line.
"""
import argparse
import json

import pytest

from test_vmctl_delete_transitions import FakeHelper
from test_vmctl_output_format import run_in_a_process

UUID = "11111111-2222-3333-4444-555555555555"


# --- the error of the status --------------------------------------------------


def test_the_status_of_a_name_that_is_not_in_the_state_is_one_line(sandbox, sandbox_config):
    """The error of the status carries the prefix of the tool.

    The run happens in a process of its own, because the error of the tool is
    printed by its own top level.
    """
    status, out, err = run_in_a_process(sandbox, ["status", "nosuchvm"])

    assert status == 1
    assert err.strip() == "vmctl: vm not found in state"
    assert "Traceback" not in err
    assert out.strip() == ""


def test_the_status_of_a_name_that_is_not_in_the_state_raises_the_error_of_the_module(
    vmctl, sandbox,
):
    """The module raises the error it raises everywhere else."""
    with pytest.raises(RuntimeError, match="vm not found in state"):
        vmctl.status_vm(argparse.Namespace(name="nosuchvm"))


# --- a record that was corrupted by hand --------------------------------------


def _failed_record(**overrides):
    """The record a failed create leaves behind."""
    record = {
        "vm_name": "vm1",
        "hostname": "vm1",
        "state_uuid": UUID,
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "vm_dir": "/vmfs/volumes/datastore1/vm1",
        "vmx_path": "/vmfs/volumes/datastore1/vm1/vm1.vmx",
        "status": "vmx_generated",
        "last_stage": "vmx_generated",
        "phase": "failed",
        "vm_dir_origin": "created",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }
    record.update(overrides)
    return record


def _probe():
    """The line the ESXi helper's `probe-vm` reports."""
    return (
        b"ds=datastore1 vm=vm1 dir=1 vmx=1 vmdk=1 flat=1 registered=0\n"
    )


def _install_seams(vmctl, monkeypatch, cfg, helper):
    """Replace every seam the reconciliation reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    return helper


@pytest.mark.parametrize(
    "corrupted",
    [
        {"reconcile_deleted_path": None},
        {"reconcile_deleted_path": 42},
        {"reconcile_deleted_name": 42, "reconcile_deleted_path": "/x"},
        {"reconcile_deleted_name": "vm1-20260101-000000", "reconcile_deleted_path": ""},
    ],
)
def test_a_corrupted_reconcile_intent_is_a_failure_and_not_a_traceback(
    vmctl, sandbox, monkeypatch, cfg, corrupted,
):
    """A record that was corrupted by hand is reported, not raised.

    The record keeps its intent of the first attempt, but one of its halves
    is not text any more. The reconciliation reports the failure and leaves
    the record alone.
    """
    record = _failed_record(reconcile_deleted_name="vm1-20260101-000000")
    record.update(corrupted)
    vmctl.json_write_atomic(vmctl.STATE / "failed" / "vm1.json", record)
    helper = FakeHelper(stdout={"probe-vm": _probe()})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "invalid_reconcile_intent"
    assert "error" in actions[0]
    # The record of the VM is kept, and nothing was moved.
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert helper.commands() == ["probe-vm"]
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_the_tombstone_path_of_the_validator_has_to_be_text(vmctl, cfg):
    """The validator refuses a path that is not text, in the error style."""
    with pytest.raises(ValueError, match="unsafe deleted path"):
        vmctl.validate_safe_deleted_path(
            cfg, "datastore1", None, "vm1-20260101-000000"
        )
