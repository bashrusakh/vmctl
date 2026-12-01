"""State file helpers of `bin/vmctl`: `json_write_atomic` and `json_read`."""
import json

import pytest


def test_json_write_atomic_creates_parent_directories(vmctl, tmp_path):
    target = tmp_path / "nested" / "deeper" / "state.json"

    vmctl.json_write_atomic(target, {"vm_name": "vm1"})

    assert json.loads(target.read_text(encoding="utf-8")) == {"vm_name": "vm1"}


def test_json_write_atomic_leaves_no_temporary_files_behind(vmctl, tmp_path):
    target = tmp_path / "state.json"

    vmctl.json_write_atomic(target, {"vm_name": "vm1"})

    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_json_write_atomic_replaces_existing_file(vmctl, tmp_path):
    target = tmp_path / "state.json"
    target.write_text('{"old": true}', encoding="utf-8")

    vmctl.json_write_atomic(target, {"new": True})

    assert json.loads(target.read_text(encoding="utf-8")) == {"new": True}


def test_json_write_atomic_keeps_non_ascii_readable(vmctl, tmp_path):
    target = tmp_path / "state.json"

    vmctl.json_write_atomic(target, {"vm_name": "café-vm"})

    assert "café-vm" in target.read_text(encoding="utf-8")


def test_json_read_returns_the_written_document(vmctl, tmp_path):
    target = tmp_path / "state.json"
    vmctl.json_write_atomic(target, {"vm_name": "vm1", "status": "ready"})

    assert vmctl.json_read(target) == {"vm_name": "vm1", "status": "ready"}


def test_json_read_returns_default_for_missing_file(vmctl, tmp_path):
    missing = tmp_path / "missing.json"

    assert vmctl.json_read(missing) == {}
    assert vmctl.json_read(missing, default={"state": "unknown"}) == {"state": "unknown"}


def test_json_read_raises_on_invalid_json(vmctl, tmp_path):
    target = tmp_path / "broken.json"
    target.write_text("{not json", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        vmctl.json_read(target)
