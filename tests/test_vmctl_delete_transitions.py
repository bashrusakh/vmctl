"""The delete and the purge transitions of the canonical state model.

A delete is a sequence of destructive steps: unregister the VM, move its
directory to the trash, write the tombstone. The intent of the delete is
persisted before the first destructive step, together with the tombstone name
the delete decided, so that a retry after a failure resumes the delete instead
of starting a new one - and so that the retry moves the directory to the
tombstone of the first attempt.

The defects covered here (issue #27):

* a delete that failed between two steps left a record that said the VM was
  still active, and nothing recorded how far the delete got;
* the tombstone name was decided after the unregister, so a retry after a
  dropped connection computed a different name, the helper answered `vm dir
  not found` and the directory that was already moved was orphaned;
* a second delete failed with `active state not found` and a second purge
  failed with `deleted tombstone not found`;
* the recovery ignored an entity whose canonical record was `deleting`.

The ESXi helper and govc are replaced by fakes that record the calls they
received, so no host is needed.
"""
import argparse
import json
import pathlib
import subprocess

import pytest

UUID = "11111111-2222-3333-4444-555555555555"
TOMBSTONE = "vm1-20260101-000000"

# The guestinfo markers of a VM that is managed by vmctl.
MARKER_BLOB = (
    "guestinfo.vmctl.managed: true\n"
    "guestinfo.vmctl.owner: hermes\n"
    "guestinfo.vmctl.name: vm1\n"
    f"guestinfo.vmctl.state_uuid: {UUID}\n"
    "guestinfo.vmctl.instance_id: vmctl-vm1-11111111\n"
)

# The steps of the delete that can fail, and the stage the record carries
# when the delete stops there.
FAILURE_POINTS = (
    "before_unregister",
    "after_unregister",
    "after_soft_delete",
    "during_tombstone_write",
    "after_tombstone_write",
)

# The default answers of the fake helper: a VM that is powered off, a move
# that worked, and a probe of a VM that is still registered and still there.
DEFAULT_STDOUT = {
    "power-state": b"Powered off\n",
    "unregister": b"",
    "soft-delete": b"status=moved\n",
    "purge": b"status=purged\n",
    "probe-vm": (
        b"ds=datastore1 vm=vm1 dir=1 vmx=1 vmdk=1 flat=1 registered=1\n"
    ),
    "getallvms": b"",
}


# --- the fakes ----------------------------------------------------------------


class FakeHelper:
    """A fake ESXi helper that records the calls it received.

    The calls are recorded together with the standard output the helper
    answered with, so that a test can assert on the order of the calls and on
    the state the caller left behind at every step. A failure can be injected
    at a call index or for a command.
    """

    def __init__(self, stdout=None, failures=None, fail_on=None):
        self.calls = []
        self.stdout = dict(DEFAULT_STDOUT)
        self.stdout.update(stdout or {})
        self.failures = dict(failures or {})
        self.fail_on = dict(fail_on or {})
        self.observer = None

    def __call__(self, env, args, stdin=None, check=True):
        args = list(args)
        command = args[0] if args else ""
        out = self.stdout.get(command, b"")
        self.calls.append((args, out))
        if self.observer is not None:
            self.observer(args)
        index = len(self.calls) - 1
        if index in self.failures:
            raise RuntimeError(self.failures[index])
        if command in self.fail_on:
            raise RuntimeError(self.fail_on[command])
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=out, stderr=b"")

    def commands(self):
        """The commands the helper was called with, in order."""
        return [args[0] for args, _out in self.calls]


class FakeGovc:
    """A fake govc that records the calls it received."""

    def __init__(self, stdout=None):
        self.calls = []
        self.stdout = dict(stdout or {})

    def __call__(self, env, args, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        out = self.stdout.get(command, "")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=out, stderr="")


def _helper_failure(command, detail):
    """The error a failing ESXi helper call raises."""
    return f"ESXi helper {command} failed: rc=1; detail={detail}"


# --- the state ----------------------------------------------------------------


def _active_record(vm_name="vm1", state_uuid=UUID, **overrides):
    """The record of a VM that is running."""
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
        "mac": "00:0c:29:aa:bb:cc",
        "vmid": 42,
        "ip": "10.0.0.5",
        "status": "ready",
        "phase": "active",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    record.update(overrides)
    return record


def _deleting_record(vm_name="vm1", state_uuid=UUID, stage="registered", **overrides):
    """The record of a VM whose delete was started."""
    record = _active_record(vm_name, state_uuid)
    record.update({
        "phase": "deleting",
        "status": stage,
        "deleted_name": f"{vm_name}-20260101-000000",
        "deleted_path": f"/vmfs/volumes/datastore1/_deleted/{vm_name}-20260101-000000",
        "delete_started_at": "2026-01-01T00:00:00Z",
    })
    record.update(overrides)
    return record


def _tombstone_record(vm_name="vm1", state_uuid=UUID, deleted_name=TOMBSTONE, **overrides):
    """The record of a VM that was deleted."""
    record = _active_record(vm_name, state_uuid)
    record.update({
        "phase": "deleted",
        "status": "deleted",
        "deleted_name": deleted_name,
        "deleted_path": f"/vmfs/volumes/datastore1/_deleted/{deleted_name}",
    })
    record.update(overrides)
    return record


def _write(vmctl, zone, filename, record):
    """Write a state record into a zone and return its path."""
    path = vmctl.STATE / zone / f"{filename}.json"
    vmctl.json_write_atomic(path, record)
    return path


def _read(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def _state_files(vmctl):
    """Every state file of the four zones."""
    return sorted(
        path
        for zone in vmctl.STATE_ZONES
        for path in (vmctl.STATE / zone).glob("*.json")
    )


def _entity_files(vmctl, state_uuid):
    """The state files that belong to the entity with the given `state_uuid`."""
    found = []
    for path in _state_files(vmctl):
        record = _read(path)
        if record.get("state_uuid") == state_uuid:
            found.append(path)
    return found


# --- the seams ----------------------------------------------------------------


def _install_seams(vmctl, monkeypatch, cfg, helper, govc=None):
    """Replace every seam the delete, the purge and the recovery reach out to."""
    govc = govc or FakeGovc()
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    monkeypatch.setattr(vmctl, "run_govc", govc)
    monkeypatch.setattr(vmctl, "_govc_checked", lambda env, op, args: govc(env, args))
    monkeypatch.setattr(vmctl, "_wait_powered_off", lambda *a, **k: True)
    monkeypatch.setattr(vmctl, "_refresh_mac_from_esxi", lambda *a, **k: "00:0c:29:aa:bb:cc")
    return govc


def _delete_args(name="vm1", force=False):
    return argparse.Namespace(name=name, force=force)


def _recover_args(apply=False, vm=None):
    return argparse.Namespace(apply=apply, dry_run=not apply, vm=vm)


def _guard_state_write(vmctl, monkeypatch, fail_when):
    """Make one state write fail, once."""
    real = vmctl.json_write_atomic
    armed = {"value": True}

    def guarded(path, obj):
        if armed["value"] and fail_when(pathlib.Path(path), obj):
            armed["value"] = False
            raise RuntimeError("state write failed: injected")
        real(path, obj)

    monkeypatch.setattr(vmctl, "json_write_atomic", guarded)


def _guard_unlink(vmctl, monkeypatch, fail_when):
    """Make one removal of a state file fail, once."""
    real = vmctl.os.unlink
    armed = {"value": True}

    def guarded(path):
        if armed["value"] and fail_when(pathlib.Path(path)):
            armed["value"] = False
            raise OSError("unlink failed: injected")
        real(path)

    monkeypatch.setattr(vmctl.os, "unlink", guarded)


def _inject_delete_failure(vmctl, monkeypatch, helper, failure):
    """Inject the failure of one step of the delete."""
    if failure == "before_unregister":
        helper.failures[1] = _helper_failure("unregister", "injected")
    elif failure == "after_unregister":
        helper.failures[2] = _helper_failure("soft-delete", "injected")
    elif failure == "after_soft_delete":
        # The move worked, but the stage that records it could not be
        # written: the record lags one step behind the host.
        _guard_state_write(
            vmctl, monkeypatch,
            lambda path, obj: path.parent.name == "active" and obj.get("status") == "moved",
        )
    elif failure == "during_tombstone_write":
        _guard_state_write(
            vmctl, monkeypatch,
            lambda path, obj: path.parent.name == "deleted",
        )
    elif failure == "after_tombstone_write":
        _guard_unlink(
            vmctl, monkeypatch,
            lambda path: path.parent.name == "active",
        )
    else:
        raise AssertionError(f"unknown failure point: {failure}")


# --- the delete intent --------------------------------------------------------


def test_the_delete_intent_is_persisted_before_the_unregister(vmctl, sandbox, monkeypatch, cfg):
    """The record carries the intent before the first destructive step."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    seen = {}

    def observer(args):
        seen[args[0]] = _read(vmctl.STATE / "active" / "vm1.json")

    helper.observer = observer
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.delete_vm(_delete_args("vm1"))

    assert helper.commands() == ["power-state", "unregister", "soft-delete"]
    intent = seen["unregister"]
    assert intent["phase"] == "deleting"
    assert intent["status"] == "registered"
    assert intent["deleted_name"].startswith("vm1-")
    assert intent["deleted_path"].endswith(f"/_deleted/{intent['deleted_name']}")
    assert intent["delete_started_at"]
    # The tombstone name is decided before the destructive steps, not after.
    assert intent["deleted_name"] == seen["soft-delete"]["deleted_name"]


def test_the_stage_advances_from_registered_to_moved(vmctl, sandbox, monkeypatch, cfg):
    """The record says how far the delete got at every step."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    stages = []

    def observer(args):
        stages.append((args[0], _read(vmctl.STATE / "active" / "vm1.json").get("status")))

    helper.observer = observer
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.delete_vm(_delete_args("vm1"))

    assert stages == [
        ("power-state", "ready"),
        ("unregister", "registered"),
        ("soft-delete", "unregistered"),
    ]
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


def test_the_tombstone_is_written_before_the_deleting_record_is_removed(vmctl, sandbox, monkeypatch, cfg):
    """A crash between the two leaves the tombstone as the canonical record."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    writes = []
    real = vmctl.json_write_atomic

    def guarded(path, obj):
        path = pathlib.Path(path)
        writes.append((path.parent.name, (vmctl.STATE / "active" / "vm1.json").exists()))
        real(path, obj)

    monkeypatch.setattr(vmctl, "json_write_atomic", guarded)
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.delete_vm(_delete_args("vm1"))

    # The tombstone is written while the deleting record is still there.
    assert writes[-1] == ("deleted", True)
    assert not (vmctl.STATE / "active" / "vm1.json").exists()


# --- the failure injection ----------------------------------------------------


@pytest.mark.parametrize(
    "failure, expected_stage",
    [
        ("before_unregister", "registered"),
        ("after_unregister", "unregistered"),
        ("after_soft_delete", "unregistered"),
        ("during_tombstone_write", "moved"),
        ("after_tombstone_write", "moved"),
    ],
)
def test_a_failure_of_the_delete_leaves_a_record_that_says_how_far_it_got(
    vmctl, sandbox, monkeypatch, cfg, failure, expected_stage,
):
    """Every failure path leaves a record; none of them loses the entity."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)
    _inject_delete_failure(vmctl, monkeypatch, helper, failure)

    with pytest.raises(RuntimeError):
        vmctl.delete_vm(_delete_args("vm1"))

    # The entity is never left without a record.
    files = _entity_files(vmctl, UUID)
    assert files, "the entity was left without a record"
    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "deleting"
    assert record["status"] == expected_stage
    assert record["deleted_name"].startswith("vm1-")

    tombstone = vmctl.STATE / "deleted" / f"{record['deleted_name']}.json"
    entity = vmctl._canonical_by_uuid(vmctl._canonical_entities(), UUID)
    if failure == "after_tombstone_write":
        # The tombstone is the canonical record of the entity, even though
        # the deleting record is still there.
        assert tombstone.exists()
        assert entity["phase"] == "deleted"
    else:
        assert not tombstone.exists()
        assert entity["phase"] == "deleting"


@pytest.mark.parametrize("failure", FAILURE_POINTS)
def test_a_retry_after_a_failure_converges_to_deleted(
    vmctl, sandbox, monkeypatch, cfg, failure,
):
    """The retry resumes the delete and reuses the tombstone of the first try."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)
    _inject_delete_failure(vmctl, monkeypatch, helper, failure)

    with pytest.raises(RuntimeError):
        vmctl.delete_vm(_delete_args("vm1"))

    # The name the first attempt decided is the name the retry uses.
    first = _read(vmctl.STATE / "active" / "vm1.json")
    assert first["phase"] == "deleting"
    assert first["deleted_name"].startswith("vm1-")
    deleted_name = first["deleted_name"]

    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)
    vmctl.delete_vm(_delete_args("vm1"))

    # The move of the retry uses the tombstone of the first attempt, so the
    # directory that was moved already is not orphaned.
    soft_delete = [args for args, _out in helper.calls if args[0] == "soft-delete"]
    if soft_delete:
        assert soft_delete[-1] == ["soft-delete", "datastore1", "vm1", deleted_name]
    else:
        # The move was done before the failure: the retry only writes the
        # tombstone of the first attempt.
        assert (vmctl.STATE / "deleted" / f"{deleted_name}.json").exists()

    entity = vmctl._canonical_by_uuid(vmctl._canonical_entities(), UUID)
    assert entity["phase"] == "deleted"
    assert entity["record"]["deleted_name"] == deleted_name
    assert len(list((vmctl.STATE / "deleted").glob("*.json"))) == 1
    assert len(_entity_files(vmctl, UUID)) == 1


def test_a_retry_after_the_unregister_does_not_unregister_again(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The retry continues the delete at the stage it reached."""
    _write(vmctl, "active", "vm1", _deleting_record(stage="unregistered"))
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.delete_vm(_delete_args("vm1"))

    # The VM was unregistered already: the retry only moves the directory.
    assert helper.commands() == ["soft-delete"]
    assert helper.calls[0][0] == ["soft-delete", "datastore1", "vm1", TOMBSTONE]
    assert not (vmctl.STATE / "active" / "vm1.json").exists()
    assert (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()


def test_a_retry_reaches_the_already_moved_outcome_of_the_helper(vmctl, sandbox, monkeypatch, cfg):
    """The move of a retry after a dropped connection is already done."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    helper.failures[2] = _helper_failure("soft-delete", "injected")
    _install_seams(vmctl, monkeypatch, cfg, helper)

    with pytest.raises(RuntimeError):
        vmctl.delete_vm(_delete_args("vm1"))

    helper = FakeHelper(stdout={"soft-delete": b"status=already-moved\n"})
    _install_seams(vmctl, monkeypatch, cfg, helper)
    vmctl.delete_vm(_delete_args("vm1"))

    assert helper.commands()[-1] == "soft-delete"
    entity = vmctl._canonical_by_uuid(vmctl._canonical_entities(), UUID)
    assert entity["phase"] == "deleted"
    assert len(_entity_files(vmctl, UUID)) == 1


# --- the idempotency of the delete --------------------------------------------


def test_a_second_delete_does_not_fail_and_does_not_create_a_second_tombstone(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The delete converges; the second delete is a no-op."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.delete_vm(_delete_args("vm1"))
    capsys.readouterr()

    vmctl.delete_vm(_delete_args("vm1"))
    out = json.loads(capsys.readouterr().out)

    assert out["delete_status"] == "already_deleted"
    assert len(list((vmctl.STATE / "deleted").glob("*.json"))) == 1
    assert len(_entity_files(vmctl, UUID)) == 1
    # The second delete did not touch the host.
    assert helper.commands() == ["power-state", "unregister", "soft-delete"]


def test_a_second_delete_retires_the_deleting_record_a_crash_left_behind(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A crash between the tombstone and the removal leaves one record."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)
    _guard_unlink(vmctl, monkeypatch, lambda path: path.parent.name == "active")

    with pytest.raises(RuntimeError):
        vmctl.delete_vm(_delete_args("vm1"))

    assert len(_entity_files(vmctl, UUID)) == 2

    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)
    vmctl.delete_vm(_delete_args("vm1"))
    capsys.readouterr()

    assert len(_entity_files(vmctl, UUID)) == 1
    entity = vmctl._canonical_by_uuid(vmctl._canonical_entities(), UUID)
    assert entity["phase"] == "deleted"


def test_the_delete_resolves_the_vm_through_the_canonical_reader(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A deleted VM is found by its tombstone, not by a file of the active zone."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone_record())
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.delete_vm(_delete_args("vm1"))
    out = json.loads(capsys.readouterr().out)

    assert out["delete_status"] == "already_deleted"
    assert out["phase"] == "deleted"
    assert helper.calls == []
    assert len(list((vmctl.STATE / "deleted").glob("*.json"))) == 1


def test_a_vm_that_failed_cannot_be_deleted(vmctl, sandbox, monkeypatch, cfg):
    """The leftovers of a failed create are not the business of the delete."""
    _write(vmctl, "failed", "vm1", _active_record(status="failed", phase="failed"))
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    with pytest.raises(RuntimeError, match="not deletable in phase failed"):
        vmctl.delete_vm(_delete_args("vm1"))

    assert helper.calls == []


def test_a_delete_of_a_running_vm_is_refused_without_a_state_change(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A refused delete leaves the VM untouched."""
    _write(vmctl, "active", "vm1", _active_record())
    helper = FakeHelper(stdout={"power-state": b"Powered on\n"})
    _install_seams(vmctl, monkeypatch, cfg, helper)

    with pytest.raises(RuntimeError, match="VM powered on, use --force"):
        vmctl.delete_vm(_delete_args("vm1"))

    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "active"
    assert record["status"] == "ready"
    assert helper.commands() == ["power-state"]


# --- the purge ----------------------------------------------------------------


def test_the_purge_intent_is_persisted_before_the_destructive_call(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The tombstone carries the purge intent when the helper is called."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone_record())
    helper = FakeHelper()
    seen = []

    def observer(args):
        seen.append((args[0], _read(vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").get("phase")))

    helper.observer = observer
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))

    assert seen == [("purge", "purging")]
    receipt = _read(vmctl.STATE / "failed" / f"{TOMBSTONE}.purged.json")
    assert receipt["phase"] == "purged"
    assert receipt["status"] == "purged"
    assert not (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()


def test_the_receipt_is_written_before_the_tombstone_is_removed(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A crash between the two leaves the receipt as the canonical record."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone_record())
    helper = FakeHelper()
    writes = []
    real = vmctl.json_write_atomic

    def guarded(path, obj):
        path = pathlib.Path(path)
        writes.append((path.parent.name, (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()))
        real(path, obj)

    monkeypatch.setattr(vmctl, "json_write_atomic", guarded)
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))

    assert writes[-1] == ("failed", True)
    assert not (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()


def test_a_second_purge_reports_that_the_vm_is_already_purged(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The purge converges; the second purge is a no-op."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone_record())
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))
    capsys.readouterr()

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))
    out = json.loads(capsys.readouterr().out)

    assert out["purge_status"] == "already_purged"
    assert out["purged"] == TOMBSTONE
    assert len(list((vmctl.STATE / "failed").glob("*.purged.json"))) == 1
    assert len(_entity_files(vmctl, UUID)) == 1
    assert helper.commands() == ["purge"]


def test_a_purge_of_an_already_purged_tombstone_does_not_call_the_helper(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The purge receipt is found through the canonical reader."""
    _write(vmctl, "failed", f"{TOMBSTONE}.purged", _tombstone_record(phase="purged", status="purged"))
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))
    out = json.loads(capsys.readouterr().out)

    assert out["purge_status"] == "already_purged"
    assert helper.calls == []
    assert len(_entity_files(vmctl, UUID)) == 1


def test_a_purge_that_was_interrupted_is_resumed_with_the_same_receipt(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A purge that failed before the receipt is continued, not started again."""
    _write(vmctl, "deleted", TOMBSTONE, _tombstone_record(phase="purging", status="purging"))
    helper = FakeHelper()
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.purge_vm(argparse.Namespace(name=TOMBSTONE))

    assert helper.commands() == ["purge"]
    receipt = _read(vmctl.STATE / "failed" / f"{TOMBSTONE}.purged.json")
    assert receipt["phase"] == "purged"
    assert len(_entity_files(vmctl, UUID)) == 1


# --- the recovery resumes a delete --------------------------------------------


def test_the_recovery_resumes_a_delete_that_was_interrupted(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A VM whose delete was interrupted is finished, not ignored."""
    _write(vmctl, "active", "vm1", _deleting_record(stage="unregistered"))
    helper = FakeHelper(stdout={
        "getallvms": b"",
        "probe-vm": b"ds=datastore1 vm=vm1 dir=1 vmx=0 vmdk=0 flat=0 registered=0\n",
        "soft-delete": b"status=moved\n",
    })
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = json.loads(capsys.readouterr().out)["actions"]

    assert actions[0]["action"] == "resume_delete"
    assert actions[0]["deleted_name"] == TOMBSTONE
    assert actions[0]["result"] == "deleted"
    assert not (vmctl.STATE / "active" / "vm1.json").exists()
    tombstone = _read(vmctl.STATE / "deleted" / f"{TOMBSTONE}.json")
    assert tombstone["phase"] == "deleted"
    assert len(_entity_files(vmctl, UUID)) == 1


def test_the_recovery_reports_a_delete_that_cannot_be_completed(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """Neither the directory nor the tombstone is there: the record is kept."""
    _write(vmctl, "active", "vm1", _deleting_record(stage="unregistered"))
    helper = FakeHelper(stdout={
        "getallvms": b"",
        "probe-vm": b"ds=datastore1 vm=vm1 dir=0 vmx=0 vmdk=0 flat=0 registered=0\n",
    })
    helper.fail_on["soft-delete"] = _helper_failure("soft-delete", "vm dir not found")
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = json.loads(capsys.readouterr().out)["actions"]

    manual = [a for a in actions if a["action"] == "manual_review"]
    assert manual, "the delete that could not be completed was not reported"
    assert manual[0]["reason"] == "delete_source_missing"
    assert "vm dir not found" in manual[0]["error"]
    # The record of the entity is kept: it says how far the delete got.
    record = _read(vmctl.STATE / "active" / "vm1.json")
    assert record["phase"] == "deleting"
    assert record["status"] == "unregistered"
    assert record["deleted_name"] == TOMBSTONE


def test_the_recovery_resumes_a_delete_of_a_vm_that_is_still_registered(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """A VM in the `deleting` phase is not restored, but its delete is finished."""
    inventory = (
        "Vmid   Name   Annotation\n"
        "42     vm1    [datastore1] vm1/vm1.vmx\n"
    ).encode("utf-8")
    _write(vmctl, "active", "vm1", _deleting_record(stage="registered"))
    helper = FakeHelper(stdout={
        "getallvms": inventory,
        "probe-vm": b"ds=datastore1 vm=vm1 dir=1 vmx=1 vmdk=1 flat=1 registered=1\n",
    })
    govc = FakeGovc(stdout={"vm.info": MARKER_BLOB})
    _install_seams(vmctl, monkeypatch, cfg, helper, govc)

    vmctl.recover_vm(_recover_args(apply=True))
    actions = json.loads(capsys.readouterr().out)["actions"]

    # The VM was not resurrected from its guestinfo markers.
    assert not any(a["action"] == "restore_active_from_marker" for a in actions)
    assert any(a.get("reason") == "delete_in_progress" for a in actions)

    # The delete was continued and the entity converged to `deleted`.
    resumed = [a for a in actions if a["action"] == "resume_delete"]
    assert resumed, actions
    assert resumed[0]["result"] == "deleted"
    assert not (vmctl.STATE / "active" / "vm1.json").exists()
    tombstone = vmctl.STATE / "deleted" / f"{TOMBSTONE}.json"
    assert tombstone.exists()
    assert _read(tombstone)["phase"] == "deleted"
    assert len(_entity_files(vmctl, UUID)) == 1


def test_the_recovery_reports_a_delete_in_a_dry_run_without_acting(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """Without `--apply` the recovery only reports what it would do."""
    _write(vmctl, "active", "vm1", _deleting_record(stage="unregistered"))
    helper = FakeHelper(stdout={
        "getallvms": b"",
        "probe-vm": b"ds=datastore1 vm=vm1 dir=1 vmx=0 vmdk=0 flat=0 registered=0\n",
    })
    _install_seams(vmctl, monkeypatch, cfg, helper)

    vmctl.recover_vm(_recover_args(apply=False))
    actions = json.loads(capsys.readouterr().out)["actions"]

    assert actions[0]["action"] == "resume_delete"
    assert "result" not in actions[0]
    assert (vmctl.STATE / "active" / "vm1.json").exists()
    assert not (vmctl.STATE / "deleted" / f"{TOMBSTONE}.json").exists()


# --- the readers report a VM that is being deleted ----------------------------


def test_the_list_and_the_status_report_a_vm_in_the_deleting_phase(vmctl, sandbox, capsys):
    """A VM that is being deleted is visible and is not history."""
    _write(vmctl, "active", "vm1", _deleting_record())

    vmctl.list_vms(argparse.Namespace(all=False, pending=False, deleted=False, failed=False))
    rows = json.loads(capsys.readouterr().out)
    assert [r["phase"] for r in rows] == ["deleting"]
    assert rows[0]["zone"] == "active"

    vmctl.status_vm(argparse.Namespace(name="vm1"))
    out = json.loads(capsys.readouterr().out)
    assert out["phase"] == "deleting"
    assert out["state_zone"] == "active"
    assert out["status"] == "registered"


def test_a_vm_in_the_deleting_phase_still_holds_its_name(vmctl, sandbox):
    """The name of a VM that is being deleted cannot be used again."""
    _write(vmctl, "active", "vm1", _deleting_record())

    entity = vmctl._canonical_by_name(vmctl._canonical_entities(), "vm1")

    assert entity["phase"] == "deleting"
    assert entity["phase"] in vmctl.CURRENT_PHASES
    assert entity["phase"] not in vmctl.HISTORICAL_PHASES
