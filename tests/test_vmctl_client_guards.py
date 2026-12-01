"""The client-side guards of the reconciliation and of the helper boundary.

Three things are covered here:

* the client does not treat a missing helper status as a success: a helper
  that exits 0 without reporting an outcome it understands has not reported
  one, and the call is an error;
* the reconciliation covers a create that was killed, not only a create that
  failed: the record of an abandoned create is in the `creating` phase, and
  it was invisible until now;
* the VMX of the VM directory carries the marker of the create that wrote it:
  it tells the operator that the VMX of the directory is theirs, and it never
  proves the ownership of the directory the helper moves - a record of an
  earlier release cannot prove that, because its create adopted a directory
  that was already there.

The ESXi helper is replaced by the fake of the delete-transition suite and
govc by a fake that answers a `datastore.download` with a file, so no host is
needed.
"""
import argparse
import contextlib
import json
import pathlib
import subprocess
import threading

import pytest

from test_vmctl_delete_transitions import FakeGovc, FakeHelper

UUID = "11111111-2222-3333-4444-555555555555"
OTHER_UUID = "99999999-8888-7777-6666-555555555555"


# --- the state ----------------------------------------------------------------


def _record(vm_name="vm1", state_uuid=UUID, **overrides):
    """A state record of a create that did not finish."""
    record = {
        "vm_name": vm_name,
        "hostname": vm_name,
        "state_uuid": state_uuid,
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
        "status": "dir_created",
        "last_stage": "dir_created",
        "phase": "failed",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:05Z",
    }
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


class FakeGovcDownload(FakeGovc):
    """A fake govc that answers a `datastore.download` with a file.

    The VMX the client reads is downloaded into a local temporary file, so
    the fake writes the answer there.
    """

    def __init__(self, vmx_text=None, fail_on=()):
        super().__init__()
        self.vmx_text = vmx_text
        self.fail_on = set(fail_on)

    def __call__(self, env, args, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command in self.fail_on:
            raise RuntimeError(f"govc {command} failed: injected")
        if command == "datastore.download" and self.vmx_text is not None:
            pathlib.Path(args[-1]).write_text(self.vmx_text, encoding="utf-8")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")


def _install_seams(vmctl, monkeypatch, cfg, helper, govc=None):
    """Replace every seam the reconciliation reaches out to."""
    govc = govc or FakeGovc()
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    monkeypatch.setattr(vmctl, "run_govc", govc)
    return govc


# --- a helper that answers without an outcome ---------------------------------


class FakeSsh:
    """A fake ssh transport that answers the ESXi helper."""

    def __init__(self, stdout=b"", returncode=0, stderr=b""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return subprocess.CompletedProcess(
            args=cmd, returncode=self.returncode, stdout=self.stdout, stderr=self.stderr
        )


def _install_transport(vmctl, monkeypatch, ssh):
    """Replace the ssh transport, so that the real helper boundary runs.

    The status of the helper is checked at that boundary, so the transport
    is what has to be replaced - not the boundary itself.
    """
    real_run = subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd and cmd[0] == "ssh":
            return ssh(cmd, **kwargs)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(vmctl.subprocess, "run", fake_run)
    return ssh


SSH_ENV = {
    "ESXI_HOST": "esxi.example.test",
    "ESXI_USER": "vmctl-ssh",
    "ESXI_SSH_KEY": "/tmp/vmctl_test_key",
}


# --- a rejected guest keypair changes nothing on the host ---------------------


def test_a_rejected_guest_keypair_changes_nothing_on_esxi(vmctl, sandbox, monkeypatch, cfg):
    """A create that is refused for its keypair must not touch the host.

    The only helper call the create makes before the keypair is validated is
    the health check, and the health check of the helper does not write to
    the datastore: the helper suite proves that the preflight creates
    nothing.
    """
    calls = []

    def fake_helper(env, args, stdin=None, check=True):
        calls.append(list(args))
        return subprocess.CompletedProcess(
            args=list(args), returncode=0, stdout=b"OK\n", stderr=b""
        )

    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: dict(SSH_ENV))
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "run_esxi_helper", fake_helper)

    with pytest.raises((ValueError, RuntimeError)):
        vmctl.create_vm(argparse.Namespace(
            name="vm1", hostname=None, template="alma10", cpu=2, ram_mb=1024,
            disk_gb=20, network=None, datastore=None, user="hermes",
            ssh_key_file="/nonexistent/key.pub", ip="dhcp", gateway=None, dns=None,
        ))

    # Only the health check ran: no command that writes to the datastore.
    assert calls == [["preflight"]]
    # And no state was written.
    for zone in vmctl.STATE_ZONES:
        assert not list((vmctl.STATE / zone).glob("*.json"))


# --- the client does not treat a missing status as a success ------------------


@pytest.mark.parametrize(
    "status",
    ["moved", "already-moved"],
)
def test_a_recognised_soft_delete_status_is_accepted(vmctl, status):
    """The two statuses the helper reports for a move are accepted."""
    cp = subprocess.CompletedProcess(args=[], returncode=0, stdout=f"status={status}\n".encode(), stderr=b"")

    assert vmctl._require_helper_status(cp, "soft-delete", vmctl.HELPER_COMMAND_STATUSES["soft-delete"]) == status


@pytest.mark.parametrize(
    "stdout",
    [b"", b"\n", b"OK\n", b"status=\n", b"moved\n", b"status=deleted\n", b"status=MOVED\n"],
)
def test_an_unrecognised_status_is_an_error(vmctl, stdout):
    """A helper that does not report a status this client knows is an error."""
    cp = subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr=b"")

    with pytest.raises(RuntimeError) as excinfo:
        vmctl._require_helper_status(cp, "soft-delete", vmctl.HELPER_COMMAND_STATUSES["soft-delete"])

    message = str(excinfo.value)
    assert "ESXi helper soft-delete" in message


def test_a_missing_status_is_reported_as_such(vmctl):
    """The error names the missing outcome, not an unexpected one."""
    cp = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")

    with pytest.raises(RuntimeError) as excinfo:
        vmctl._require_helper_status(cp, "purge", vmctl.HELPER_COMMAND_STATUSES["purge"])

    assert str(excinfo.value) == "ESXi helper purge reported no status on stdout"


def test_an_unexpected_status_keeps_the_existing_message(vmctl):
    """The message of the case that already worked does not change."""
    cp = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"status=moved\n", stderr=b"")

    with pytest.raises(RuntimeError) as excinfo:
        vmctl._require_helper_status(cp, "purge", vmctl.HELPER_COMMAND_STATUSES["purge"])

    assert str(excinfo.value) == "ESXi helper purge reported an unexpected status: 'moved'"


def test_a_purge_without_a_status_is_not_a_success(vmctl, sandbox, monkeypatch, cfg):
    """A helper that exits 0 without an outcome does not purge anything.

    The receipt of the purge is the record that says that the tombstone is
    gone. It must not be written when the helper did not report that it
    removed the tombstone.
    """
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: dict(SSH_ENV))
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    _install_transport(vmctl, monkeypatch, FakeSsh(stdout=b""))
    tombstone = "vm1-20260101-000000"
    _write(
        vmctl, "deleted", tombstone,
        _record(status="deleted", phase="deleted", deleted_name=tombstone,
                deleted_path=f"/vmfs/volumes/datastore1/_deleted/{tombstone}"),
    )

    with pytest.raises(RuntimeError) as excinfo:
        vmctl.purge_vm(argparse.Namespace(name=tombstone))

    assert "reported no status" in str(excinfo.value)
    # The tombstone keeps its record: nothing is lost.
    assert (vmctl.STATE / "deleted" / f"{tombstone}.json").exists()
    assert not (vmctl.STATE / "failed" / f"{tombstone}.purged.json").exists()


def test_a_purge_with_a_recognised_status_succeeds(vmctl, sandbox, monkeypatch, cfg):
    """The purge still works when the helper reports its outcome."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: dict(SSH_ENV))
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    _install_transport(vmctl, monkeypatch, FakeSsh(stdout=b"status=purged\n"))
    tombstone = "vm1-20260101-000000"
    _write(
        vmctl, "deleted", tombstone,
        _record(status="deleted", phase="deleted", deleted_name=tombstone,
                deleted_path=f"/vmfs/volumes/datastore1/_deleted/{tombstone}"),
    )

    vmctl.purge_vm(argparse.Namespace(name=tombstone))

    assert not (vmctl.STATE / "deleted" / f"{tombstone}.json").exists()
    assert (vmctl.STATE / "failed" / f"{tombstone}.purged.json").exists()


def test_a_move_without_a_status_is_not_a_success(vmctl, sandbox, monkeypatch, cfg):
    """A delete whose move is not reported keeps the record of the VM."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: dict(SSH_ENV))
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    _install_transport(vmctl, monkeypatch, FakeSsh(stdout=b""))
    _write(
        vmctl, "active", "vm1",
        _record(status="ready", phase="active", vmid=42),
    )

    with pytest.raises(RuntimeError) as excinfo:
        vmctl.delete_vm(argparse.Namespace(name="vm1", force=True))

    assert "reported no status" in str(excinfo.value)
    # The record of the VM is kept, and it says that the delete is in flight.
    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "deleting"
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_a_probe_without_a_result_is_not_a_result(vmctl, sandbox, monkeypatch, cfg):
    """A probe that reports nothing is not a probe that found nothing."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: dict(SSH_ENV))
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    _install_transport(vmctl, monkeypatch, FakeSsh(stdout=b""))

    assert vmctl._probe_vm(dict(SSH_ENV), "datastore1", "vm1") is None


def test_a_probe_reports_its_result(vmctl, sandbox, monkeypatch, cfg):
    """A probe that answers with its key/value line is used."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: dict(SSH_ENV))
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    _install_transport(vmctl, monkeypatch, FakeSsh(stdout=_probe(dir="1", vmx="1")))

    probe = vmctl._probe_vm(dict(SSH_ENV), "datastore1", "vm1")

    assert probe["dir"] == "1"
    assert probe["vmx"] == "1"
    assert vmctl._registration_state(probe) == "unregistered"


# --- the reconciliation covers a create that was killed ------------------------


def _creating_record(**overrides):
    """The record a create that was killed leaves behind."""
    record = _record(status="dir_created", last_stage="dir_created", phase="creating")
    record["vm_dir_origin"] = "created"
    record.update(overrides)
    return record


def test_the_artifacts_of_a_killed_create_are_relocated(vmctl, sandbox, monkeypatch, cfg):
    """A create that was killed left a directory and a record behind."""
    _write(vmctl, "pending", "vm1", _creating_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert actions[0]["result"] == "relocated"
    assert actions[0]["phase"] == "creating"
    # The artifacts were moved into the tombstone area, not deleted.
    assert helper.commands() == ["probe-vm", "soft-delete"]
    assert "purge" not in helper.commands()
    tombstone = vmctl.STATE / "deleted" / f"{actions[0]['deleted_name']}.json"
    assert tombstone.exists()
    assert not (vmctl.STATE / "pending" / "vm1.json").exists()


def test_a_killed_create_releases_the_name_of_the_vm(vmctl, sandbox, monkeypatch, cfg):
    """The name of an abandoned create can be used again after the cleanup."""
    _write(vmctl, "pending", "vm1", _creating_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    entity = vmctl._canonical_by_name(vmctl._canonical_entities(), "vm1")
    assert entity["phase"] == "deleted"
    assert entity["phase"] not in vmctl.CURRENT_PHASES


def test_a_killed_create_without_proven_ownership_is_left_alone(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The record of an abandoned create is kept when the ownership is unproven."""
    _write(
        vmctl, "pending", "vm1",
        _creating_record(vm_dir_origin="preexisting"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "directory_preexisting_ownership_unproven"
    assert actions[0]["phase"] == "creating"
    # Nothing was moved and the record of the VM is kept.
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "pending" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_a_killed_create_that_left_nothing_is_retired(vmctl, sandbox, monkeypatch, cfg):
    """A create that was killed before it created the directory holds nothing."""
    _write(
        vmctl, "pending", "vm1",
        _creating_record(status="creating", last_stage="creating", vm_dir_origin=None),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="0")})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["retire_failed_record"]
    assert actions[0]["result"] == "retired"
    assert not (vmctl.STATE / "pending" / "vm1.json").exists()


def test_a_create_that_is_still_running_is_not_reconciled(vmctl, sandbox, monkeypatch, cfg):
    """A create that is still running holds the lock the reconciliation waits for.

    The reconciliation reads the state again under the lock, so a create that
    converged while the reconciliation waited for the lock is left alone.
    """
    _write(vmctl, "pending", "vm1", _creating_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)
    real_flock = vmctl.acquire_flock

    @contextlib.contextmanager
    def flock_that_lets_the_create_finish(path):
        with real_flock(path):
            # The create that held the lock converged while the
            # reconciliation waited for it.
            vmctl.json_write_atomic(
                vmctl.STATE / "active" / "vm1.json",
                _record(status="ready", phase="active", vmid=42),
            )
            yield

    monkeypatch.setattr(vmctl, "acquire_flock", flock_that_lets_the_create_finish)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert actions == []
    assert helper.calls == []
    # The record of the VM that is running is the one that is there.
    assert (vmctl.STATE / "active" / "vm1.json").exists()


def test_the_reconciliation_waits_for_a_create_that_holds_the_lock(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A create that holds the lock of the VM is serialised against the reconciliation.

    The create holds the lock for its whole run, so the reconciliation waits
    for it and then sees what it left behind.
    """
    _write(vmctl, "pending", "vm1", _creating_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    _install_seams(vmctl, monkeypatch, cfg, helper)
    done = threading.Event()
    actions = []

    def reconcile():
        actions.extend(vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True))
        done.set()

    with vmctl.acquire_flock(vmctl.LOCKS / "vm" / "vm1.lock"):
        # The create that holds the lock is still running.
        thread = threading.Thread(target=reconcile)
        thread.start()
        # The reconciliation cannot pass the lock of the running create.
        assert not done.wait(0.2)
        # The create converges and releases the lock.
        vmctl.json_write_atomic(
            vmctl.STATE / "active" / "vm1.json",
            _record(status="ready", phase="active", vmid=42),
        )
    thread.join(timeout=30)

    assert done.is_set()
    # The create that converged is not reconciled.
    assert actions == []
    assert helper.calls == []
    assert (vmctl.STATE / "active" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


# --- the VMX of the VM directory is the evidence of the old records ----------


def _vmx(state_uuid=UUID):
    """A VMX that carries the marker of a create."""
    return (
        '.encoding = "UTF-8"\n'
        'displayName = "vm1"\n'
        f'guestinfo.vmctl.state_uuid = "{state_uuid}"\n'
        'guestinfo.vmctl.managed = "true"\n'
    )


def _legacy_record(**overrides):
    """A failed record of an earlier release: it carries no ownership evidence."""
    record = _record(status="failed", last_stage=None, phase="failed")
    record.pop("last_stage")
    record.update(overrides)
    return record


def test_the_vmx_marker_does_not_prove_the_ownership_of_the_vm_directory(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A record of an earlier release is not reconciled, even with its own VMX.

    The marker proves that the VMX of the directory belongs to this record,
    and nothing more. The helper moves the whole VM directory, so the
    ownership that has to be proven is the ownership of the directory - and
    the create of an earlier release adopted a directory that was already
    there, so the directory may hold a disk of another VM.
    """
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    # The reason says that the VMX of the directory is this record's own and
    # that the directory is not proven.
    assert actions[0]["reason"] == "legacy_record_directory_ownership_unproven"
    # The directory was not moved, and the record of the VM is kept.
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_the_vmx_is_read_from_the_directory_of_the_vm(vmctl, sandbox, monkeypatch, cfg):
    """The marker is read from the VMX of the VM directory, and nowhere else."""
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    downloads = [call for call in govc.calls if call[0] == "datastore.download"]
    assert len(downloads) == 1
    assert downloads[0][1:4] == ["-ds", "datastore1", "vm1/vm1.vmx"]


def test_the_marker_is_read_so_that_the_operator_knows_the_vmx_is_theirs(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The marker is still read, and the report says what it proved.

    The marker is what tells the operator that the VMX of the directory is
    theirs: without it the manual review of such a record is a guess.
    """
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    downloads = [call for call in govc.calls if call[0] == "datastore.download"]
    assert len(downloads) == 1
    assert actions[0]["reason"] == "legacy_record_directory_ownership_unproven"


def test_a_record_with_its_own_evidence_is_still_relocated(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The rule does not disable the relocation of a record that proves it.

    A record that carries the ownership evidence of its own - the create
    created the VM directory - proves the ownership of the directory, and
    the artifacts are moved as before.
    """
    _write(
        vmctl, "failed", "vm1",
        _record(
            status="disk_cloned", last_stage="disk_cloned",
            vm_dir_origin="created",
        ),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert actions[0]["result"] == "relocated"
    assert helper.commands() == ["probe-vm", "soft-delete"]
    assert not (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_vmx_of_another_vm_does_not_prove_the_ownership(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A VMX that carries another uuid is not the VMX of this record."""
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx(state_uuid=OTHER_UUID))
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "legacy_record_ownership_unproven"
    assert helper.commands() == ["probe-vm"]
    assert (vmctl.STATE / "failed" / "vm1.json").exists()
    assert not list((vmctl.STATE / "deleted").glob("*.json"))


def test_a_vmx_without_the_marker_does_not_prove_the_ownership(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A VMX of somebody else carries no marker and proves nothing."""
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text='displayName = "vm1"\n')
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "legacy_record_ownership_unproven"
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_a_vmx_that_cannot_be_read_does_not_prove_the_ownership(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A VMX that cannot be downloaded leaves the ownership unproven."""
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(fail_on={"datastore.download"})
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "legacy_record_ownership_unproven"
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_marker_does_not_prove_the_ownership_of_a_registered_vm(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A registered VM is a VM, whatever its VMX says."""
    _write(vmctl, "failed", "vm1", _legacy_record(vmid=42))
    helper = FakeHelper(
        stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1", registered="1")}
    )
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "registered_vm_present"
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_marker_does_not_prove_the_ownership_of_a_record_that_registered_a_vm(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A record that names the VM the create registered is not debris."""
    _write(vmctl, "failed", "vm1", _legacy_record(vmid=42))
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "vm_was_registered"
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_marker_does_not_override_the_evidence_of_a_record(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A record that carries its own ownership evidence keeps it."""
    _write(
        vmctl, "failed", "vm1",
        _legacy_record(vm_dir_origin="preexisting"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "directory_preexisting_ownership_unproven"
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_marker_of_a_line_that_is_not_the_marker_proves_nothing(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The VMX is untrusted input: only the marker line itself is matched."""
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(
        vmx_text=(
            '# guestinfo.vmctl.state_uuid = "%s"\n' % UUID
            + 'guestinfo.vmctl.state_uuid = "%s" ; rm -rf /\n' % UUID
            + 'not.guestinfo.vmctl.state_uuid = "%s"\n' % UUID
        )
    )
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert actions[0]["reason"] == "legacy_record_ownership_unproven"
    assert (vmctl.STATE / "failed" / "vm1.json").exists()


def test_the_marker_is_not_read_for_a_record_with_its_own_evidence(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The VMX is only read for the records that need it."""
    _write(
        vmctl, "failed", "vm1",
        _record(status="vmx_generated", last_stage="vmx_generated", vm_dir_origin="created"),
    )
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="1", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["reconcile_failed_create"]
    assert [call for call in govc.calls if call[0] == "datastore.download"] == []


def test_the_marker_is_not_read_when_there_is_no_vmx(vmctl, sandbox, monkeypatch, cfg):
    """Without a VMX there is nothing to read."""
    _write(vmctl, "failed", "vm1", _legacy_record())
    helper = FakeHelper(stdout={"probe-vm": _probe(dir="1", vmx="0", vmdk="1", flat="1")})
    govc = FakeGovcDownload(vmx_text=_vmx())
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    actions = vmctl.reconcile_failed_creates(env={}, cfg=cfg, apply=True)

    assert [a["action"] for a in actions] == ["manual_review"]
    assert [call for call in govc.calls if call[0] == "datastore.download"] == []
