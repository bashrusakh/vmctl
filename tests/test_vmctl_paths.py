"""Path-safety checks of `bin/vmctl`: `validate_safe_vm_path` and
`validate_safe_deleted_path`.
"""
import pytest

DS_PATH = "/vmfs/volumes/datastore1"


def test_validate_safe_vm_path_accepts_expected_vm_directory(vmctl, cfg):
    vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/vm1", "vm1")


def test_validate_safe_vm_path_rejects_traversal(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/vm1/../other", "vm1")


def test_validate_safe_vm_path_rejects_datastore_root(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_vm_path(cfg, "datastore1", DS_PATH, "vm1")


def test_validate_safe_vm_path_rejects_filesystem_root(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_vm_path(cfg, "datastore1", "/", "vm1")


def test_validate_safe_vm_path_rejects_directory_of_another_vm(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/other", "vm1")


def test_validate_safe_vm_path_rejects_sibling_with_shared_prefix(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/vm1-evil", "vm1")


@pytest.mark.parametrize(
    "vm_name",
    ["", " vm", "vm ", "../evil", "vm/evil", "vm\\evil", "vm*", "vm?", "vm[1]", "vm$", "vm~", "vm..x"],
)
def test_validate_safe_vm_path_rejects_unsafe_vm_name(vmctl, cfg, vm_name):
    with pytest.raises(ValueError):
        vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/{vm_name}", vm_name)


def test_validate_safe_deleted_path_accepts_leaf_under_deleted_dir(vmctl, cfg):
    vmctl.validate_safe_deleted_path(
        cfg, "datastore1", f"{DS_PATH}/_deleted/vm1-20240101-120000", "vm1-20240101-120000"
    )


def test_validate_safe_deleted_path_uses_configured_deleted_dir(vmctl, cfg):
    cfg["datastores"]["datastore1"]["deleted_dir"] = "trash"
    vmctl.validate_safe_deleted_path(cfg, "datastore1", f"{DS_PATH}/trash/vm1")


def test_validate_safe_deleted_path_rejects_deleted_dir_itself(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_deleted_path(cfg, "datastore1", f"{DS_PATH}/_deleted")


def test_validate_safe_deleted_path_rejects_path_outside_deleted_dir(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_deleted_path(cfg, "datastore1", f"{DS_PATH}/other/vm1")


def test_validate_safe_deleted_path_rejects_nested_leaf(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_deleted_path(cfg, "datastore1", f"{DS_PATH}/_deleted/a/b")


def test_validate_safe_deleted_path_rejects_name_mismatch(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_deleted_path(cfg, "datastore1", f"{DS_PATH}/_deleted/vm1", "vm2")


def test_validate_safe_deleted_path_rejects_unsafe_leaf(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_safe_deleted_path(cfg, "datastore1", f"{DS_PATH}/_deleted/vm$1")
