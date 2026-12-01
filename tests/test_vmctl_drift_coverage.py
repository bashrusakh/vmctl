"""Drift coverage of `bin/vmctl`: every field the installer generates is compared.

The drift comparison is driven by the configuration the installer renders from
`install.env`, so these tests enumerate the rendered sections and their fields
instead of repeating a hand-maintained list of them.
"""
import copy
import json

import pytest
import yaml

TEMPLATES = {
    "alma10": {
        "datastore": "datastore1",
        "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
        "vmx": "template_alma10_cert.vmx",
        "disk": "template_alma10_cert.vmdk",
        "allowed_datastores": ["datastore1", "datastore2"],
    }
}

# The sections the installer is expected to keep generating. The tests below
# enumerate the rendered sections, so this list is only a guard against a
# renderer that silently stops generating one of them.
DOCUMENTED_SECTIONS = {
    "esxi",
    "datastores",
    "templates",
    "allowed_networks",
    "limits",
    "protected_vms",
    "security",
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


def rendered(vmctl, **overrides):
    return vmctl.render_cfg_from_install_env(install_env(**overrides))


def leaf_paths(value, prefix=""):
    """Yield `(path, value)` of every generated leaf of a rendered configuration."""
    if isinstance(value, dict):
        for key, sub in value.items():
            child = f"{prefix}.{key}" if prefix else key
            yield from leaf_paths(sub, child)
        return
    yield prefix, value


def get_path(cfg, path):
    node = cfg
    for part in path.split("."):
        node = node[part]
    return node


def set_path(cfg, path, value):
    parts = path.split(".")
    node = cfg
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


def changed_value(value):
    """A value of the same kind that differs from the given one."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        return f"{value}-drift"
    if isinstance(value, list):
        return list(value) + ["drift-entry"]
    return "drift"


def write_install_env(sandbox, **overrides):
    env = install_env(**overrides)
    lines = []
    for key, value in env.items():
        if key == "VMCTL_TEMPLATES_JSON":
            lines.append(f"{key}='{value}'")
        else:
            lines.append(f"{key}={value}")
    path = sandbox / "install.env"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_rendered_configuration_still_has_the_documented_sections(vmctl):
    assert DOCUMENTED_SECTIONS <= set(rendered(vmctl))


def test_every_generated_field_of_every_section_is_compared(vmctl):
    expected = rendered(vmctl)
    leaves = list(leaf_paths(expected))
    assert leaves

    for path, value in leaves:
        cfg = copy.deepcopy(expected)
        set_path(cfg, path, changed_value(value))

        ok, details = vmctl._drift_summary(cfg, expected)

        assert ok is False, f"{path} is not compared"
        assert path in details, f"{path} is not named in {details!r}"


def test_every_rendered_section_reports_the_field_that_changed(vmctl):
    expected = rendered(vmctl)

    for section, section_value in expected.items():
        first_path, first_value = next(leaf_paths(section_value, section))
        cfg = copy.deepcopy(expected)
        set_path(cfg, first_path, changed_value(first_value))

        ok, details = vmctl._drift_summary(cfg, expected)

        assert ok is False, f"section {section} is not compared"
        assert first_path in details, f"section {section} does not name {first_path}"


def test_operator_managed_template_fields_are_not_drift(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["templates"]["alma10"]["guest_os"] = "rhel9-64"
    cfg["templates"]["alma10"]["cpu_hot_add"] = True
    cfg["templates"]["alma10"]["memory_hot_add"] = True

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is True
    assert details == "in sync"


def test_operator_managed_extra_fields_and_sections_are_not_drift(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["esxi"]["allow_minimal_vmx_fallback"] = True
    cfg["datastores"]["datastore1"]["retention_days"] = 7
    cfg["logging"] = {"level": "info"}

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is True
    assert details == "in sync"


def test_generated_lists_are_compared_without_order(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["allowed_networks"] = list(reversed(cfg["allowed_networks"]))
    cfg["protected_vms"] = list(reversed(cfg["protected_vms"]))
    cfg["templates"]["alma10"]["allowed_datastores"] = list(
        reversed(cfg["templates"]["alma10"]["allowed_datastores"])
    )

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is True
    assert details == "in sync"


def test_a_different_generated_list_is_detected(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["allowed_networks"] = ["Management"]

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "allowed_networks" in details


def test_a_different_generated_template_list_is_detected(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["templates"]["alma10"]["allowed_datastores"] = ["datastore1"]

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "templates.alma10.allowed_datastores" in details


def test_an_absent_list_equals_an_empty_list(vmctl):
    expected = rendered(vmctl, ALLOWED_NETWORKS="")
    cfg = copy.deepcopy(expected)
    del cfg["allowed_networks"]

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is True
    assert details == "in sync"


def test_an_absent_list_is_not_equal_to_a_populated_list(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    del cfg["allowed_networks"]

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "allowed_networks" in details


def test_a_list_field_of_another_type_is_drift(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["allowed_networks"] = "VM Network"

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "allowed_networks" in details


def test_a_null_list_field_is_drift(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["protected_vms"] = None

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "protected_vms" in details


def test_the_rendered_configuration_survives_the_yaml_round_trip(vmctl):
    expected = rendered(vmctl)
    live = yaml.safe_load(yaml.safe_dump(expected, sort_keys=False))

    ok, details = vmctl._drift_summary(live, expected)

    assert ok is True
    assert details == "in sync"


def test_a_missing_generated_field_is_drift(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    del cfg["esxi"]["default_network"]

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "esxi.default_network" in details


def test_an_identical_configuration_reports_in_sync(vmctl):
    expected = rendered(vmctl)

    ok, details = vmctl._drift_summary(copy.deepcopy(expected), expected)

    assert ok is True
    assert details == "in sync"


def test_the_detail_names_the_exact_mismatching_field(vmctl):
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["limits"]["max_cpu"] = 16

    ok, details = vmctl._drift_summary(cfg, expected)

    assert ok is False
    assert "limits.max_cpu" in details
    assert "max_ram_mb" not in details
    assert "max_disk_gb" not in details


def test_the_drift_error_keeps_the_reinstall_hint(vmctl, sandbox):
    write_install_env(sandbox)
    expected = rendered(vmctl)
    cfg = copy.deepcopy(expected)
    cfg["esxi"]["default_network"] = "Other Network"

    with pytest.raises(RuntimeError) as excinfo:
        vmctl.assert_no_install_env_drift(cfg)

    message = str(excinfo.value)
    assert message.startswith("install.env drift detected: ")
    assert "esxi.default_network" in message
    assert (
        "Run: sudo scripts/install-full-stack.sh --env /opt/hermes-vmctl/install.env"
        in message
    )


def test_an_in_sync_configuration_raises_no_drift_error(vmctl, sandbox):
    write_install_env(sandbox)

    vmctl.assert_no_install_env_drift(rendered(vmctl))
