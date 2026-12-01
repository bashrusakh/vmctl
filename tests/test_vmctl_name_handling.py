"""Name handling of `bin/vmctl`.

Three defects are covered here:

* issue #48 - the VM-name rule was not applied by every command: `vmctl
  status` built its state path straight from the argument, so a name could
  point at a file outside the state directory, and the VM-name rule accepted
  a name containing `..` that the path rule refused.
* issue #47 - `load_env()` and `load_install_env()` bound their default path
  in the signature, so the module constants could not be redirected.
* issue #20 - the default hostname replaced every character outside
  `[a-z0-9-]`, so a dotted name lost the dots of its FQDN.
"""
import argparse
import itertools
import json
import pathlib
import re

import pytest

DS_PATH = "/vmfs/volumes/datastore1"


def _accepted(check, *args):
    """Return whether `check` accepts the given arguments."""
    try:
        check(*args)
    except ValueError:
        return False
    return True


def _old_default_hostname(name):
    """The hostname derivation `create_vm()` used before issue #20."""
    return re.sub(r'[^a-z0-9-]', '-', name.lower())


# --- one name rule for every command that accepts a name ---------------------


@pytest.mark.parametrize(
    "name",
    ["../../secret", "../secret", "..", "a..b", "a/../../b", "vm/evil", "vm..x"],
)
def test_status_rejects_a_name_that_is_not_a_valid_vm_name(vmctl, sandbox, name):
    with pytest.raises(ValueError, match="invalid vm name"):
        vmctl.status_vm(argparse.Namespace(name=name))


def test_status_does_not_read_a_file_outside_the_state_directory(vmctl, sandbox, monkeypatch):
    """The traversal name must be refused before any path is built."""
    outside = sandbox / "secret.json"
    outside.write_text(json.dumps({"vm_name": "OUTSIDE", "token": "TOP-SECRET"}), encoding="utf-8")

    reads = []
    original_read = vmctl.json_read

    def spy(path, default=None):
        reads.append(pathlib.Path(path))
        return original_read(path, default)

    monkeypatch.setattr(vmctl, "json_read", spy)

    with pytest.raises(ValueError, match="invalid vm name"):
        vmctl.status_vm(argparse.Namespace(name="../../secret"))

    assert reads == [], "no state file may be read for a rejected name"
    assert json.loads(outside.read_text(encoding="utf-8"))["token"] == "TOP-SECRET"


def test_status_reads_the_state_file_of_a_valid_name(vmctl, sandbox, capsys):
    vmctl.json_write_atomic(vmctl.STATE / "active" / "vm1.json", {"vm_name": "vm1", "status": "ready"})

    vmctl.status_vm(argparse.Namespace(name="vm1"))

    printed = json.loads(capsys.readouterr().out)
    assert printed["name"] == "vm1"
    assert printed["state_zone"] == "active"


@pytest.mark.parametrize("name", ["a..b", "vm..x", "x..", "a...b"])
def test_validate_vm_name_rejects_a_name_containing_dot_dot(vmctl, name):
    with pytest.raises(ValueError, match="invalid vm name"):
        vmctl.validate_vm_name(name)


@pytest.mark.parametrize("name", ["vm1", "a", "my_vm", "my.vm-1", "A" * 63])
def test_an_ordinary_name_is_accepted_by_both_rules(vmctl, cfg, name):
    vmctl.validate_vm_name(name)
    vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/{name}", name)


@pytest.mark.parametrize("name", ["vm1", "my_vm", "my.vm-1", "a.b", "a..b", "vm..x", "x.."])
def test_the_name_rule_and_the_path_rule_agree(vmctl, cfg, name):
    """A name the VM-name rule accepts is accepted by the path rule as well."""
    by_name_rule = _accepted(vmctl.validate_vm_name, name)
    by_path_rule = _accepted(
        vmctl.validate_safe_vm_path, cfg, "datastore1", f"{DS_PATH}/{name}", name
    )
    assert by_name_rule == by_path_rule, name


def test_every_name_the_vm_name_rule_accepts_is_a_safe_path_leaf(vmctl, cfg):
    """The two rules agree for every name the VM-name pattern allows."""
    alphabet = "aA0._-"
    for length in (1, 2, 3):
        for combination in itertools.product(alphabet, repeat=length):
            name = "".join(combination)
            if not vmctl.VM_RE.match(name):
                continue
            by_name_rule = _accepted(vmctl.validate_vm_name, name)
            by_path_rule = _accepted(
                vmctl.validate_safe_vm_path, cfg, "datastore1", f"{DS_PATH}/{name}", name
            )
            assert by_name_rule == by_path_rule, name


def test_the_tombstone_rule_keeps_its_own_accepted_set(vmctl):
    """The tombstone rule is not the VM-name rule (issue #23)."""
    tombstone = "a" * 63 + "-20260101-000000"
    vmctl.validate_deleted_name(tombstone)
    with pytest.raises(ValueError):
        vmctl.validate_vm_name(tombstone)
    with pytest.raises(ValueError):
        vmctl.validate_deleted_name("a..b-20260101-000000")


# --- the path constants are resolved at call time (issue #47) ----------------


def test_load_env_reads_the_patched_module_constant(vmctl, sandbox):
    (sandbox / "secrets" / "esxi.env").write_text("ESXI_HOST=esxi.example.test\n", encoding="utf-8")

    assert vmctl.load_env() == {"ESXI_HOST": "esxi.example.test"}


def test_load_env_follows_a_repointed_constant(vmctl, sandbox, tmp_path, monkeypatch):
    other = tmp_path / "other.env"
    other.write_text("ESXI_HOST=other.example.test\n", encoding="utf-8")
    monkeypatch.setattr(vmctl, "SECRETS_PATH", other)

    assert vmctl.load_env() == {"ESXI_HOST": "other.example.test"}


def test_load_env_prefers_an_explicit_path(vmctl, sandbox, tmp_path):
    (sandbox / "secrets" / "esxi.env").write_text("ESXI_HOST=default.example.test\n", encoding="utf-8")
    explicit = tmp_path / "explicit.env"
    explicit.write_text("ESXI_HOST=explicit.example.test\n", encoding="utf-8")

    assert vmctl.load_env(explicit) == {"ESXI_HOST": "explicit.example.test"}


def test_load_install_env_reads_the_patched_module_constant(vmctl, sandbox):
    (sandbox / "install.env").write_text("ESXI_HOST=esxi.example.test\n", encoding="utf-8")

    assert vmctl.load_install_env()["ESXI_HOST"] == "esxi.example.test"


def test_load_install_env_follows_a_repointed_constant(vmctl, sandbox, tmp_path, monkeypatch):
    other = tmp_path / "other-install.env"
    other.write_text("ESXI_HOST=other.example.test\n", encoding="utf-8")
    monkeypatch.setattr(vmctl, "INSTALL_ENV_PATH", other)

    assert vmctl.load_install_env()["ESXI_HOST"] == "other.example.test"


def test_load_install_env_prefers_an_explicit_path(vmctl, sandbox, tmp_path):
    (sandbox / "install.env").write_text("ESXI_HOST=default.example.test\n", encoding="utf-8")
    explicit = tmp_path / "explicit-install.env"
    explicit.write_text("ESXI_HOST=explicit.example.test\n", encoding="utf-8")

    assert vmctl.load_install_env(explicit)["ESXI_HOST"] == "explicit.example.test"


# --- the default hostname keeps the dots of a dotted name (issue #20) --------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("dozzle.itc.local", "dozzle.itc.local"),
        ("web.prod", "web.prod"),
        ("Dozzle.Itc.Local", "dozzle.itc.local"),
        ("a._b", "a--b"),
        ("web..prod", "web--prod"),
        ("my_vm", "my-vm"),
        ("vm1", "vm1"),
    ],
)
def test_default_hostname_derivation(vmctl, name, expected):
    assert vmctl.default_hostname(name) == expected


def test_the_dotted_default_hostname_is_valid(vmctl):
    vmctl.validate_hostname(vmctl.default_hostname("dozzle.itc.local"))


def test_no_name_that_produced_a_valid_hostname_loses_it(vmctl):
    """Every name that produced a valid hostname before still produces one."""
    alphabet = "aA0._-"
    for length in (1, 2, 3):
        for combination in itertools.product(alphabet, repeat=length):
            name = "".join(combination)
            if not vmctl.VM_RE.match(name):
                continue
            if not _accepted(vmctl.validate_hostname, _old_default_hostname(name)):
                continue
            vmctl.validate_hostname(vmctl.default_hostname(name))


def _create_args(name, hostname=None):
    return argparse.Namespace(
        name=name, hostname=hostname, template="alma10", cpu=0, ram_mb=1024, disk_gb=100,
        network="VM Network", datastore=None, user="hermes",
        ssh_key_file="/nonexistent/key.pub", ip="dhcp", gateway=None, dns=None,
    )


def _hostname_used_by_create(vmctl, monkeypatch, name, hostname=None):
    """The hostname `create_vm()` derives, captured before the request fails."""
    seen = []
    original = vmctl.validate_hostname

    def spy(host):
        seen.append(host)
        return original(host)

    monkeypatch.setattr(vmctl, "validate_hostname", spy)
    monkeypatch.setattr(vmctl, "load_env", lambda *args, **kwargs: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)

    with pytest.raises(ValueError, match="cpu must be positive"):
        vmctl.create_vm(_create_args(name, hostname))
    return seen


def test_create_uses_the_dotted_default_hostname(vmctl, sandbox_config, monkeypatch):
    assert _hostname_used_by_create(vmctl, monkeypatch, "dozzle.itc.local") == ["dozzle.itc.local"]


def test_create_keeps_an_explicit_hostname(vmctl, sandbox_config, monkeypatch):
    used = _hostname_used_by_create(vmctl, monkeypatch, "dozzle.itc.local", "other.example.com")
    assert used == ["other.example.com"]


def test_create_keeps_the_hostname_of_a_name_it_cannot_derive(vmctl, sandbox_config, monkeypatch):
    assert _hostname_used_by_create(vmctl, monkeypatch, "a._b") == ["a--b"]


def test_create_rejects_a_name_without_any_valid_hostname(vmctl, sandbox_config, monkeypatch):
    monkeypatch.setattr(vmctl, "load_env", lambda *args, **kwargs: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)

    with pytest.raises(ValueError, match="invalid hostname"):
        vmctl.create_vm(_create_args("vm-"))
