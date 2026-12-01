"""The disk capacity of a template, and the refusal of an undersized request.

`vmctl create` used to accept a `--disk-gb` value that was smaller than the
disk of the selected template, and to fail only after the disk was cloned:
the request reached ESXi, which refuses to shrink a disk, and the create left
the artifacts of a half-finished provisioning behind.

The capacity of a template disk is declared in the VMDK descriptor of that
disk, in 512-byte sectors, and it is the *virtual* size of the disk - the
size ESXi compares a request with. The allocated space of the disk on the
datastore is a different number for a thin or sparse disk.

The ESXi helper keeps its own no-shrink check as the final safeguard; the
client refuses the request before it creates any state and before it writes
anything to the datastore.
"""
import argparse
import pathlib
import subprocess

import pytest

from test_esxi_helper_paths import (  # noqa: F401  (the fixture of the helper suite)
    SELECTED_SHELL,
    SELECTED_SHELL_LABEL,
    stub_host,
)

GIB = 1024 ** 3

# A template disk of 40 GiB, declared the way a VMDK descriptor declares it:
# the size of the extents of the disk, in 512-byte sectors.
SECTORS_40GIB = 40 * GIB // 512

DESCRIPTOR_40GIB = (
    "# Disk DescriptorFile\n"
    "version=1\n"
    "CID=fffffffe\n"
    "parentCID=ffffffff\n"
    'createType="monolithicSparse"\n'
    f"RW {SECTORS_40GIB} SPARSE\n"
)

# The template of the configuration fixture, and the disk it names.
TEMPLATE_DISK = "template_alma10_cert.vmdk"
TEMPLATE_REL_DIR = "_templates/template_alma10_cert"
TEMPLATE_REL_DISK = f"{TEMPLATE_REL_DIR}/{TEMPLATE_DISK}"


@pytest.fixture(params=[SELECTED_SHELL], ids=[SELECTED_SHELL_LABEL])
def shell_argv(request):
    """The shell the helper tests run in - the POSIX shell the suite chose."""
    return request.param


# --- the fakes ----------------------------------------------------------------


class FakeHelper:
    """A fake ESXi helper that records the commands it was called with."""

    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = set(fail_on)

    def __call__(self, env, args, stdin=None, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command in self.fail_on:
            raise RuntimeError(f"ESXi helper {command} failed: injected")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=b"", stderr=b"")

    def commands(self):
        return [args[0] for args in self.calls]


class FakeGovc:
    """A fake govc that answers the download of the disk descriptor.

    The client reads the descriptor of the template disk through
    `govc datastore.download`, so the fake writes the descriptor into the
    file the download is asked for.

    The descriptor is read through a BOUNDED transfer: the client streams
    the download and stops it at the bound, so the fake answers that seam
    with the bytes of the descriptor.
    """

    def __init__(self, descriptor=None, fail_on=()):
        self.calls = []
        self.descriptor = descriptor
        self.fail_on = set(fail_on)
        self.bounded_downloads = []

    def __call__(self, env, args, check=True):
        args = list(args)
        self.calls.append(args)
        command = args[0] if args else ""
        if command in self.fail_on:
            raise RuntimeError(f"govc {command} failed: injected")
        if command == "datastore.download" and self.descriptor is not None:
            pathlib.Path(args[-1]).write_text(self.descriptor, encoding="utf-8")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    def download(self, env, datastore, rel_path, limit=None):
        """The bounded download of a datastore file."""
        self.bounded_downloads.append((datastore, rel_path, limit))
        if "datastore.download" in self.fail_on:
            raise RuntimeError("govc datastore.download failed: injected")
        return (self.descriptor or "").encode("utf-8")

    def downloads(self):
        """The paths of the files that were downloaded."""
        return [
            call[3] for call in self.calls
            if call and call[0] == "datastore.download"
        ]


def _install_seams(vmctl, monkeypatch, cfg, helper, govc):
    """Replace every seam the create path reaches out to."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {})
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    monkeypatch.setattr(vmctl, "helper_preflight_ok", lambda env: True)
    monkeypatch.setattr(
        vmctl, "_validate_guest_ssh_keypair", lambda path: "ssh-ed25519 AAAATEST vmctl-test"
    )
    monkeypatch.setattr(vmctl, "run_esxi_helper", helper)
    monkeypatch.setattr(vmctl, "run_govc", govc)
    monkeypatch.setattr(vmctl, "_govc_checked", lambda env, op, args: govc(env, args))
    monkeypatch.setattr(vmctl, "_govc_datastore_download", govc.download)
    return helper, govc


def _create_args(**overrides):
    args = argparse.Namespace(
        name="vm1", hostname=None, template="alma10", cpu=2, ram_mb=1024,
        disk_gb=20, network=None, datastore=None, user="hermes",
        ssh_key_file="/nonexistent/key.pub", ip="dhcp", gateway=None, dns=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def _template(cfg, **overrides):
    """The template of the configuration, with the given fields changed."""
    template = dict(cfg["templates"]["alma10"])
    template.update(overrides)
    return template


def _cfg_with(cfg, **overrides):
    """The configuration with the template changed."""
    cfg = dict(cfg)
    cfg["templates"] = dict(cfg["templates"])
    cfg["templates"]["alma10"] = _template(cfg, **overrides)
    return cfg


# --- the parsing of the descriptor -------------------------------------------


def test_the_descriptor_declares_the_virtual_capacity_of_the_disk(vmctl):
    """The capacity of a descriptor is the size of its extents, in bytes."""
    capacity = vmctl.parse_vmdk_capacity_bytes(DESCRIPTOR_40GIB)

    assert capacity == 40 * GIB


def test_a_flat_extent_declares_the_same_capacity(vmctl):
    """The type of the extent does not change the capacity of the disk."""
    capacity = vmctl.parse_vmdk_capacity_bytes(
        f'# Disk DescriptorFile\nversion=1\nRW {SECTORS_40GIB} FLAT "disk-flat.vmdk"\n'
    )

    assert capacity == 40 * GIB


def test_the_extents_of_a_split_disk_are_summed(vmctl):
    """A disk of several extents declares the sum of their sizes."""
    half = 20 * GIB // 512
    capacity = vmctl.parse_vmdk_capacity_bytes(
        "# Disk DescriptorFile\n"
        "version=1\n"
        'createType="twoGbMaxExtentSparse"\n'
        f"RW {half} SPARSE\n"
        f"RW {half} SPARSE\n"
    )

    assert capacity == 40 * GIB


@pytest.mark.parametrize(
    "descriptor, expected_gib",
    [
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="monolithicSparse"\n'
            f"RW {SECTORS_40GIB} SPARSE\n",
            40,
        ),
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="vmfsSparse"\n'
            f"RW {SECTORS_40GIB} VMFSSPARSE\n",
            40,
        ),
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="sesparse"\n'
            f"RW {SECTORS_40GIB} SESPARSE\n",
            40,
        ),
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="sesparse"\n'
            f"RW {SECTORS_40GIB} SE sparse\n",
            40,
        ),
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="monolithicFlat"\n'
            f'RW {SECTORS_40GIB} FLAT "disk-flat.vmdk"\n',
            40,
        ),
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="raw"\n'
            f"RW {SECTORS_40GIB} VMFSRAW\n",
            40,
        ),
        (
            "# Disk DescriptorFile\nversion=1\n"
            'createType="twoGbMaxExtentFlat"\n'
            f'RW {SECTORS_40GIB // 2} FLAT "disk-s001.vmdk"\n'
            f'RW {SECTORS_40GIB // 2} FLAT "disk-s002.vmdk"\n',
            40,
        ),
    ],
)
def test_the_descriptor_of_every_disk_format_is_read(vmctl, descriptor, expected_gib):
    """Every descriptor format a template disk can have is read.

    The type of the extent does not change the capacity of the disk, and a
    disk of several extents declares the sum of their sizes.
    """
    assert vmctl.parse_vmdk_capacity_bytes(descriptor) == expected_gib * GIB


def test_the_capacity_is_the_virtual_size_and_not_the_allocated_size(vmctl, tmp_path):
    """The size of the file on the datastore is not the capacity of the disk.

    A thin or sparse disk occupies far less space on the datastore than it
    is virtual, and the request is compared with the virtual size.
    """
    descriptor = tmp_path / TEMPLATE_DISK
    descriptor.write_text(DESCRIPTOR_40GIB, encoding="utf-8")

    capacity = vmctl.parse_vmdk_capacity_bytes(descriptor.read_text(encoding="utf-8"))

    assert capacity == 40 * GIB
    assert descriptor.stat().st_size < 1024


def test_a_descriptor_without_an_extent_is_reported(vmctl):
    """A descriptor the client cannot read a capacity from is not a capacity."""
    with pytest.raises(ValueError, match="no RW extent"):
        vmctl.parse_vmdk_capacity_bytes("# Disk DescriptorFile\nversion=1\n")


def test_an_unknown_extent_type_is_reported(vmctl):
    """An extent of an unknown type is reported, not guessed."""
    with pytest.raises(ValueError, match="extent type"):
        vmctl.parse_vmdk_capacity_bytes("RW 41943040 SOMETHINGELSE\n")


def test_an_extent_line_that_cannot_be_read_is_reported(vmctl):
    """An extent line the client does not understand is reported."""
    with pytest.raises(ValueError, match="extent line"):
        vmctl.parse_vmdk_capacity_bytes("RW not-a-number SPARSE\n")


@pytest.mark.parametrize(
    "capacity_bytes, expected_gib",
    [
        (40 * GIB, 40),
        (40 * GIB + 1, 41),
        (40 * GIB - 1, 40),
        (1, 1),
    ],
)
def test_a_capacity_is_rounded_up_to_a_whole_gib(vmctl, capacity_bytes, expected_gib):
    """A capacity that is not a whole number of GiB needs the next GiB.

    `--disk-gb` is counted in GiB, and a request below the capacity of the
    disk cannot be satisfied by ESXi.
    """
    assert vmctl.vmdk_capacity_to_gib(capacity_bytes) == expected_gib


# --- the refusal of an undersized request ------------------------------------


def test_a_request_below_the_template_disk_is_refused(vmctl, sandbox, monkeypatch, cfg):
    """The request is refused before the VM state and the datastore are touched."""
    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args(disk_gb=20))

    message = str(excinfo.value)
    # The message names the template, the minimum and the requested size.
    assert "alma10" in message
    assert "40G" in message
    assert "20G" in message
    # Nothing was written: the health check is stubbed, so not a single
    # helper command was sent - neither `mkdir-vm` nor `clone-disk`.
    assert helper.commands() == []
    for zone in vmctl.STATE_ZONES:
        assert not list((vmctl.STATE / zone).glob("*.json"))
    assert not (vmctl.STATE / "pending" / "vm1.json").exists()


def test_the_refusal_names_the_capacity_in_bytes(vmctl, sandbox, monkeypatch, cfg):
    """The capacity is reported in bytes as well, next to the GiB figure."""
    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args(disk_gb=20))

    assert str(40 * GIB) in str(excinfo.value)


def test_the_capacity_is_read_through_the_datastore_download(vmctl, sandbox, monkeypatch, cfg):
    """The descriptor is read the way the client reads the template VMX."""
    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    with pytest.raises(ValueError):
        vmctl.create_vm(_create_args(disk_gb=20))

    # The descriptor is read through a BOUNDED transfer: the download of the
    # disk file is stopped at the bound, so a template disk that holds its
    # descriptor in the data file is not transferred in full.
    assert govc.bounded_downloads == [
        ("datastore1", TEMPLATE_REL_DISK, vmctl.VMDK_DESCRIPTOR_HEAD_BYTES)
    ]


@pytest.mark.parametrize(
    "disk_gb, refused",
    [
        (39, True),
        (40, False),
        (41, False),
    ],
)
def test_the_boundary_of_the_template_disk(vmctl, sandbox, monkeypatch, cfg, disk_gb, refused):
    """A request below the disk of the template is refused, the rest is not.

    The request that equals the size of the template disk is the boundary:
    ESXi grows a disk but never shrinks one, so exactly that size is the
    smallest request that can be satisfied.
    """
    helper = FakeHelper(fail_on=["clone-disk"])
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    if refused:
        with pytest.raises(ValueError) as excinfo:
            vmctl.create_vm(_create_args(disk_gb=disk_gb))
        assert "alma10" in str(excinfo.value)
        # The create never reached the datastore.
        assert helper.commands() == []
        assert not (vmctl.STATE / "pending" / "vm1.json").exists()
        return

    # The request was not refused: the create went on to the datastore.
    with pytest.raises(RuntimeError, match="clone-disk"):
        vmctl.create_vm(_create_args(disk_gb=disk_gb))
    assert helper.commands() == ["probe-vm", "mkdir-vm", "clone-disk"]


def test_a_capacity_that_is_measured_ignores_the_declared_capacity(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The descriptor of the template disk is the capacity that is used.

    The declared capacity is the fallback for a descriptor that cannot be
    read; when the descriptor can be read, the disk itself decides.
    """
    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=10), helper, govc)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args(disk_gb=20))

    assert "40G" in str(excinfo.value)


def test_the_declared_capacity_is_used_when_the_descriptor_cannot_be_read(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A template that declares its capacity keeps working without a read."""
    helper = FakeHelper()
    govc = FakeGovc(fail_on=["datastore.download"])
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    with pytest.raises(ValueError) as excinfo:
        vmctl.create_vm(_create_args(disk_gb=20))

    message = str(excinfo.value)
    assert "alma10" in message
    assert "40G" in message
    assert "20G" in message
    assert helper.commands() == []


def test_a_capacity_that_cannot_be_determined_is_reported(
    vmctl, sandbox, monkeypatch, cfg,
):
    """A template whose capacity is unknown is reported, not guessed.

    Nothing is created when the capacity of the template disk is unknown:
    a request below it could not be refused, and the check exists to refuse
    it before the disk is cloned.
    """
    helper = FakeHelper()
    govc = FakeGovc(fail_on=["datastore.download"])
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=None), helper, govc)

    with pytest.raises(RuntimeError) as excinfo:
        vmctl.create_vm(_create_args(disk_gb=20))

    assert "alma10" in str(excinfo.value)
    assert helper.commands() == []
    for zone in vmctl.STATE_ZONES:
        assert not list((vmctl.STATE / zone).glob("*.json"))


def test_a_descriptor_that_cannot_be_read_is_reported(vmctl, sandbox, monkeypatch, cfg):
    """A descriptor of a format the client does not know is reported."""
    helper = FakeHelper()
    govc = FakeGovc(descriptor="RW 41943040 SOMETHINGELSE\n")
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    with pytest.raises(ValueError, match="extent type"):
        vmctl.create_vm(_create_args(disk_gb=20))

    assert helper.commands() == []


def test_a_template_outside_the_template_root_is_refused(vmctl, sandbox, monkeypatch, cfg):
    """The descriptor is only read from under the template root."""
    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    outside = _cfg_with(cfg, path="/vmfs/volumes/datastore1/other/template", disk_gb=40)
    _install_seams(vmctl, monkeypatch, outside, helper, govc)

    with pytest.raises(RuntimeError, match="_templates/"):
        vmctl.create_vm(_create_args(disk_gb=20))

    assert govc.downloads() == []
    assert govc.bounded_downloads == []
    assert helper.commands() == []


@pytest.mark.parametrize(
    "disk",
    [
        "../other/disk.vmdk",
        "sub/dir/disk.vmdk",
        "..",
        "/etc/passwd",
    ],
)
def test_a_disk_outside_the_template_directory_is_refused(
    vmctl, sandbox, monkeypatch, cfg, disk,
):
    """The descriptor is only read from inside the template directory."""
    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk=disk, disk_gb=40), helper, govc)

    with pytest.raises(RuntimeError, match="unsafe template disk"):
        vmctl.create_vm(_create_args(disk_gb=20))

    assert govc.downloads() == []
    assert govc.bounded_downloads == []
    assert helper.commands() == []


# --- the ESXi side keeps its own no-shrink check -----------------------------


def test_the_helper_refuses_to_shrink_the_disk(stub_host):
    """The no-shrink check of the helper stays the final safeguard."""
    vm_dir = stub_host.write_vm()
    (vm_dir / "vm1.vmdk").write_text(DESCRIPTOR_40GIB, encoding="utf-8")

    result = stub_host.run("expand-disk datastore1 vm1 20")

    assert result.returncode != 0
    assert result.stdout.strip() == ""
    assert "cannot shrink disk" in result.stderr
    # The disk was not touched.
    assert stub_host.vmkfstools_calls() == []


def test_the_helper_grows_the_disk_to_the_requested_size(stub_host):
    """A request at or above the size of the disk is grown by the helper."""
    vm_dir = stub_host.write_vm()
    (vm_dir / "vm1.vmdk").write_text(DESCRIPTOR_40GIB, encoding="utf-8")

    result = stub_host.run("expand-disk datastore1 vm1 40")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK: disk is already 40G; no expand needed"

    result = stub_host.run("expand-disk datastore1 vm1 60")

    assert result.returncode == 0, result.stderr
    assert any("-X 60G" in call for call in stub_host.vmkfstools_calls())


def test_the_client_and_the_helper_agree_on_the_boundary(stub_host, vmctl, sandbox, monkeypatch, cfg):
    """The smallest request the client accepts is the one the helper accepts.

    The client refuses a request below the disk of the template, and the
    helper refuses to shrink a disk: both rules are the same rule, so the
    boundary of one is the boundary of the other.
    """
    vm_dir = stub_host.write_vm()
    (vm_dir / "vm1.vmdk").write_text(DESCRIPTOR_40GIB, encoding="utf-8")

    assert stub_host.run("expand-disk datastore1 vm1 39").returncode != 0
    assert stub_host.run("expand-disk datastore1 vm1 40").returncode == 0

    helper = FakeHelper()
    govc = FakeGovc(descriptor=DESCRIPTOR_40GIB)
    _install_seams(vmctl, monkeypatch, _cfg_with(cfg, disk_gb=40), helper, govc)

    with pytest.raises(ValueError):
        vmctl.create_vm(_create_args(disk_gb=39))
    assert helper.commands() == []
