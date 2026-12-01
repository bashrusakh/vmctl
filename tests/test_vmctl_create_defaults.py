"""The defaults of `vmctl create` (issue #32).

`vmctl create` used to require `--cpu`, `--ram-mb`, `--disk-gb`, `--user` and
`--ssh-key-file` on every invocation. They are optional now:

* the resources of the VM - the cpu, the ram and the size of the disk - come
  from the selected template (`templates.<template>.defaults`);
* the access parameters - the guest user and the guest-login key - come from
  the global defaults (`defaults`);
* an explicit flag always wins over a default.

The defaults are resolved and validated before the state of the VM is written
and before the datastore is touched, and a default that is not configured is
reported by name instead of being guessed.

A default key is validated exactly like a key given on the command line: the
validation of the guest-login keypair is the same check in both cases.
"""
import argparse
import base64
import gzip
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

from test_vmctl_installer_config import effective_env, run_write_local_config

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-full-stack.sh"

SSH_KEYGEN = shutil.which("ssh-keygen")

requires_ssh_keygen = pytest.mark.skipif(
    SSH_KEYGEN is None,
    reason="ssh-keygen is required to generate throwaway key material",
)

GIB = 1024 ** 3
SECTORS_40GIB = 40 * GIB // 512

DESCRIPTOR_40GIB = (
    "# Disk DescriptorFile\n"
    "version=1\n"
    'createType="monolithicSparse"\n'
    f"RW {SECTORS_40GIB} SPARSE\n"
)

VMX_TEXT = (
    '.encoding = "UTF-8"\n'
    'displayName = "template_alma10_cert"\n'
    'numvcpus = "2"\n'
    'memSize = "4096"\n'
    'scsi0:0.fileName = "template_alma10_cert.vmdk"\n'
    'ethernet0.connectionType = "nat"\n'
)


# --- the fakes ----------------------------------------------------------------


class FakeHelper:
    """A fake ESXi helper that answers the calls of the create path."""

    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = set(fail_on)

    def __call__(self, env, args, stdin=None, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command in self.fail_on:
            raise RuntimeError(f"ESXi helper {command} failed: injected")
        # The `register` command relays the output of `vim-cmd`, whose last
        # line is the VMID.
        stdout = b"42\n" if command == "register" else b"OK\n"
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=stdout, stderr=b"")

    def commands(self):
        return [args[0] for args in self.calls]

    def call(self, command):
        """The argument vector of the first call of a command."""
        for args in self.calls:
            if args and args[0] == command:
                return args
        raise AssertionError(f"the helper was not called with {command}: {self.calls}")


class FakeGovc:
    """A fake govc that answers the reads of the create path."""

    def __init__(self, descriptor=DESCRIPTOR_40GIB, vmx_text=VMX_TEXT):
        self.calls = []
        self.descriptor = descriptor
        self.vmx_text = vmx_text
        self.bounded_downloads = []
        self.uploaded_vmx = None
        self.guestinfo = {}

    def __call__(self, env, args, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command == "datastore.download" and self.vmx_text:
            # The template VMX is downloaded into a local temporary file.
            pathlib.Path(args[-1]).write_text(self.vmx_text, encoding="utf-8")
        if command == "datastore.upload":
            # ['datastore.upload', '-ds', <datastore>, <local file>, <remote>]
            self.uploaded_vmx = pathlib.Path(args[3]).read_text(encoding="utf-8")
        if command == "vm.change":
            for value in args[args.index("-e") + 1::2]:
                if value.startswith("guestinfo.userdata="):
                    self.guestinfo["userdata"] = value.split("=", 1)[1]
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    def download(self, env, datastore, rel_path, limit=None):
        """The bounded download of a datastore file."""
        self.bounded_downloads.append((datastore, rel_path, limit))
        return self.descriptor.encode("utf-8")


def make_keypair(directory, name):
    """Generate a throwaway guest-login keypair; return (private, public)."""
    private = pathlib.Path(directory) / name
    subprocess.run(
        [
            SSH_KEYGEN, "-q", "-t", "ed25519", "-N", "",
            "-C", "vmctl-test@example", "-f", str(private),
        ],
        check=True,
        capture_output=True,
    )
    return private, pathlib.Path(str(private) + ".pub")


def _cfg_with_defaults(cfg, *, template_defaults=None, global_defaults=None, drop_template=()):
    """The configuration with the defaults of the create added."""
    result = dict(cfg)
    template = dict(cfg["templates"]["alma10"])
    defaults = {"cpu": 2, "ram_mb": 4096, "disk_gb": 40}
    if template_defaults is not None:
        defaults = dict(template_defaults)
    for key in drop_template:
        defaults.pop(key, None)
    template["defaults"] = defaults
    result["templates"] = dict(cfg["templates"])
    result["templates"]["alma10"] = template
    result["defaults"] = dict(
        global_defaults
        if global_defaults is not None
        else {"user": "vmctl", "ssh_key_file": "/nonexistent/guest_ssh_key.pub"}
    )
    return result


def _create_args(**overrides):
    """The arguments of a create that gives no resource and no access."""
    args = argparse.Namespace(
        name="vm1", hostname=None, template="alma10",
        cpu=None, ram_mb=None, disk_gb=None,
        network=None, datastore=None, user=None, ssh_key_file=None,
        ip="dhcp", gateway=None, dns=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _install_seams(vmctl, monkeypatch, cfg, helper, govc, *, stub_preflight=True):
    """Replace every seam the create path reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    if stub_preflight:
        monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    monkeypatch.setattr(vmctl, "run_govc", govc)
    monkeypatch.setattr(vmctl, "_govc_checked", lambda env, op, args: govc(env, args))
    monkeypatch.setattr(vmctl, "_govc_datastore_download", govc.download)
    monkeypatch.setattr(vmctl, "_wait_cloudinit_ready", lambda *a, **k: True)
    monkeypatch.setattr(vmctl, "_ssh_ready", lambda *a, **k: True)
    monkeypatch.setattr(vmctl, "_refresh_mac_from_esxi", lambda *a, **k: "00:0c:29:aa:bb:cc")
    return helper, govc


def _guest_user(govc):
    """The guest user of the cloud-init payload the create injected."""
    raw = gzip.decompress(base64.b64decode(govc.guestinfo["userdata"])).decode("utf-8")
    return yaml.safe_load(raw.split("\n", 1)[1])["users"][0]["name"]


def _nothing_was_created(vmctl, helper):
    """No state was written and no helper command changed anything.

    The `preflight` is the only command that may have been sent: it is a
    health check that changes nothing on the host.
    """
    assert helper.commands() == ["preflight"], helper.calls
    for zone in vmctl.STATE_ZONES:
        assert not list((vmctl.STATE / zone).glob("*.json"))


# --- the defaults are used ----------------------------------------------------


@requires_ssh_keygen
def test_a_create_with_only_a_name_and_a_template_uses_the_defaults(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """The concise create works when every default is configured."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(public)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    vmctl.create_vm(_create_args())

    # The resources of the VM are the ones of the template ...
    assert 'numvcpus = "2"' in govc.uploaded_vmx
    assert 'memSize = "4096"' in govc.uploaded_vmx
    # ... the disk is the one of the template ...
    assert helper.call("expand-disk") == ["expand-disk", "datastore1", "vm1", "40"]
    # ... and the guest user is the configured default.
    assert _guest_user(govc) == "vmctl"
    # The key of the default is the key that was validated.
    assert str(private) not in govc.guestinfo["userdata"]


@requires_ssh_keygen
@pytest.mark.parametrize(
    "flag, value, expected",
    [
        ("cpu", 8, 'numvcpus = "8"'),
        ("ram_mb", 16384, 'memSize = "16384"'),
    ],
)
def test_an_explicit_flag_wins_over_the_default_of_the_template(
    vmctl, sandbox, monkeypatch, cfg, tmp_path, flag, value, expected,
):
    """An explicit flag means what it says, whatever the template says."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(public)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    vmctl.create_vm(_create_args(**{flag: value}))

    assert expected in govc.uploaded_vmx
    # The other resources still come from the template.
    other = 'memSize = "4096"' if flag == "cpu" else 'numvcpus = "2"'
    assert other in govc.uploaded_vmx


@requires_ssh_keygen
def test_an_explicit_disk_size_wins_over_the_default_of_the_template(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """An explicit disk size is the one that is asked for."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(public)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    vmctl.create_vm(_create_args(disk_gb=60))

    assert helper.call("expand-disk") == ["expand-disk", "datastore1", "vm1", "60"]


@requires_ssh_keygen
def test_an_explicit_user_wins_over_the_default(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """An explicit guest user is the user of the new VM."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(public)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    vmctl.create_vm(_create_args(user="hermes"))

    assert _guest_user(govc) == "hermes"


@requires_ssh_keygen
def test_an_explicit_key_wins_over_the_default(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """An explicit guest key is the key of the new VM."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    other_private, other_public = make_keypair(tmp_path, "other_ssh_key")
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(public)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    vmctl.create_vm(_create_args(ssh_key_file=str(other_public)))

    raw = gzip.decompress(base64.b64decode(govc.guestinfo["userdata"])).decode("utf-8")
    authorized = yaml.safe_load(raw.split("\n", 1)[1])["users"][0]["ssh_authorized_keys"]
    assert authorized == [other_public.read_text(encoding="utf-8").strip()]
    assert str(other_private) not in govc.guestinfo["userdata"]


# --- a missing default is reported --------------------------------------------


@pytest.mark.parametrize(
    "missing, message",
    [
        ("cpu", "template alma10 has no default cpu"),
        ("ram_mb", "template alma10 has no default ram_mb"),
    ],
)
def test_a_missing_resource_default_is_reported_by_name(
    vmctl, sandbox, monkeypatch, cfg, missing, message,
):
    """A resource that is not configured anywhere is reported, not guessed."""
    defaults = {"cpu": 2, "ram_mb": 4096, "disk_gb": 40}
    defaults.pop(missing)
    configured = _cfg_with_defaults(cfg, template_defaults=defaults)
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args())

    assert message in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


@requires_ssh_keygen
def test_the_capacity_of_the_template_is_the_default_disk_size(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """A template that declares no disk size falls back to its capacity.

    The capacity is the smallest size ESXi can satisfy for that template, so
    it is a default disk size that works.
    """
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg,
        template_defaults={"cpu": 2, "ram_mb": 4096},
        global_defaults={"user": "vmctl", "ssh_key_file": str(public)},
    )
    # The template declares the capacity of its disk, and no disk size.
    configured["templates"]["alma10"]["disk_gb"] = 40
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    vmctl.create_vm(_create_args())

    assert helper.call("expand-disk") == ["expand-disk", "datastore1", "vm1", "40"]


def test_a_missing_disk_default_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A template that declares neither is reported, not guessed.

    The size of the disk of the VMs that are created from a template is a
    choice, and it has to be configured as one.
    """
    configured = _cfg_with_defaults(cfg, template_defaults={"cpu": 2, "ram_mb": 4096})
    configured["templates"]["alma10"].pop("disk_gb", None)
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args())

    assert "template alma10 has no default disk size" in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


@pytest.mark.parametrize(
    "missing, message",
    [
        ("user", "no default guest user is configured"),
        ("ssh_key_file", "no default guest ssh key is configured"),
    ],
)
def test_a_missing_access_default_is_reported_by_name(
    vmctl, sandbox, monkeypatch, cfg, missing, message,
):
    """An access parameter that is not configured is reported, not guessed."""
    defaults = {"user": "vmctl", "ssh_key_file": "/nonexistent/guest_ssh_key.pub"}
    defaults.pop(missing)
    configured = _cfg_with_defaults(cfg, global_defaults=defaults)
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args())

    assert message in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


def test_a_default_that_is_not_a_whole_number_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A default that is not a number is reported, not guessed."""
    configured = _cfg_with_defaults(
        cfg, template_defaults={"cpu": "two", "ram_mb": 4096, "disk_gb": 40}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args())

    assert "must be a whole number" in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


# --- the default key is validated like an explicit one ------------------------


@requires_ssh_keygen
def test_a_default_key_that_is_a_private_key_is_refused(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """A default key goes through the same validation as an explicit one."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(private)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises((ValueError, RuntimeError)) as excinfo:
        vmctl.create_vm(_create_args())

    assert "private key" in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


@requires_ssh_keygen
def test_a_default_key_whose_pair_does_not_match_is_refused(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """A default key is checked against its private half as well."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    other_private, other_public = make_keypair(tmp_path, "other_ssh_key")
    # The public half of one keypair, the private half of another one.
    mismatched = tmp_path / "mismatched.pub"
    mismatched.write_text(public.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "mismatched").write_bytes(other_private.read_bytes())
    os.chmod(tmp_path / "mismatched", 0o600)
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(mismatched)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises((ValueError, RuntimeError)) as excinfo:
        vmctl.create_vm(_create_args())

    assert "mismatch" in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


@requires_ssh_keygen
def test_a_default_key_with_an_insecure_private_key_is_refused(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """The permissions of the private half of a default key are checked."""
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    os.chmod(private, 0o644)
    configured = _cfg_with_defaults(
        cfg, global_defaults={"user": "vmctl", "ssh_key_file": str(public)}
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc, stub_preflight=False)

    with pytest.raises((ValueError, RuntimeError)) as excinfo:
        vmctl.create_vm(_create_args())

    assert "permissions" in str(excinfo.value)
    _nothing_was_created(vmctl, helper)


@requires_ssh_keygen
def test_a_default_disk_size_below_the_capacity_is_reported_with_its_source(
    vmctl, sandbox, monkeypatch, cfg, tmp_path,
):
    """A default disk size the host cannot satisfy names the configuration.

    The capacity of the template disk is measured, so the refusal is never a
    guess: the default disk size has to be at least the capacity, and the
    error says which configuration has to change.
    """
    private, public = make_keypair(tmp_path, "guest_ssh_key")
    configured = _cfg_with_defaults(
        cfg,
        template_defaults={"cpu": 2, "ram_mb": 4096, "disk_gb": 20},
        global_defaults={"user": "vmctl", "ssh_key_file": str(public)},
    )
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, configured, helper, govc)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args())

    message = str(excinfo.value)
    assert "requires a disk of at least 40G" in message
    assert "the default disk size is 20G" in message
    assert "templates.alma10.defaults.disk_gb" in message


# --- the configuration surface ------------------------------------------------


def install_env(**overrides):
    """The installer environment the renderer reads."""
    env = {
        "ESXI_HOST": "esxi.example.test",
        "SSH_USER": "vmctl-ssh",
        "APP_DIR": "/srv/hermes-vmctl",
        "DEFAULT_DATASTORE": "datastore1",
        "DEFAULT_NETWORK": "VM Network",
        "VM_DISK_FORMAT": "thin",
        "DATASTORES": "datastore1",
        "ALLOWED_NETWORKS": "VM Network",
        "MAX_CPU": "8",
        "MAX_RAM_MB": "32768",
        "MAX_DISK_GB": "300",
        "MAX_VMS_TOTAL": "20",
        "MAX_VMS_PER_REQUEST": "1",
        "PROTECTED_VMS": "hermes",
        "VMCTL_TEMPLATES_JSON": json.dumps(
            {
                "alma10": {
                    "datastore": "datastore1",
                    "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
                    "vmx": "template_alma10_cert.vmx",
                    "disk": "template_alma10_cert.vmdk",
                    "disk_gb": 40,
                    "defaults": {"cpu": 2, "ram_mb": 4096, "disk_gb": 40},
                }
            }
        ),
    }
    env.update(overrides)
    return env


def test_the_renderer_produces_the_defaults_of_the_create(vmctl):
    """The defaults of the create are part of the generated configuration."""
    cfg = vmctl.render_cfg_from_install_env(install_env())

    assert cfg["defaults"] == {
        "user": "vmctl",
        "ssh_key_file": "/srv/hermes-vmctl/secrets/guest_ssh_key.pub",
    }


def test_the_renderer_takes_the_guest_defaults_from_the_installer_environment(vmctl):
    """The installer environment supplies the guest user and the guest key."""
    cfg = vmctl.render_cfg_from_install_env(
        install_env(GUEST_USER="hermes", GUEST_SSH_KEY_FILE="/root/.ssh/id_ed25519.pub")
    )

    assert cfg["defaults"] == {
        "user": "hermes",
        "ssh_key_file": "/root/.ssh/id_ed25519.pub",
    }


def test_the_renderer_carries_the_resource_defaults_of_a_template(vmctl):
    """The resources of a template are part of the generated configuration."""
    cfg = vmctl.render_cfg_from_install_env(install_env())

    assert cfg["templates"]["alma10"]["defaults"] == {
        "cpu": 2,
        "ram_mb": 4096,
        "disk_gb": 40,
    }


def test_the_installer_renders_the_same_defaults_as_the_renderer(vmctl, tmp_path):
    """The configuration the installer installs does not drift from the renderer.

    The installer generates the configuration that is installed, and the
    drift check compares it with the configuration the renderer produces. A
    difference in the defaults would make every create refuse to run.

    The installer renders the configuration with the renderer of the tool, so
    the configuration it installs is the rendered one - this test is what
    proves that the delegation is in place and not only intended.
    """
    env = install_env(
        GUEST_USER="hermes",
        GUEST_SSH_KEY_FILE="/srv/hermes-vmctl/secrets/guest_ssh_key.pub",
    )

    completed, app_dir = run_write_local_config(tmp_path, env)

    assert completed.returncode == 0, completed.stderr
    installed = (app_dir / "config" / "vmctl.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(installed) == vmctl.render_cfg_from_install_env(
        effective_env(env, app_dir)
    )


def test_the_defaults_of_the_create_are_compared_by_the_drift_check(vmctl):
    """A default that differs from the installed one is drift."""
    expected = vmctl.render_cfg_from_install_env(install_env())
    live = json.loads(json.dumps(expected))
    live["defaults"]["user"] = "hermes"

    ok, details = vmctl._drift_summary(live, expected)

    assert ok is False
    assert "defaults.user" in details


def test_the_sample_configuration_carries_the_defaults(vmctl):
    """The configuration in the repository documents the defaults."""
    cfg = yaml.safe_load(
        (REPO_ROOT / "config" / "vmctl.yaml").read_text(encoding="utf-8")
    )

    assert cfg["defaults"]["user"]
    assert cfg["defaults"]["ssh_key_file"]
    for name, template in cfg["templates"].items():
        assert set(template["defaults"]) == {"cpu", "ram_mb", "disk_gb"}, name
