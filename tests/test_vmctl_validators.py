"""Validation helpers of `bin/vmctl`: names, hosts, networks, templates,
datastores and limits.
"""
import pytest


def test_validate_vm_name_accepts_valid_names(vmctl):
    for name in ("vm1", "a", "my_vm", "my.vm-1", "A" * 63):
        vmctl.validate_vm_name(name)


@pytest.mark.parametrize(
    "name",
    ["", None, "-leading", ".leading", "a" * 64, "with space", "vm/name", "vm$name", "vm~name"],
)
def test_validate_vm_name_rejects_invalid_names(vmctl, name):
    with pytest.raises(ValueError):
        vmctl.validate_vm_name(name)


def test_validate_vm_name_rejects_trailing_newline(vmctl):
    # `validate_hostname` rejects the same input (it uses `\A`/`\Z`); the VM
    # name pattern uses the same anchoring.
    with pytest.raises(ValueError):
        vmctl.validate_vm_name("vm1\n")


@pytest.mark.parametrize(
    "hostname",
    ["host", "host-1", "a.b.c", "a" * 63],
)
def test_validate_hostname_accepts_valid_hostnames(vmctl, hostname):
    vmctl.validate_hostname(hostname)


def test_validate_hostname_accepts_maximum_length_fqdn(vmctl):
    fqdn = ".".join(["a" * 63] * 3 + ["a" * 61])
    assert len(fqdn) == 253
    vmctl.validate_hostname(fqdn)


@pytest.mark.parametrize(
    "hostname",
    [
        "",
        None,
        "HOST",
        "Host",
        "Example",
        "-host",
        "host-",
        "host_name",
        "a" * 64,
        "a" * 63 + "." + "b" * 64,
        "host name",
        "host\n",
    ],
)
def test_validate_hostname_rejects_invalid_hostnames(vmctl, hostname):
    with pytest.raises(ValueError):
        vmctl.validate_hostname(hostname)


def test_validate_hostname_rejects_overlong_fqdn(vmctl):
    fqdn = ".".join(["a" * 63] * 3 + ["a" * 62])
    assert len(fqdn) == 254
    with pytest.raises(ValueError):
        vmctl.validate_hostname(fqdn)


def test_validate_network_accepts_allowed_network(vmctl, cfg):
    vmctl.validate_network(cfg, "VM Network")


@pytest.mark.parametrize("network", ["Other Network", "vm network", ""])
def test_validate_network_rejects_network_outside_allowlist(vmctl, cfg, network):
    with pytest.raises(ValueError):
        vmctl.validate_network(cfg, network)


def test_validate_network_rejects_everything_when_allowlist_is_empty(vmctl):
    with pytest.raises(ValueError):
        vmctl.validate_network({}, "VM Network")


def test_validate_template_returns_template(vmctl, cfg):
    template = vmctl.validate_template(cfg, "alma10")
    assert template["vmx"] == "template_alma10_cert.vmx"


def test_validate_template_rejects_unknown_template(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_template(cfg, "missing")


@pytest.mark.parametrize("field", ["path", "vmx", "disk", "datastore"])
def test_validate_template_rejects_incomplete_template(vmctl, cfg, field):
    template = dict(cfg["templates"]["alma10"])
    template.pop(field)
    cfg["templates"]["broken"] = template
    with pytest.raises(ValueError):
        vmctl.validate_template(cfg, "broken")


def test_validate_datastore_returns_datastore(vmctl, cfg):
    datastore = vmctl.validate_datastore(cfg, "datastore1")
    assert datastore["path"] == "/vmfs/volumes/datastore1"


def test_validate_datastore_rejects_unknown_datastore(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_datastore(cfg, "datastore9")


def test_validate_datastore_rejects_datastore_without_path(vmctl, cfg):
    cfg["datastores"]["broken"] = {"deleted_dir": "_deleted"}
    with pytest.raises(ValueError):
        vmctl.validate_datastore(cfg, "broken")


def test_resolve_target_datastore_uses_default(vmctl, cfg):
    assert vmctl.resolve_target_datastore(cfg) == "datastore1"


def test_resolve_target_datastore_honours_request(vmctl, cfg):
    assert vmctl.resolve_target_datastore(cfg, "datastore2") == "datastore2"


def test_resolve_target_datastore_requires_a_default(vmctl, cfg):
    cfg["esxi"].pop("default_datastore")
    with pytest.raises(ValueError):
        vmctl.resolve_target_datastore(cfg)


def test_resolve_target_datastore_rejects_unknown_default(vmctl, cfg):
    cfg["esxi"]["default_datastore"] = "datastore9"
    with pytest.raises(ValueError):
        vmctl.resolve_target_datastore(cfg)


def test_validate_template_placement_accepts_allowed_datastore(vmctl, cfg):
    template = vmctl.validate_template(cfg, "alma10")
    vmctl.validate_template_placement(template, "datastore2")


def test_validate_template_placement_rejects_denied_datastore(vmctl, cfg):
    template = vmctl.validate_template(cfg, "alma10")
    template["allowed_datastores"] = ["datastore1"]
    with pytest.raises(ValueError):
        vmctl.validate_template_placement(template, "datastore2")


def test_validate_template_placement_falls_back_to_template_datastore(vmctl, cfg):
    template = vmctl.validate_template(cfg, "alma10")
    template.pop("allowed_datastores")
    vmctl.validate_template_placement(template, "datastore1")
    with pytest.raises(ValueError):
        vmctl.validate_template_placement(template, "datastore2")


def test_validate_limits_accepts_values_at_the_maximum(vmctl, cfg):
    vmctl.validate_limits(cfg, 8, 32768, 300)


def test_validate_limits_rejects_cpu_above_maximum(vmctl, cfg):
    with pytest.raises(ValueError, match="cpu"):
        vmctl.validate_limits(cfg, 9, 1024, 100)


def test_validate_limits_rejects_ram_above_maximum(vmctl, cfg):
    with pytest.raises(ValueError, match="ram"):
        vmctl.validate_limits(cfg, 4, 32769, 100)


def test_validate_limits_rejects_disk_above_maximum(vmctl, cfg):
    with pytest.raises(ValueError, match="disk"):
        vmctl.validate_limits(cfg, 4, 1024, 301)


def test_validate_limits_falls_back_to_builtin_defaults(vmctl):
    with pytest.raises(ValueError, match="cpu"):
        vmctl.validate_limits({}, 9, 1024, 100)
