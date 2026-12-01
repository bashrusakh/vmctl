"""Config derivation and drift detection of `bin/vmctl`:
`render_cfg_from_install_env`, `_drift_summary` and `_csv_value`.

The drift detail string is a human-readable format that is scheduled to change,
so these tests assert *whether* drift is detected and *which* fields differ,
never the exact wording.
"""
import copy
import json

import pytest

TEMPLATES = {
    "alma10": {
        "datastore": "datastore1",
        "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
        "vmx": "template_alma10_cert.vmx",
        "disk": "template_alma10_cert.vmdk",
        "allowed_datastores": ["datastore1", "datastore2"],
    }
}


def install_env(**overrides):
    env = {
        "ESXI_HOST": "esxi.example.test",
        "SSH_USER": "vmctl-ssh",
        "APP_DIR": "/srv/hermes-vmctl",
        "DEFAULT_DATASTORE": "datastore1",
        "DEFAULT_NETWORK": "VM Network",
        "VM_DISK_FORMAT": "zeroedthick",
        "DATASTORES": "datastore1,datastore2",
        "ALLOWED_NETWORKS": "VM Network,Management",
        "MAX_CPU": "8",
        "MAX_RAM_MB": "32768",
        "MAX_DISK_GB": "300",
        "MAX_VMS_TOTAL": "20",
        "MAX_VMS_PER_REQUEST": "1",
        "PROTECTED_VMS": "hermes,router",
        "VMCTL_TEMPLATES_JSON": json.dumps(TEMPLATES),
    }
    env.update(overrides)
    return env


def expected_config(vmctl, **overrides):
    return vmctl.render_cfg_from_install_env(install_env(**overrides))


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("a, b ,c", ["a", "b", "c"]),
        ("single", ["single"]),
        ("", []),
        ("  ", []),
        (None, []),
        ("a,,b", ["a", "b"]),
    ],
)
def test_csv_value_splits_and_trims(vmctl, raw, expected):
    assert vmctl._csv_value(raw) == expected


def test_render_cfg_from_install_env_maps_esxi_settings(vmctl):
    cfg = expected_config(vmctl)

    assert cfg["esxi"]["host"] == "esxi.example.test"
    assert cfg["esxi"]["user"] == "vmctl-ssh"
    assert cfg["esxi"]["ssh_port"] == 22
    assert cfg["esxi"]["ssh_key"] == "/srv/hermes-vmctl/secrets/vmctl_ssh_key"
    assert cfg["esxi"]["default_datastore"] == "datastore1"
    assert cfg["esxi"]["default_network"] == "VM Network"
    assert cfg["esxi"]["vm_disk_format"] == "zeroedthick"
    assert cfg["security"] == {"allow_direct_esxi": False}


def test_render_cfg_from_install_env_builds_datastores_from_csv(vmctl):
    cfg = expected_config(vmctl)

    assert set(cfg["datastores"]) == {"datastore1", "datastore2"}
    assert cfg["datastores"]["datastore1"] == {
        "path": "/vmfs/volumes/datastore1",
        "deleted_dir": "_deleted",
        "templates_dir": "_templates",
    }


def test_render_cfg_from_install_env_maps_lists_templates_and_limits(vmctl):
    cfg = expected_config(vmctl)

    assert cfg["allowed_networks"] == ["VM Network", "Management"]
    assert cfg["protected_vms"] == ["hermes", "router"]
    assert cfg["templates"] == TEMPLATES
    assert cfg["limits"] == {
        "max_cpu": 8,
        "max_ram_mb": 32768,
        "max_disk_gb": 300,
        "max_vms_total": 20,
        "max_vms_per_request": 1,
    }
    assert cfg["delete"] == {"deleted_dir": "_deleted"}


def test_render_cfg_from_install_env_applies_defaults_for_missing_keys(vmctl):
    env = install_env()
    for key in ("VM_DISK_FORMAT", "MAX_CPU", "MAX_RAM_MB", "MAX_DISK_GB", "MAX_VMS_TOTAL", "MAX_VMS_PER_REQUEST"):
        env.pop(key)

    cfg = vmctl.render_cfg_from_install_env(env)

    assert cfg["esxi"]["vm_disk_format"] == "thin"
    assert cfg["limits"] == {
        "max_cpu": 8,
        "max_ram_mb": 32768,
        "max_disk_gb": 300,
        "max_vms_total": 20,
        "max_vms_per_request": 1,
    }


def test_render_cfg_from_install_env_requires_templates_json(vmctl):
    env = install_env()
    env.pop("VMCTL_TEMPLATES_JSON")

    with pytest.raises(RuntimeError):
        vmctl.render_cfg_from_install_env(env)


def test_render_cfg_from_install_env_rejects_invalid_templates_json(vmctl):
    with pytest.raises(ValueError):
        vmctl.render_cfg_from_install_env(install_env(VMCTL_TEMPLATES_JSON="{not json"))


def test_drift_summary_reports_no_drift_for_matching_config(vmctl):
    expected = expected_config(vmctl)

    ok, details = vmctl._drift_summary(copy.deepcopy(expected), expected)

    assert ok is True
    assert details


def test_drift_summary_detects_default_datastore_change(vmctl):
    expected = expected_config(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["esxi"]["default_datastore"] = "datastore2"

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "default_datastore" in details


def test_drift_summary_detects_datastore_set_change(vmctl):
    expected = expected_config(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["datastores"].pop("datastore2")

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "datastores" in details


def test_drift_summary_detects_template_set_change(vmctl):
    expected = expected_config(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["templates"].pop("alma10")

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "templates" in details


def test_drift_summary_detects_single_template_field_change(vmctl):
    expected = expected_config(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["templates"]["alma10"]["path"] = "/vmfs/volumes/datastore1/_templates/other"

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "path" in details
    assert "vmx" not in details
    assert "disk" not in details


def test_drift_summary_detects_allowed_datastores_change(vmctl):
    expected = expected_config(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["templates"]["alma10"]["allowed_datastores"] = ["datastore1"]

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "allowed_datastores" in details


def test_load_install_env_parses_values_and_quoted_blocks(vmctl, sandbox):
    path = sandbox / "install.env"
    path.write_text(
        "# comment\n"
        "ESXI_HOST=esxi.example.test\n"
        "VMCTL_TEMPLATES_JSON='{\n  \"alma10\": {}\n}'\n"
        "not a key value line\n",
        encoding="utf-8",
    )

    env = vmctl.load_install_env(path)

    assert env["ESXI_HOST"] == "esxi.example.test"
    assert env["VMCTL_TEMPLATES_JSON"] == '{\n  "alma10": {}\n}'
    assert "not a key value line" not in env


def test_load_install_env_reports_missing_file(vmctl, sandbox):
    with pytest.raises(RuntimeError):
        vmctl.load_install_env(sandbox / "does-not-exist.env")


def test_load_config_reads_the_sandboxed_config(vmctl, sandbox_config):
    cfg = vmctl.load_config()

    assert cfg["esxi"]["default_datastore"] == "datastore1"
    assert cfg["limits"]["max_cpu"] == 8
