"""The `vmctl reconcile` command.

The reconciliation of the datastore artifacts of a failed create had no
command: a failed create could never be reconciled by an operator, and every
failed create of an earlier release stayed `manual_review` with its name held
for good.

`vmctl reconcile` reports what it would do, `vmctl reconcile --apply` does
it, and `vmctl reconcile --vm <name>` limits it to one VM. The report has the
shape of the recovery's: the actions, one per create that was considered.
The command exits 0 when it completed, also when it reported a create for
manual review.
"""
import json
import os
import pathlib
import subprocess
import sys

from test_vmctl_delete_transitions import FakeHelper

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VMCTL_PATH = REPO_ROOT / "bin" / "vmctl"
BIN_DIR = REPO_ROOT / "bin"

UUID = "11111111-2222-3333-4444-555555555555"
TOMBSTONE = "vm1-20260101-000000"


def _failed_record(vm_name="vm1", stage="disk_cloned", **overrides):
    """The record a failed create leaves behind."""
    record = {
        "vm_name": vm_name,
        "hostname": vm_name,
        "state_uuid": UUID,
        "instance_id": f"vmctl-{vm_name}-11111111",
        "template": "alma10",
        "template_datastore": "datastore1",
        "target_datastore": "datastore1",
        "datastore": "datastore1",
        "vm_dir": f"/vmfs/volumes/datastore1/{vm_name}",
        "vmx_path": f"/vmfs/volumes/datastore1/{vm_name}/{vm_name}.vmx",
        "mac": None,
        "vmid": None,
        "ip": None,
        "status": stage,
        "last_stage": stage,
        "phase": "failed",
        "last_error": "ESXi helper clone-disk failed: injected",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
        "vm_dir_origin": "created",
    }
    record.update(overrides)
    return record


def _write(vmctl, zone, filename, record):
    """Write a state record into a zone and return its path."""
    path = vmctl.STATE / zone / f"{filename}.json"
    vmctl.json_write_atomic(path, record)
    return path


def _probe(vm_name="vm1", dir="1", vmx="0", vmdk="1", flat="1", registered="0"):
    """The line the ESXi helper's `probe-vm` reports."""
    return (
        f"ds=datastore1 vm={vm_name} dir={dir} vmx={vmx} vmdk={vmdk} flat={flat} "
        f"registered={registered}\n"
    ).encode("utf-8")


def _install_seams(vmctl, monkeypatch, cfg, helper):
    """Replace every seam the reconciliation reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    return helper


def _run_cli(vmctl, monkeypatch, capsys, argv):
    """Run the CLI with the given arguments; return its exit status and output."""
    monkeypatch.setattr(sys, "argv", ["vmctl", *argv])
    status = 0
    try:
        vmctl.main()
    except SystemExit as exc:
        status = exc.code if isinstance(exc.code, int) else 1
    return status, capsys.readouterr().out


# --- the command reports what it would do -------------------------------------


def test_the_reconcile_command_reports_without_acting(vmctl, sandbox, monkeypatch, cfg, capsys):
    """Without `--apply` the command reports and touches nothing."""
    _write(vmctl, "failed", "vm1", _failed_record())
    helper = FakeHelper(stdout={"probe-vm": _probe()})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    status, out = _run_cli(vmctl, monkeypatch, capsys, ["reconcile"])

    report = json.loads(out)
    assert status == 0
    assert report["dry_run"] is True
    assert [a["action"] for a in report["actions"]] == ["reconcile_failed_create"]
    # Nothing was moved and the record of the create is still there.
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_the_reconcile_command_with_apply_relocates_the_artifacts(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """With `--apply` the artifacts are moved into the tombstone area."""
    _write(vmctl, "failed", "vm1", _failed_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(), "soft-delete": b"status=moved\n"})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    status, out = _run_cli(vmctl, monkeypatch, capsys, ["reconcile", "--apply"])

    report = json.loads(out)
    assert status == 0
    assert report["dry_run"] is False
    assert [a["action"] for a in report["actions"]] == ["reconcile_failed_create"]
    assert report["actions"][0]["result"] == "relocated"
    assert helper.commands() == ["probe-vm", "soft-delete"]
    # The artifacts were moved, not deleted, and the record is retired.
    assert (vmctl.STATE / "deleted" / f"{report['actions'][0]['deleted_name']}.json").exists()
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_reconcile_command_limits_itself_to_one_vm(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """`--vm` limits the reconciliation to one VM name."""
    _write(vmctl, "failed", "vm1", _failed_record())
    _write(vmctl, "failed", "vm2", _failed_record(vm_name="vm2"))
    helper = FakeHelper(stdout={"probe-vm": _probe()})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    status, out = _run_cli(vmctl, monkeypatch, capsys, ["reconcile", "--vm", "vm2"])

    report = json.loads(out)
    assert status == 0
    assert [a["vm_name"] for a in report["actions"]] == ["vm2"]


def test_the_reconcile_command_exits_zero_for_a_manual_review(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A create that cannot be reconciled is reported, and the command succeeds."""
    _write(vmctl, "failed", "vm1", _failed_record(vm_dir_origin="preexisting"))
    helper = FakeHelper(stdout={"probe-vm": _probe(vmx="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    status, out = _run_cli(vmctl, monkeypatch, capsys, ["reconcile", "--apply"])

    report = json.loads(out)
    assert status == 0
    assert [a["action"] for a in report["actions"]] == ["manual_review"]
    # The record of the create is kept: nothing was moved and nothing was
    # deleted.
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert helper.commands() == ["probe-vm"]


def test_the_reconcile_command_is_in_the_help():
    """The command must be discoverable."""
    completed = subprocess.run(
        [sys.executable, str(VMCTL_PATH), "--help"],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(BIN_DIR)},
    )

    assert completed.returncode == 0, completed.stderr
    assert "reconcile" in completed.stdout
