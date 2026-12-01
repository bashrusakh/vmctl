"""The installer must validate the guest-login keypair (issue #37, guest half).

The `vmctl -> ESXi` helper keypair was validated by the installer: a private
key that cannot be read was replaced, a missing public half was rebuilt from
the private key, and a public half that belonged to another key was corrected
from it. The guest-login keypair of the VMs that are created had none of that:
the installer only generated the keypair when it was missing and then chmod'ed
the public half. A deleted `guest_ssh_key.pub` made that `chmod` fail and
aborted the installer, so an installation could neither be completed nor
repeated.

The guest-login keypair is a keypair of its own: the PUBLIC half is installed
in the guest, the PRIVATE half is used for the SSH access to the guest and
for the readiness check of a create. It must never be mixed up with the
`vmctl -> ESXi` helper keypair, and a valid keypair must never be rotated:
the public half of it is already installed in the guests that were created
from it.

The installer is a shell script that needs root, so its functions are
extracted from the script and sourced in a bash subprocess with stubbed
binaries: the assertions run against the code that is actually installed, and
they need neither root nor an ESXi host.
"""
import hashlib
import os
import pathlib
import re
import shutil
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-full-stack.sh"

GUEST_KEY_NAME = "guest_ssh_key"
HELPER_KEY_NAME = "vmctl_ssh_key"


def _extract_shell_functions(text: str, names) -> str:
    """Return the named top-level shell functions found in `text`.

    A function body ends at the first line that is exactly `}`, which is how
    the scripts are written. Extracting the functions keeps the assertions
    honest: they run the code that is actually deployed instead of a Python
    re-implementation.
    """
    lines = text.splitlines()
    found = {}
    index = 0
    while index < len(lines):
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{$", lines[index])
        one_liner = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{.*\}$", lines[index])
        if one_liner and one_liner.group(1) in names:
            found[one_liner.group(1)] = lines[index]
            index += 1
            continue
        if match and match.group(1) in names:
            body = [lines[index]]
            index += 1
            while index < len(lines) and lines[index] != "}":
                body.append(lines[index])
                index += 1
            if index >= len(lines):
                raise AssertionError(f"function {match.group(1)} is not terminated")
            body.append("}")
            found[match.group(1)] = "\n".join(body)
        index += 1

    missing = set(names) - set(found)
    if missing:
        raise AssertionError(f"shell functions not found in the script: {sorted(missing)}")
    return "\n\n".join(found[name] for name in sorted(found)) + "\n"


@pytest.fixture(scope="module")
def installer_functions() -> str:
    """The installer's guest-keypair functions."""
    return _extract_shell_functions(
        INSTALL_SCRIPT.read_text(encoding="utf-8"),
        {
            "ensure_guest_keypair",
            "generate_guest_keypair",
            "derive_public_key",
            "write_helper_public_key",
            "write_secret_file",
            "make_private_tmpdir",
            "random_hex",
            "run",
            "log",
            "die",
        },
    )


@pytest.fixture(scope="module")
def installer_password_functions() -> str:
    """The installer's generation of the keypairs and of the passwords."""
    return _extract_shell_functions(
        INSTALL_SCRIPT.read_text(encoding="utf-8"),
        {
            "generate_keys_and_passwords",
            "ensure_helper_keypair",
            "generate_helper_keypair",
            "ensure_guest_keypair",
            "generate_guest_keypair",
            "derive_public_key",
            "write_helper_public_key",
            "write_secret_file",
            "make_private_tmpdir",
            "random_hex",
            "rand_pass",
            "run",
            "log",
            "die",
        },
    )


SUDO_STUB = """#!/bin/sh
# A stub `sudo`: it drops the user option and runs the command as it is.
while [ $# -gt 0 ]; do
  case "$1" in
    -u) shift 2 ;;
    -H) shift ;;
    --) shift; break ;;
    *) break ;;
  esac
done
exec "$@"
"""

SSH_KEYGEN_STUB = """#!/bin/sh
# A stub `ssh-keygen`: it records every call and runs the real one.
for arg in "$@"; do
  printf '%s\\n' "$arg" >> "$SSH_KEYGEN_CALL_LOG"
done
printf 'CALL-END\\n' >> "$SSH_KEYGEN_CALL_LOG"
exec "$REAL_SSH_KEYGEN" "$@"
"""

CHOWN_STUB = """#!/bin/sh
# A stub `chown`: the test user and the test group do not exist on the host
# that runs the suite.
exit 0
"""

HOSTNAME_STUB = """#!/bin/sh
echo "vmctl-test-host"
"""


@pytest.fixture(scope="module")
def real_ssh_keygen() -> str:
    """The real `ssh-keygen`, which the stub forwards to."""
    path = shutil.which("ssh-keygen")
    if not path:
        pytest.skip("ssh-keygen is not available")
    return path


@pytest.fixture
def stub_bin(tmp_path, real_ssh_keygen):
    """A directory with the stubbed binaries of the installer."""
    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    for name, body in (
        ("sudo", SUDO_STUB),
        ("chown", CHOWN_STUB),
        ("hostname", HOSTNAME_STUB),
    ):
        path = stub_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    keygen = stub_dir / "ssh-keygen"
    keygen.write_text(
        SSH_KEYGEN_STUB.replace("$REAL_SSH_KEYGEN", real_ssh_keygen),
        encoding="utf-8",
    )
    keygen.chmod(0o755)
    return stub_dir


@pytest.fixture
def app_dir(tmp_path):
    """The application directory of a fake installation."""
    base = tmp_path / "hermes-vmctl"
    (base / "secrets").mkdir(parents=True)
    return base


def _run_bash(script: str, *args, env=None):
    """Run a bash snippet; return the completed process."""
    return subprocess.run(
        ["bash", "-c", script, "sh", *[str(arg) for arg in args]],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


def _guest_keypair_script(functions: pathlib.Path, app_dir: pathlib.Path) -> str:
    """A shell snippet that runs the guest-keypair step of the installer."""
    return (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'DRY_RUN=0\n'
        'ensure_guest_keypair "$APP_DIR/secrets/guest_ssh_key"\n'
    )


def _environment(tmp_path, stub_bin, app_dir, **extra):
    """The environment of a keypair run."""
    env = dict(os.environ)
    env.update(
        {
            "PATH": f"{stub_bin}:{env['PATH']}",
            "TMPDIR": str(tmp_path / "tmp"),
            "SSH_KEYGEN_CALL_LOG": str(tmp_path / "ssh-keygen-calls.log"),
        }
    )
    env.update({key: str(value) for key, value in extra.items()})
    (tmp_path / "tmp").mkdir(exist_ok=True)
    (tmp_path / "ssh-keygen-calls.log").write_text("", encoding="utf-8")
    return env


def _ssh_keygen_calls(tmp_path):
    """The recorded `ssh-keygen` calls, one list of arguments per call."""
    text = (tmp_path / "ssh-keygen-calls.log").read_text(encoding="utf-8")
    calls = []
    for block in text.split("CALL-END\n"):
        args = [line for line in block.splitlines() if line]
        if args:
            calls.append(args)
    return calls


def _generated_a_keypair(calls):
    """Whether one of the calls generated a key instead of deriving one."""
    return any("-t" in call for call in calls)


def _derived_public_key(private_path: pathlib.Path):
    """The public key that belongs to a private key, as (type, blob)."""
    completed = subprocess.run(
        ["ssh-keygen", "-y", "-P", "", "-f", str(private_path)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.split()[:2]


def _public_key_file(path: pathlib.Path):
    """The (type, blob) of a public key file."""
    return path.read_text(encoding="utf-8").split()[:2]


def _digest(path: pathlib.Path) -> str:
    """The checksum of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_keypair(directory: pathlib.Path, name: str):
    """Create a keypair with the real `ssh-keygen`; return its paths."""
    private = directory / name
    completed = subprocess.run(
        [
            "ssh-keygen",
            "-t",
            "rsa",
            "-b",
            "3072",
            "-f",
            str(private),
            "-N",
            "",
            "-C",
            "vmctl-test",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    return private, private.with_name(private.name + ".pub")


# ---------------------------------------------------------------------------
# The states of the guest-login keypair.
# ---------------------------------------------------------------------------


def test_a_missing_guest_key_is_generated(tmp_path, stub_bin, app_dir, installer_functions):
    """No keypair at all: the installer generates one."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)

    completed = _run_bash(
        _guest_keypair_script(functions, app_dir), str(functions), str(app_dir), env=env
    )

    assert completed.returncode == 0, completed.stderr
    private = app_dir / "secrets" / GUEST_KEY_NAME
    public = app_dir / "secrets" / (GUEST_KEY_NAME + ".pub")
    assert private.is_file()
    assert public.is_file()
    # The two halves belong together.
    assert _public_key_file(public) == _derived_public_key(private)
    assert _generated_a_keypair(_ssh_keygen_calls(tmp_path))


def test_an_unusable_guest_key_is_replaced(tmp_path, stub_bin, app_dir, installer_functions):
    """A private key that cannot be read is not accepted as an existing key."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    private = app_dir / "secrets" / GUEST_KEY_NAME
    private.write_text(
        "-----BEGIN OPENSSH PRIVATE KEY-----\nnot a key\n-----END OPENSSH PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    private.chmod(0o600)

    completed = _run_bash(
        _guest_keypair_script(functions, app_dir), str(functions), str(app_dir), env=env
    )

    assert completed.returncode == 0, completed.stderr
    public = app_dir / "secrets" / (GUEST_KEY_NAME + ".pub")
    assert public.is_file()
    # The unusable key was replaced by a usable one.
    assert _public_key_file(public) == _derived_public_key(private)
    assert _generated_a_keypair(_ssh_keygen_calls(tmp_path))


def test_a_valid_guest_keypair_is_kept(tmp_path, stub_bin, app_dir, installer_functions):
    """A valid keypair is never rotated: the guests keep their login."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    private, public = _make_keypair(app_dir / "secrets", GUEST_KEY_NAME)
    private_before = _digest(private)
    public_before = _digest(public)

    completed = _run_bash(
        _guest_keypair_script(functions, app_dir), str(functions), str(app_dir), env=env
    )

    assert completed.returncode == 0, completed.stderr
    # The keypair is untouched: not one byte of it changed.
    assert _digest(private) == private_before
    assert _digest(public) == public_before
    # No key was generated: the key was only read.
    assert not _generated_a_keypair(_ssh_keygen_calls(tmp_path))
    assert "is valid and is kept" in completed.stdout


def test_a_missing_public_half_is_rebuilt_from_the_private_key(
    tmp_path, stub_bin, app_dir, installer_functions
):
    """The public half is reconstructed when it is missing.

    This is the defect the installer had: the `chmod` of the missing file
    failed and aborted the installer.
    """
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    private, public = _make_keypair(app_dir / "secrets", GUEST_KEY_NAME)
    private_before = _digest(private)
    public.unlink()

    completed = _run_bash(
        _guest_keypair_script(functions, app_dir), str(functions), str(app_dir), env=env
    )

    assert completed.returncode == 0, completed.stderr
    assert public.is_file()
    # The rebuilt public half belongs to the private key that was kept.
    assert _public_key_file(public) == _derived_public_key(private)
    assert _digest(private) == private_before
    assert not _generated_a_keypair(_ssh_keygen_calls(tmp_path))


def test_a_stale_public_half_is_corrected_from_the_private_key(
    tmp_path, stub_bin, app_dir, installer_functions
):
    """A public half that belongs to another key is corrected."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    private, public = _make_keypair(app_dir / "secrets", GUEST_KEY_NAME)
    private_before = _digest(private)
    # The public half of another keypair.
    other_private, other_public = _make_keypair(tmp_path, "other_key")
    public.write_text(other_public.read_text(encoding="utf-8"), encoding="utf-8")

    completed = _run_bash(
        _guest_keypair_script(functions, app_dir), str(functions), str(app_dir), env=env
    )

    assert completed.returncode == 0, completed.stderr
    # The public half now belongs to the private key.
    assert _public_key_file(public) == _derived_public_key(private)
    assert _public_key_file(public) != _public_key_file(other_public)
    # The private key itself was not rotated.
    assert _digest(private) == private_before
    assert not _generated_a_keypair(_ssh_keygen_calls(tmp_path))
    assert "does not match the private key" in completed.stdout


# ---------------------------------------------------------------------------
# The two keypairs of the installation stay two keypairs.
# ---------------------------------------------------------------------------


def test_the_two_keypairs_are_generated_apart(
    tmp_path, stub_bin, app_dir, installer_password_functions
):
    """The installer generates a guest-login keypair of its own."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_password_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'API_USER="vmctl-api"\n'
        'SSH_USER="vmctl-ssh"\n'
        'API_PASS="api-pass"\n'
        'SSH_PASS="ssh-pass"\n'
        'DRY_RUN=0\n'
        "generate_keys_and_passwords\n"
    )

    completed = _run_bash(script, str(functions), str(app_dir), env=env)

    assert completed.returncode == 0, completed.stderr
    helper_private = app_dir / "secrets" / HELPER_KEY_NAME
    guest_private = app_dir / "secrets" / GUEST_KEY_NAME
    assert helper_private.is_file()
    assert guest_private.is_file()
    # Two different identities: the helper keypair must never reach a guest.
    assert _derived_public_key(helper_private) != _derived_public_key(guest_private)


def test_the_guest_keypair_is_not_rotated_by_a_second_run(
    tmp_path, stub_bin, app_dir, installer_password_functions
):
    """A second run of the installer keeps a valid guest-login keypair."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_password_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'API_USER="vmctl-api"\n'
        'SSH_USER="vmctl-ssh"\n'
        'API_PASS="api-pass"\n'
        'SSH_PASS="ssh-pass"\n'
        'DRY_RUN=0\n'
        "generate_keys_and_passwords\n"
    )

    first = _run_bash(script, str(functions), str(app_dir), env=env)
    assert first.returncode == 0, first.stderr
    private = app_dir / "secrets" / GUEST_KEY_NAME
    public = app_dir / "secrets" / (GUEST_KEY_NAME + ".pub")
    private_before = _digest(private)
    public_before = _digest(public)
    # The call log of the first run is not part of the assertion: only the
    # calls of the second run are.
    (tmp_path / "ssh-keygen-calls.log").write_text("", encoding="utf-8")

    second = _run_bash(script, str(functions), str(app_dir), env=env)

    assert second.returncode == 0, second.stderr
    assert _digest(private) == private_before
    assert _digest(public) == public_before
    # The second run generated no key at all.
    assert not _generated_a_keypair(_ssh_keygen_calls(tmp_path))


def test_a_deleted_public_half_does_not_abort_the_installer(
    tmp_path, stub_bin, app_dir, installer_password_functions
):
    """The defect: a deleted public half aborted the installer."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_password_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin, app_dir)
    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'API_USER="vmctl-api"\n'
        'SSH_USER="vmctl-ssh"\n'
        'API_PASS="api-pass"\n'
        'SSH_PASS="ssh-pass"\n'
        'DRY_RUN=0\n'
        "generate_keys_and_passwords\n"
    )

    first = _run_bash(script, str(functions), str(app_dir), env=env)
    assert first.returncode == 0, first.stderr
    (app_dir / "secrets" / (GUEST_KEY_NAME + ".pub")).unlink()

    second = _run_bash(script, str(functions), str(app_dir), env=env)

    # The run completes, and the public half is back.
    assert second.returncode == 0, second.stderr
    public = app_dir / "secrets" / (GUEST_KEY_NAME + ".pub")
    assert public.is_file()
    private = app_dir / "secrets" / GUEST_KEY_NAME
    assert _public_key_file(public) == _derived_public_key(private)
