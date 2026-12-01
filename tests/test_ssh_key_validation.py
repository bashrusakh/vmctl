"""Validation of the guest-login ssh keypair used by `vmctl create`.

`--ssh-key-file` names the PUBLIC half of the operator's guest-login keypair:
the public key is installed in the guest user's `authorized_keys`, the private
half (the same path without a trailing `.pub`) is used for the local ssh
readiness check. Only a valid OpenSSH public key may be accepted, and private
key material must never reach cloud-init / GuestInfo.

All key material used here is generated on the fly with `ssh-keygen` into
`tmp_path`; nothing from the host's key store is used and no key material is
written to the repository.
"""
import argparse
import base64
import gzip
import json
import os
import pathlib
import shutil
import subprocess

import pytest
import yaml

SSH_KEYGEN = shutil.which('ssh-keygen')

requires_ssh_keygen = pytest.mark.skipif(
    SSH_KEYGEN is None,
    reason='ssh-keygen is required to generate throwaway key material',
)

# Key validation failures are raised as SshKeyError, which derives from both
# ValueError (bad input) and RuntimeError (unusable environment); the
# preserved private key permission check raises a plain RuntimeError. Accept
# either flavour here.
KEY_ERROR = (ValueError, RuntimeError)

TEMPLATES = {
    "alma10": {
        "datastore": "datastore1",
        "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
        "vmx": "template_alma10_cert.vmx",
        "disk": "template_alma10_cert.vmdk",
        # The virtual capacity of the template disk, in GiB. The create
        # compares a request with it, and it is the fallback that is used
        # when the VMDK descriptor of the template disk cannot be read.
        "disk_gb": 20,
        "allowed_datastores": ["datastore1"],
    },
}


def make_keypair(directory, name, *, key_type='ed25519', comment='vmctl-test@example',
                 passphrase='', extra=()):
    """Generate a throwaway keypair with ssh-keygen; return (private, public)."""
    private = pathlib.Path(directory) / name
    cmd = [
        SSH_KEYGEN, '-q', '-t', key_type, '-N', passphrase, '-C', comment,
        '-f', str(private), *extra,
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    os.chmod(private, 0o600)
    return private, pathlib.Path(str(private) + '.pub')


def write_key(directory, name, content, *, mode=0o600):
    """Write a key file with explicit content and return its path."""
    path = pathlib.Path(directory) / name
    path.write_text(content, encoding='utf-8')
    os.chmod(path, mode)
    return path


# --- accepted input ----------------------------------------------------------

@requires_ssh_keygen
def test_valid_ed25519_public_key_is_accepted(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')

    key = vmctl._validate_guest_ssh_keypair(str(public))

    assert key.startswith('ssh-ed25519 ')
    assert key == public.read_text(encoding='utf-8').strip()


@requires_ssh_keygen
def test_valid_rsa_public_key_is_accepted(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_rsa', key_type='rsa', extra=('-b', '2048'))

    key = vmctl._validate_guest_ssh_keypair(str(public))

    assert key.startswith('ssh-rsa ')


@requires_ssh_keygen
def test_valid_ecdsa_public_key_is_accepted(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ecdsa', key_type='ecdsa', extra=('-b', '256'))

    key = vmctl._validate_guest_ssh_keypair(str(public))

    assert key.startswith('ecdsa-sha2-nistp256 ')


# --- rejected input ----------------------------------------------------------

@requires_ssh_keygen
def test_openssh_private_key_file_is_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(private))

    assert 'PRIVATE KEY' in str(excinfo.value)


@requires_ssh_keygen
def test_pem_rsa_private_key_file_is_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_rsa', key_type='rsa', extra=('-m', 'PEM', '-b', '2048'))

    assert private.read_text(encoding='utf-8').startswith('-----BEGIN RSA PRIVATE KEY-----')

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(private))

    assert 'PRIVATE KEY' in str(excinfo.value)


@pytest.mark.parametrize(
    "header",
    [
        '-----BEGIN RSA PRIVATE KEY-----',
        '-----BEGIN EC PRIVATE KEY-----',
        '-----BEGIN DSA PRIVATE KEY-----',
        '-----BEGIN PRIVATE KEY-----',
    ],
)
def test_pem_private_key_files_are_rejected(vmctl, tmp_path, header):
    path = write_key(
        tmp_path, 'id_pem',
        f'{header}\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu\n'
        f'-----END {header.strip("-").replace("BEGIN ", "").replace(" ", "")}-----\n',
    )

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert header in str(excinfo.value)


def test_putty_private_key_file_is_rejected(vmctl, tmp_path):
    path = write_key(
        tmp_path, 'id_putty',
        'PuTTY-User-Key-File-2: ssh-ed25519\nEncryption: none\nComment: vmctl-test\n',
    )

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert 'PuTTY-User-Key-File-' in str(excinfo.value)


@pytest.mark.parametrize("content", ['', '   ', '\n\n', '\t \n \n'])
def test_empty_or_whitespace_only_file_is_rejected(vmctl, tmp_path, content):
    path = write_key(tmp_path, 'id_empty', content)

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert 'empty' in str(excinfo.value)


@pytest.mark.parametrize(
    "content",
    [
        'not a key at all\n',
        'ssh-ed25519\n',
        'ssh-ed25519 !!!not-base64!!!\n',
        'ssh-dss AAAAB3NzaC1kc3MAAACBAJunk user@example\n',
        'ssh-ed25519 AAAAKEY user@example\n',
        'ssh-ed25519 AAAA user@example\n',
    ],
)
def test_malformed_public_key_content_is_rejected(vmctl, tmp_path, content):
    path = write_key(tmp_path, 'id_malformed', content)

    with pytest.raises(KEY_ERROR):
        vmctl._validate_guest_ssh_keypair(str(path))


@requires_ssh_keygen
def test_two_key_entries_in_one_file_are_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')
    other_private, other_public = make_keypair(tmp_path, 'id_other')

    path = write_key(
        tmp_path, 'id_two.pub',
        public.read_text(encoding='utf-8') + other_public.read_text(encoding='utf-8'),
        mode=0o644,
    )

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert 'exactly one' in str(excinfo.value)


def test_certificate_key_type_is_rejected(vmctl, tmp_path):
    path = write_key(
        tmp_path, 'id_cert.pub',
        'ssh-ed25519-cert-v01@openssh.com AAAAC3NzaC1lZDI1NTE5AAAAIExample user@example\n',
        mode=0o644,
    )

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert 'unsupported key type' in str(excinfo.value)


def test_control_characters_are_rejected(vmctl, tmp_path):
    path = write_key(tmp_path, 'id_ctrl.pub', 'ssh-ed25519 AAA\x00AAAKEY user@example\n', mode=0o644)

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert 'control characters' in str(excinfo.value)


def test_public_key_blob_that_declares_another_type_is_rejected(vmctl, tmp_path):
    def ssh_string(raw):
        return len(raw).to_bytes(4, 'big') + raw

    blob = base64.b64encode(
        ssh_string(b'ssh-rsa') + ssh_string(b'\x01') + ssh_string(b'\x02')
    ).decode('ascii')
    path = write_key(tmp_path, 'id_wrongtype.pub', f'ssh-ed25519 {blob} user@example\n', mode=0o644)

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(path))

    assert 'declares type' in str(excinfo.value)


def test_missing_public_key_file_is_rejected(vmctl, tmp_path):
    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(tmp_path / 'does-not-exist.pub'))

    assert 'not found' in str(excinfo.value)


# --- keypair matching --------------------------------------------------------

@requires_ssh_keygen
def test_mismatched_keypair_is_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')
    other_private, other_public = make_keypair(tmp_path, 'id_other')

    # `id_ed25519.pub` now carries the public half of a different keypair.
    write_key(tmp_path, 'id_ed25519.pub', other_public.read_text(encoding='utf-8'), mode=0o644)

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(public))

    assert 'mismatch' in str(excinfo.value)


@requires_ssh_keygen
def test_missing_matching_private_key_is_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')
    public_only = write_key(tmp_path, 'lonely.pub', public.read_text(encoding='utf-8'), mode=0o644)

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(public_only))

    assert 'private key not found' in str(excinfo.value)


@requires_ssh_keygen
def test_permissive_private_key_is_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')
    os.chmod(private, 0o644)

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(public))

    assert 'insecure private key permissions' in str(excinfo.value)


@requires_ssh_keygen
def test_passphrase_protected_private_key_is_rejected(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519', passphrase='not-a-real-passphrase')

    with pytest.raises(KEY_ERROR) as excinfo:
        vmctl._validate_guest_ssh_keypair(str(public))

    message = str(excinfo.value)
    assert 'private key' in message
    assert 'passphrase' in message


def test_private_key_path_rule_drops_the_pub_suffix(vmctl):
    assert vmctl._private_key_from_pub_path('/home/u/.ssh/id_ed25519.pub') == '/home/u/.ssh/id_ed25519'
    assert vmctl._private_key_from_pub_path('/home/u/.ssh/id_ed25519') == '/home/u/.ssh/id_ed25519'


# --- what reaches cloud-init -------------------------------------------------

@requires_ssh_keygen
def test_valid_pair_installs_only_the_public_half_in_cloud_init(vmctl, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')

    key = vmctl._validate_guest_ssh_keypair(str(public))
    userdata = vmctl.render_userdata('hermes', key)

    cloud_config = yaml.safe_load(userdata.split('\n', 1)[1])
    assert cloud_config['users'][0]['ssh_authorized_keys'] == [key]

    # No private key material may appear in the cloud-init payload.
    assert 'PRIVATE KEY' not in userdata
    private_body = [
        line for line in private.read_text(encoding='utf-8').splitlines()
        if line and not line.startswith('-----')
    ]
    for line in private_body:
        assert line not in userdata


@pytest.mark.parametrize(
    "content",
    [
        '-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ\n'
        '-----END OPENSSH PRIVATE KEY-----\n',
        'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPqQV0oUIFhQ4TBWnCUzY1UtD32Rj+E35B6JIPZwup0V\n'
        'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPqQV0oUIFhQ4TBWnCUzY1UtD32Rj+E35B6JIPZwup0V\n',
    ],
)
def test_render_userdata_refuses_private_key_material(vmctl, content):
    with pytest.raises(KEY_ERROR):
        vmctl.render_userdata('hermes', content)


# --- the create path rejects before any state or ESXi change ----------------

def _install_sandbox_environment(vmctl, sandbox, monkeypatch):
    """Write an install.env, the matching config and the helper secrets.

    `load_env()` and `load_install_env()` bind their default path at import
    time, so the sandboxed path constants do not reach them; both are
    redirected here explicitly.
    """
    install_env = {
        'ESXI_HOST': 'esxi.example.test',
        'SSH_USER': 'vmctl-ssh',
        'APP_DIR': '/srv/hermes-vmctl',
        'DEFAULT_DATASTORE': 'datastore1',
        'DEFAULT_NETWORK': 'VM Network',
        'DATASTORES': 'datastore1',
        'ALLOWED_NETWORKS': 'VM Network',
        'MAX_CPU': '8',
        'MAX_RAM_MB': '32768',
        'MAX_DISK_GB': '300',
        'MAX_VMS_TOTAL': '20',
        'MAX_VMS_PER_REQUEST': '1',
        'PROTECTED_VMS': 'hermes',
        'VMCTL_TEMPLATES_JSON': json.dumps(TEMPLATES),
    }
    (sandbox / 'install.env').write_text(
        ''.join(f'{key}={value}\n' for key, value in install_env.items()),
        encoding='utf-8',
    )
    # Derive the config from the same install.env so no drift is reported.
    cfg = vmctl.render_cfg_from_install_env(install_env)
    (sandbox / 'config' / 'vmctl.yaml').write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding='utf-8',
    )
    secrets = {
        'ESXI_HOST': 'esxi.example.test',
        'ESXI_USER': 'vmctl-ssh',
        'ESXI_SSH_KEY': '/srv/hermes-vmctl/secrets/vmctl_ssh_key',
        'GOVC_URL': 'https://esxi.example.test',
    }
    (sandbox / 'secrets' / 'esxi.env').write_text(
        ''.join(f'{key}={value}\n' for key, value in secrets.items()),
        encoding='utf-8',
    )
    monkeypatch.setattr(vmctl, 'load_install_env', lambda path=None: dict(install_env))
    monkeypatch.setattr(vmctl, 'load_env', lambda path=None: dict(secrets))


def _create_args(ssh_key_file):
    return argparse.Namespace(
        name='vm1', hostname=None, template='alma10', cpu=2, ram_mb=4096, disk_gb=20,
        network=None, datastore=None, user='hermes', ssh_key_file=str(ssh_key_file),
        ip='dhcp', gateway=None, dns=None,
    )


@requires_ssh_keygen
def test_create_vm_rejects_private_key_before_pending_state_or_esxi_change(
    vmctl, sandbox, monkeypatch, tmp_path,
):
    _install_sandbox_environment(vmctl, sandbox, monkeypatch)
    private, public = make_keypair(tmp_path, 'id_ed25519')

    helper_calls = []

    def fake_helper(env, args, stdin=None, check=True):
        helper_calls.append(list(args))
        return subprocess.CompletedProcess(args=['ssh', *args], returncode=0, stdout=b'OK', stderr=b'')

    monkeypatch.setattr(vmctl, 'run_esxi_helper', fake_helper)

    with pytest.raises(KEY_ERROR):
        vmctl.create_vm(_create_args(private))

    # The key is validated before the pending state is written ...
    assert not vmctl._state_path('pending', 'vm1').exists()
    assert not vmctl._state_path('failed', 'vm1').exists()
    # ... and before the VM is created on ESXi (only the read-only preflight ran).
    assert helper_calls == [['preflight']]


@requires_ssh_keygen
def test_create_vm_installs_only_the_public_half_in_the_guestinfo_userdata(
    vmctl, sandbox, monkeypatch, tmp_path,
):
    _install_sandbox_environment(vmctl, sandbox, monkeypatch)
    private, public = make_keypair(tmp_path, 'id_ed25519')

    guestinfo = {}

    def fake_helper(env, args, stdin=None, check=True):
        out = b'42\n' if args and args[0] == 'register' else b'OK\n'
        return subprocess.CompletedProcess(args=['ssh', *args], returncode=0, stdout=out, stderr=b'')

    def fake_govc(env, args, check=True):
        if args and args[0] == 'vm.change':
            for value in args[args.index('-e') + 1::2]:
                if value.startswith('guestinfo.userdata='):
                    guestinfo['userdata'] = value.split('=', 1)[1]
        return subprocess.CompletedProcess(args=args, returncode=0, stdout='', stderr='')

    monkeypatch.setattr(vmctl, 'run_esxi_helper', fake_helper)
    monkeypatch.setattr(vmctl, 'run_govc', fake_govc)
    monkeypatch.setattr(vmctl, '_govc_checked', lambda env, op, args: fake_govc(env, args))
    monkeypatch.setattr(vmctl, '_wait_cloudinit_ready', lambda *a, **k: True)
    monkeypatch.setattr(vmctl, '_ssh_ready', lambda *a, **k: True)
    monkeypatch.setattr(vmctl, '_refresh_mac_from_esxi', lambda *a, **k: '00:0c:29:aa:bb:cc')

    vmctl.create_vm(_create_args(public))

    # The payload that is injected into GuestInfo carries the public half only.
    userdata = gzip.decompress(base64.b64decode(guestinfo['userdata'])).decode('utf-8')
    public_key = public.read_text(encoding='utf-8').strip()
    cloud_config = yaml.safe_load(userdata.split('\n', 1)[1])
    assert cloud_config['users'][0]['ssh_authorized_keys'] == [public_key]
    assert 'PRIVATE KEY' not in userdata
    for line in private.read_text(encoding='utf-8').splitlines():
        if line and not line.startswith('-----'):
            assert line not in userdata


# --- the readiness check keeps using the private key -------------------------

@requires_ssh_keygen
def test_ssh_readiness_check_uses_the_matching_private_key(vmctl, monkeypatch, tmp_path):
    private, public = make_keypair(tmp_path, 'id_ed25519')
    captured = {}

    class _Completed:
        returncode = 0
        stdout = ''
        stderr = ''

    def fake_run(cmd, **kwargs):
        captured['cmd'] = list(cmd)
        return _Completed()

    monkeypatch.setattr(vmctl.subprocess, 'run', fake_run)

    assert vmctl._ssh_ready('192.0.2.10', 'hermes', str(public)) is True
    assert str(private) in captured['cmd']
    assert str(public) not in captured['cmd']
