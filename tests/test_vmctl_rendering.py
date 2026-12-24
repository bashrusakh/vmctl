"""Rendering helpers of `bin/vmctl`: cloud-init payloads and VMX files."""
import yaml


def parse_vmx(text):
    """Parse `key = value` / `key = "value"` lines into a dict."""
    parsed = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        key, _, value = line.partition(" = ")
        parsed[key.strip()] = value.strip().strip('"')
    return parsed


def test_render_metadata_contains_instance_and_hostname(vmctl):
    metadata = yaml.safe_load(vmctl.render_metadata("vmctl-vm1-abcd1234", "vm1"))

    assert metadata["instance-id"] == "vmctl-vm1-abcd1234"
    assert metadata["local-hostname"] == "vm1"
    assert metadata["wait-on-network"] == {"ipv4": True}
    assert metadata["redact"] == ["userdata", "vendordata"]


def test_render_userdata_is_cloud_config_with_ssh_key(vmctl):
    text = vmctl.render_userdata("clouduser", "ssh-ed25519 AAAAKEY test@example")

    assert text.startswith("#cloud-config\n")
    userdata = yaml.safe_load(text.split("\n", 1)[1])
    user = userdata["users"][0]
    assert user["name"] == "clouduser"
    assert user["groups"] == "wheel"
    assert user["shell"] == "/bin/bash"
    assert user["ssh_authorized_keys"] == ["ssh-ed25519 AAAAKEY test@example"]
    assert userdata["ssh_pwauth"] is False
    assert userdata["disable_root"] is True
    assert userdata["growpart"]["mode"] == "auto"
    assert userdata["resize_rootfs"] is True
    assert any("vmtoolsd" in cmd for cmd in userdata["runcmd"])


def test_render_userdata_carries_the_memory_tuning(vmctl):
    text = vmctl.render_userdata("clouduser", "ssh-ed25519 AAAAKEY test@example")
    userdata = yaml.safe_load(text.split("\n", 1)[1])

    files = userdata["write_files"]
    assert [f["path"] for f in files] == [vmctl.MEMORY_TUNING_PATH]
    assert files[0]["permissions"] == "0755"
    assert files[0]["content"] == vmctl.MEMORY_TUNING_SCRIPT

    runcmd = userdata["runcmd"]
    assert runcmd[0] == vmctl.MEMORY_TUNING_PATH
    assert any("systemd-zram-setup@zram0.service" in cmd for cmd in runcmd)
    # The tuning has to run before the marker the create waits for.
    marker = next(i for i, cmd in enumerate(runcmd) if "guestinfo.vmctl.cloudinit_status ready" in cmd)
    assert runcmd.index(vmctl.MEMORY_TUNING_PATH) < marker


def test_render_vmx_minimal_sets_hardware_and_markers(vmctl):
    vmx = vmctl.render_vmx_minimal(
        "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z", "rhel9-64"
    )

    parsed = parse_vmx(vmx)
    assert parsed["displayName"] == "vm1"
    assert parsed["guestOS"] == "rhel9-64"
    assert parsed["firmware"] == "efi"
    assert parsed["numvcpus"] == "4"
    assert parsed["memSize"] == "8192"
    assert parsed["scsi0:0.fileName"] == "vm1.vmdk"
    assert parsed["ethernet0.networkName"] == "VM Network"
    assert parsed["ethernet0.addressType"] == "generated"
    assert parsed["guestinfo.vmctl.managed"] == "true"
    assert parsed["guestinfo.vmctl.owner"] == "vmctl"
    assert parsed["guestinfo.vmctl.name"] == "vm1"
    assert parsed["guestinfo.vmctl.state_uuid"] == "uuid-1"
    assert parsed["guestinfo.vmctl.instance_id"] == "inst-1"
    assert parsed["guestinfo.vmctl.created_at"] == "2024-01-01T00:00:00Z"


def test_render_vmx_minimal_honours_hot_add_flags(vmctl):
    vmx = vmctl.render_vmx_minimal(
        "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z",
        "rhel9-64", cpu_hot_add=False, memory_hot_add=False,
    )

    parsed = parse_vmx(vmx)
    assert parsed["vcpu.hotadd"] == "FALSE"
    assert parsed["mem.hotadd"] == "FALSE"


TEMPLATE_VMX = """\
# template header
displayName = "template-vm"
numvcpus = "1"
memSize = "512"
DISPLAYNAME = "template-vm"
uuid.bios = "42424242-0000-0000-0000-000000000000"
uuid.location = "00:0c:29:aa:bb:cc"
ethernet0.address = "00:0c:29:aa:bb:cc"
ethernet0.addressType = "manual"
ethernet0.generatedAddress = "00:0c:29:aa:bb:cd"
migrate.hostlog = "hostlog"
checkpoint.vmstate = "state"
snapshot.action = "keep"
scsi0:0.redo = ""
scsi0.virtualDev = "pvscsi"
scsi0:0.present = "TRUE"
not a key value line
"""


def test_sanitize_or_render_vmx_keeps_allowed_template_keys(vmctl):
    vmx = vmctl.sanitize_or_render_vmx(
        TEMPLATE_VMX, "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z"
    )

    parsed = parse_vmx(vmx)
    assert parsed["scsi0.virtualDev"] == "pvscsi"
    assert parsed["scsi0:0.present"] == "TRUE"


def test_sanitize_or_render_vmx_overrides_forced_keys(vmctl):
    vmx = vmctl.sanitize_or_render_vmx(
        TEMPLATE_VMX, "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z"
    )

    parsed = parse_vmx(vmx)
    assert parsed["displayName"] == "vm1"
    assert parsed["numvcpus"] == "4"
    assert parsed["memSize"] == "8192"
    assert parsed["ethernet0.networkName"] == "VM Network"
    assert parsed["ethernet0.addressType"] == "generated"
    assert parsed["scsi0:0.fileName"] == "vm1.vmdk"
    assert parsed["guestinfo.vmctl.name"] == "vm1"
    assert parsed["guestinfo.vmctl.state_uuid"] == "uuid-1"
    assert parsed["guestinfo.vmctl.instance_id"] == "inst-1"

    # Forced entries are emitted as quoted values.
    assert 'displayName = "vm1"' in vmx


def test_sanitize_or_render_vmx_drops_banned_and_malformed_lines(vmctl):
    vmx = vmctl.sanitize_or_render_vmx(
        TEMPLATE_VMX, "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z"
    )

    parsed = parse_vmx(vmx)
    for banned in (
        "uuid.bios",
        "uuid.location",
        "ethernet0.address",
        "ethernet0.generatedaddress",
        "migrate.hostlog",
        "checkpoint.vmstate",
        "snapshot.action",
        "scsi0:0.redo",
    ):
        assert banned not in {key.lower() for key in parsed}

    assert "# template header" not in vmx
    assert "not a key value line" not in vmx
    assert "manual" not in vmx
    assert vmx.endswith("\n")


def test_sanitize_or_render_vmx_matches_forced_keys_case_insensitively(vmctl):
    vmx = vmctl.sanitize_or_render_vmx(
        TEMPLATE_VMX, "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z"
    )

    # The template spells the key as `DISPLAYNAME`; it must not survive.
    assert "template-vm" not in vmx
    assert vmx.count("displayName") == 1


def test_sanitize_or_render_vmx_honours_hot_add_flags(vmctl):
    vmx = vmctl.sanitize_or_render_vmx(
        TEMPLATE_VMX, "vm1", 4, 8192, "VM Network", "uuid-1", "inst-1", "2024-01-01T00:00:00Z",
        cpu_hot_add=False, memory_hot_add=True,
    )

    parsed = parse_vmx(vmx)
    assert parsed["vcpu.hotadd"] == "FALSE"
    assert parsed["mem.hotadd"] == "TRUE"
