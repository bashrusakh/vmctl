"""Input limits of `bin/vmctl`: resource bounds, tombstone names and the
anchoring of the name patterns.

Three validation defects are covered here:

* issue #29 - `validate_limits()` only checked the upper bounds, so a zero or
  negative cpu/ram/disk request was accepted and failed later, after
  provisioning had already started.
* issue #23 - `vmctl purge` validated its argument with the VM-name rule (max
  63 characters), so the tombstone that `vmctl delete` generates for a VM name
  of 48 characters or more could never be purged through the CLI.
* the trailing-newline hole in `VM_RE`, which is anchored with `$` and
  therefore also matches before a trailing newline, unlike `HOST_RE`.
"""
import argparse
import datetime as dt
import inspect
import itertools
import pathlib
import re
import shutil
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BOOTSTRAP_SCRIPT = REPO_ROOT / "scripts" / "bootstrap-esxi-side.sh"

# The tombstone `delete_vm()` generates: <vm-name>-<YYYYMMDD-HHMMSS>.
TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"
TIMESTAMP = "20260101-000000"

DS_PATH = "/vmfs/volumes/datastore1"
DELETED_DIR = f"{DS_PATH}/_deleted"

# The longest VM name, and the tombstone it produces.
MAX_VM_NAME_LEN = 63
MAX_TOMBSTONE_LEN = MAX_VM_NAME_LEN + 1 + len(TIMESTAMP)


# --- resource limits (issue #29) --------------------------------------------


@pytest.mark.parametrize(
    "cpu, ram_mb, disk_gb",
    [
        (0, 1024, 100),
        (-1, 1024, 100),
        (4, 0, 100),
        (4, -1, 100),
        (4, 1024, 0),
        (4, 1024, -1),
    ],
)
def test_validate_limits_rejects_non_positive_resources(vmctl, cfg, cpu, ram_mb, disk_gb):
    """Zero and negative resources are refused, not passed on to ESXi."""
    with pytest.raises(ValueError):
        vmctl.validate_limits(cfg, cpu, ram_mb, disk_gb)


def test_validate_limits_rejects_all_zero_resources(vmctl, cfg):
    with pytest.raises(ValueError):
        vmctl.validate_limits(cfg, 0, 0, 0)


@pytest.mark.parametrize(
    "cpu, ram_mb, disk_gb, expected",
    [
        (0, 1024, 100, "cpu"),
        (-1, 1024, 100, "cpu"),
        (4, 0, 100, "ram"),
        (4, -1, 100, "ram"),
        (4, 1024, 0, "disk"),
        (4, 1024, -1, "disk"),
    ],
)
def test_validate_limits_names_the_rejected_resource(
    vmctl, cfg, cpu, ram_mb, disk_gb, expected
):
    with pytest.raises(ValueError, match=expected):
        vmctl.validate_limits(cfg, cpu, ram_mb, disk_gb)


def test_validate_limits_accepts_one_of_each_resource(vmctl, cfg):
    """The lower boundary is exactly "positive": 1 is the smallest request."""
    vmctl.validate_limits(cfg, 1, 1, 1)


def test_validate_limits_still_accepts_the_maximum(vmctl, cfg):
    vmctl.validate_limits(cfg, 8, 32768, 300)


@pytest.mark.parametrize(
    "cpu, ram_mb, disk_gb, message",
    [
        (9, 1024, 100, "cpu above limit"),
        (4, 32769, 100, "ram above limit"),
        (4, 1024, 301, "disk above limit"),
    ],
)
def test_validate_limits_still_rejects_above_the_maximum(
    vmctl, cfg, cpu, ram_mb, disk_gb, message
):
    """The existing upper-bound messages are unchanged."""
    with pytest.raises(ValueError) as excinfo:
        vmctl.validate_limits(cfg, cpu, ram_mb, disk_gb)
    assert str(excinfo.value) == message


def test_validate_limits_falls_back_to_builtin_defaults(vmctl):
    """The built-in defaults still apply when the config has no limits."""
    with pytest.raises(ValueError, match="cpu above limit"):
        vmctl.validate_limits({}, 9, 1024, 100)


# --- tombstone names (issue #23) --------------------------------------------


def _delete_timestamp_format(vmctl):
    """Return the timestamp format `delete_vm()` uses for the tombstone."""
    source = inspect.getsource(vmctl.delete_vm)
    match = re.search(r"strftime\((['\"])([^'\"]+)\1\)", source)
    assert match, "the tombstone timestamp format could not be found in delete_vm()"
    return match.group(2)


@pytest.mark.parametrize("vm_name_len", [47, 48, MAX_VM_NAME_LEN])
def test_validate_deleted_name_accepts_a_generated_tombstone(vmctl, vm_name_len):
    """Every tombstone `delete_vm()` can generate must be purgeable."""
    vm_name = "a" * vm_name_len
    vmctl.validate_vm_name(vm_name)

    tombstone = f"{vm_name}-{TIMESTAMP}"
    vmctl.validate_deleted_name(tombstone)


def test_the_longest_generated_tombstone_is_accepted(vmctl):
    """A 63-character VM name produces a 79-character tombstone."""
    stamp = dt.datetime(2026, 1, 2, 3, 4, 5).strftime(_delete_timestamp_format(vmctl))
    tombstone = f"{'a' * MAX_VM_NAME_LEN}-{stamp}"

    assert len(tombstone) == MAX_TOMBSTONE_LEN
    vmctl.validate_deleted_name(tombstone)


def test_the_vm_name_rule_cannot_stand_in_for_the_tombstone_rule(vmctl):
    """The tombstone rule is a separate rule, not a loosened VM-name rule."""
    tombstone = f"{'a' * MAX_VM_NAME_LEN}-{TIMESTAMP}"

    with pytest.raises(ValueError):
        vmctl.validate_vm_name(tombstone)
    vmctl.validate_deleted_name(tombstone)


@pytest.mark.parametrize(
    "name",
    [
        "a" * 92,  # longer than the ESXi helper's limit
        "vm/evil-20260101-000000",  # path separator
        "vm\\evil-20260101-000000",  # path separator
        "a..b-20260101-000000",  # parent-directory reference
        "..-20260101-000000",
        "-leading-20260101-000000",  # first character not alphanumeric
        ".leading-20260101-000000",
        "vm name-20260101-000000",  # not in the accepted character set
        "vm$name-20260101-000000",
        "vm1-20260101-000000\n",  # trailing newline
        "",
        None,
    ],
)
def test_validate_deleted_name_rejects_unsafe_names(vmctl, name):
    with pytest.raises(ValueError):
        vmctl.validate_deleted_name(name)


def test_validate_deleted_name_accepts_the_helper_limit(vmctl):
    """91 characters is the length the ESXi helper still accepts."""
    vmctl.validate_deleted_name("a" * vmctl.DELETED_NAME_MAX_LEN)


def test_validate_deleted_name_rejects_one_character_past_the_helper_limit(vmctl):
    with pytest.raises(ValueError):
        vmctl.validate_deleted_name("a" * (vmctl.DELETED_NAME_MAX_LEN + 1))


def test_every_short_valid_vm_name_produces_an_accepted_tombstone(vmctl):
    """No valid VM name may be left without a purgeable tombstone."""
    alphabet = "aA0._-"
    for length in (1, 2, 3):
        for combination in itertools.product(alphabet, repeat=length):
            name = "".join(combination)
            if not name[0].isalnum() or ".." in name:
                continue
            vmctl.validate_deleted_name(f"{name}-{TIMESTAMP}")


@pytest.mark.parametrize("name", ["a..b", "vm..x", "x.."])
def test_a_vm_name_with_dot_dot_never_produces_a_tombstone(vmctl, cfg, name):
    """The '..' rule of the tombstone cannot strand a tombstone.

    `validate_vm_name()` rejects a name containing '..' itself, and the create
    path rejects it in `validate_safe_vm_path()` as well, so such a VM is never
    created and `delete_vm()` never generates a tombstone for it. The tombstone
    rule rejects '..' exactly like the ESXi helper does.
    """
    with pytest.raises(ValueError, match="invalid vm name"):
        vmctl.validate_vm_name(name)
    with pytest.raises(ValueError, match="unsafe vm name"):
        vmctl.validate_safe_vm_path(cfg, "datastore1", f"{DS_PATH}/{name}", name)
    with pytest.raises(ValueError):
        vmctl.validate_deleted_name(f"{name}-{TIMESTAMP}")


# --- the tombstone rule and the ESXi helper must agree -----------------------


def _helper_function_source(name):
    """Return the source of one function of the generated ESXi helper."""
    text = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{re.escape(name)}\(\)\s*\{{.*?^\}}", text, re.S | re.M)
    assert match, f"{name}() not found in {BOOTSTRAP_SCRIPT}"
    return match.group(0)


def _helper_accepts_deleted_name(tmp_path, name):
    """Run the ESXi helper's own `safe_deleted_name()` on a name."""
    script = tmp_path / "safe_deleted_name.sh"
    script.write_text(_helper_function_source("safe_deleted_name"), encoding="utf-8")
    completed = subprocess.run(
        ["sh", "-c", '. "$1"; shift; safe_deleted_name "$1"', "sh", str(script), name],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return completed.returncode == 0


def test_deleted_name_pattern_matches_the_helper_pattern(vmctl):
    """The client rule and the helper rule must accept the same names.

    The helper's pattern is anchored with `^`/`$` because grep matches line by
    line; the client rule is anchored with `\\A`/`\\Z` so that a name with an
    embedded newline cannot slip through. The character set and the length
    limit are the same on both sides.
    """
    source = _helper_function_source("safe_deleted_name")
    grep = re.search(r"grep -Eq '([^']+)'", source)
    assert grep, "safe_deleted_name() does not use a grep -Eq pattern"

    helper_pattern = grep.group(1)
    assert helper_pattern.replace("^", r"\A").replace("$", r"\Z") == vmctl.DELETED_NAME_RE.pattern

    repeat = re.search(r"\{0,(\d+)\}", helper_pattern)
    assert repeat, "the helper's deleted-name pattern has no length limit"
    assert vmctl.DELETED_NAME_MAX_LEN == 1 + int(repeat.group(1))


@pytest.mark.parametrize(
    "name",
    [
        "vm1-20260101-000000",
        "a" * 91,
        "a" * 92,
        "vm/evil",
        "a..b",
        "-leading",
        ".leading",
        "vm name",
        "vm$name",
        "a" * 63 + "-20260101-000000",
    ],
)
def test_deleted_name_validator_agrees_with_the_helper(vmctl, tmp_path, name):
    """The client-side rule decides exactly what the helper would decide."""
    if not shutil.which("sh"):
        pytest.skip("no POSIX shell available: helper comparison skipped")

    helper_accepts = _helper_accepts_deleted_name(tmp_path, name)
    try:
        vmctl.validate_deleted_name(name)
        client_accepts = True
    except ValueError:
        client_accepts = False

    assert client_accepts == helper_accepts


# --- name anchoring (trailing newline) --------------------------------------


def test_validate_vm_name_rejects_a_trailing_newline(vmctl):
    """`$` also matches before a trailing newline; `\\Z` does not."""
    with pytest.raises(ValueError):
        vmctl.validate_vm_name("vm1\n")


def test_validate_deleted_name_rejects_a_trailing_newline(vmctl):
    """The tombstone rule is anchored like the VM-name rule, not like `$`."""
    with pytest.raises(ValueError):
        vmctl.validate_deleted_name("vm1-20260101-000000\n")


def test_validate_hostname_still_rejects_a_trailing_newline(vmctl):
    """The rule the VM-name pattern was missing is already the hostname rule."""
    with pytest.raises(ValueError):
        vmctl.validate_hostname("host\n")


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"cpu": 0}, "cpu must be positive"),
        ({"ram_mb": 0}, "ram must be positive"),
        ({"disk_gb": 0}, "disk must be positive"),
    ],
)
def test_create_rejects_non_positive_resources_before_touching_esxi(
    vmctl, sandbox, sandbox_config, monkeypatch, overrides, message
):
    """A non-positive resource is refused before any provisioning call.

    The rejection has to happen before `mkdir-vm` and `clone-disk` are sent
    to the ESXi helper, and before the pending state of the VM is written.
    """
    calls = []

    def fake_helper(env, args, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(vmctl, "load_env", lambda *args, **kwargs: {})
    # The install-env drift check needs an install.env file; it is unrelated
    # to the resource limits.
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", fake_helper)

    args = argparse.Namespace(
        name="vm1",
        hostname=None,
        template="alma10",
        cpu=2,
        ram_mb=1024,
        disk_gb=100,
        network="VM Network",
        datastore=None,
        user="vmuser",
        ssh_key_file="/nonexistent/key.pub",
        ip="dhcp",
        gateway=None,
        dns=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)

    with pytest.raises(ValueError, match=message):
        vmctl.create_vm(args)

    assert calls == [], "the ESXi helper must not be called for an invalid request"
    for zone in ("active", "pending", "failed", "deleted"):
        assert not (vmctl.STATE / zone).exists(), f"state was written in zone {zone}"


# --- the purge command accepts a generated tombstone -------------------------

def _write_deleted_tombstone(vmctl, vm_name, tombstone):
    """Write the state file `delete_vm()` would leave behind."""
    state = {
        "vm_name": vm_name,
        "state_uuid": "11111111-2222-3333-4444-555555555555",
        "status": "deleted",
        "target_datastore": "datastore1",
        "deleted_name": tombstone,
        "deleted_path": f"{DELETED_DIR}/{tombstone}",
    }
    vmctl.json_write_atomic(vmctl.STATE / "deleted" / f"{tombstone}.json", state)
    return state


@pytest.mark.parametrize("vm_name_len", [47, 48, MAX_VM_NAME_LEN])
def test_purge_accepts_a_generated_tombstone(
    vmctl, sandbox, sandbox_config, monkeypatch, vm_name_len
):
    """`vmctl purge` must accept the tombstone `vmctl delete` generated."""
    calls = []

    def fake_helper(env, args, **kwargs):
        calls.append(list(args))
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", fake_helper)
    # `load_env()` binds the secrets path as a default argument at import time,
    # so the sandbox cannot redirect it; the environment is not used here.
    monkeypatch.setattr(vmctl, "load_env", lambda *args, **kwargs: {})

    vm_name = "a" * vm_name_len
    tombstone = f"{vm_name}-{TIMESTAMP}"
    _write_deleted_tombstone(vmctl, vm_name, tombstone)

    vmctl.purge_vm(argparse.Namespace(name=tombstone))
    assert calls == [["purge", "datastore1", tombstone]]
    assert not (vmctl.STATE / "deleted" / f"{tombstone}.json").exists()
    assert (vmctl.STATE / "failed" / f"{tombstone}.purged.json").exists()
