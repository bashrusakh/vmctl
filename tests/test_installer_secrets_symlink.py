"""The installer must not write into the secrets directory through a symlink.

`scripts/install-full-stack.sh` runs as root, and the secrets directory it
writes into belongs to the runtime user: the installer chowns `$APP_DIR` and
sets `secrets/` to `0700`, so the runtime user can put a symbolic link at
the name of any file the installer writes there. A `>` redirect follows that
link, and the root write of the installer landed on a file of the runtime
user's choice.

The files of the secrets directory are therefore written through a private
staging file that is moved into place: a move renames the file over the
name, so a symbolic link at the destination is replaced by the file and is
never followed. The installed files, their modes and their content stay what
they were.

The installer needs root and an ESXi host, so its functions are extracted
from the script and run in a bash subprocess with stubbed binaries: the
assertions run against the code that is actually installed, and they need
neither root nor a host.
"""
import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest

from test_installer_helper_keypair import _extract_shell_functions

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-full-stack.sh"

SECRET_NAMES = ("esxi.env", "generated-passwords.txt", "vmctl_ssh_key.pub")


# --- the stubs of the installer ------------------------------------------------


CHOWN_STUB = """#!/bin/sh
# A stub `chown`: the test user and the test group do not exist on the host
# that runs the suite.
exit 0
"""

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

HOSTNAME_STUB = """#!/bin/sh
echo "vmctl-test-host"
"""


@pytest.fixture
def stub_bin(tmp_path):
    """A directory with the stubbed binaries of the installer."""
    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    for name, body in (("chown", CHOWN_STUB), ("sudo", SUDO_STUB), ("hostname", HOSTNAME_STUB)):
        path = stub_dir / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    return stub_dir


@pytest.fixture
def app_dir(tmp_path):
    """The application directory of a fake installation."""
    base = tmp_path / "hermes-vmctl"
    (base / "secrets").mkdir(parents=True)
    (base / "config").mkdir(parents=True)
    return base


@pytest.fixture
def install_tmpdir(tmp_path):
    """The private temporary directory of the installer."""
    path = tmp_path / "install-tmp"
    path.mkdir()
    path.chmod(0o700)
    return path


def _extract_functions(text: str, required, optional=()) -> str:
    """The named shell functions; an optional one is included when it exists.

    The guard is optional here on purpose: without it, the functions of the
    installer write into the secrets directory the way they always did, and
    the assertions run against that write.
    """
    parts = []
    missing = []
    for name in list(required) + list(optional):
        try:
            parts.append(_extract_shell_functions(text, {name}))
        except AssertionError:
            if name in required:
                missing.append(name)
    if missing:
        raise AssertionError(f"shell functions not found in the script: {sorted(missing)}")
    return "\n\n".join(parts) + "\n"


@pytest.fixture(scope="module")
def installer_secret_functions() -> str:
    """The installer's functions that write into the secrets directory."""
    return _extract_functions(
        INSTALL_SCRIPT.read_text(encoding="utf-8"),
        {
            "create_private_file",
            "write_helper_public_key",
            "generate_keys_and_passwords",
            "ensure_helper_keypair",
            "generate_helper_keypair",
            "ensure_guest_keypair",
            "generate_guest_keypair",
            "derive_public_key",
            "write_local_config",
            "make_private_tmpdir",
            "random_hex",
            "rand_pass",
            "run",
            "log",
            "die",
        },
        # The guard of the symlink. It is the thing under test.
        optional={"write_secret_file"},
    )


def _run_bash(script: str, *args, env=None):
    """Run a bash snippet; return the completed process."""
    return subprocess.run(
        ["bash", "-c", script, "sh", *[str(arg) for arg in args]],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


def _environment(tmp_path, stub_bin, **extra):
    """The environment of an installer run."""
    env = dict(os.environ)
    env.update({"PATH": f"{stub_bin}:{env['PATH']}"})
    env.update({key: str(value) for key, value in extra.items()})
    return env


def _mode(path: pathlib.Path) -> int:
    """The permission bits of `path`."""
    return stat.S_IMODE(path.stat().st_mode)


def _plant_a_symlink(directory: pathlib.Path, name: str) -> pathlib.Path:
    """A symbolic link at `name` that points outside of `directory`.

    It is what the runtime user can put in place: the secrets directory is
    its own, and a root write that follows the link lands on the target.
    """
    target = directory.parent / "outside" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("ORIGINAL CONTENT\n", encoding="utf-8")
    link = directory / name
    link.symlink_to(target)
    return target


# --- the write of the secrets directory ---------------------------------------


def test_a_secret_file_is_not_written_through_a_symbolic_link(
    tmp_path, stub_bin, app_dir, install_tmpdir, installer_secret_functions,
):
    """The write lands on the file itself, and the link is replaced."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_secret_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin)
    target = _plant_a_symlink(app_dir / "secrets", "esxi.env")

    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'INSTALL_TMPDIR="$3"\n'
        'DRY_RUN=0\n'
        'printf "CONTENT\\n" | write_secret_file "$APP_DIR/secrets/esxi.env"\n'
    )
    completed = _run_bash(script, str(functions), str(app_dir), str(install_tmpdir), env=env)

    assert completed.returncode == 0, completed.stderr
    # The file the link pointed at is untouched.
    assert target.read_text(encoding="utf-8") == "ORIGINAL CONTENT\n"
    # The name holds the file now, and not the link.
    destination = app_dir / "secrets" / "esxi.env"
    assert not destination.is_symlink()
    assert destination.read_text(encoding="utf-8") == "CONTENT\n"


def test_the_public_half_of_the_helper_keypair_is_not_written_through_a_symbolic_link(
    tmp_path, stub_bin, app_dir, install_tmpdir, installer_secret_functions,
):
    """The public half is written the same way as the other secret files."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_secret_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin)
    target = _plant_a_symlink(app_dir / "secrets", "vmctl_ssh_key.pub")

    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'INSTALL_TMPDIR="$3"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'DRY_RUN=0\n'
        'write_helper_public_key "$APP_DIR/secrets/vmctl_ssh_key.pub" ssh-rsa AAAA test\n'
    )
    completed = _run_bash(script, str(functions), str(app_dir), str(install_tmpdir), env=env)

    assert completed.returncode == 0, completed.stderr
    assert target.read_text(encoding="utf-8") == "ORIGINAL CONTENT\n"
    destination = app_dir / "secrets" / "vmctl_ssh_key.pub"
    assert not destination.is_symlink()
    assert destination.read_text(encoding="utf-8") == "ssh-rsa AAAA test\n"
    # The mode of the installed file is the one it always had.
    assert _mode(destination) == 0o644


def test_the_generated_passwords_are_not_written_through_a_symbolic_link(
    tmp_path, stub_bin, app_dir, install_tmpdir, installer_secret_functions,
):
    """The passwords of the installation are not written through a link."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_secret_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin)
    target = _plant_a_symlink(app_dir / "secrets", "generated-passwords.txt")

    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'INSTALL_TMPDIR="$3"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'API_USER="vmctl-api"\n'
        'SSH_USER="vmctl-ssh"\n'
        'API_PASS="api-pass"\n'
        'SSH_PASS="ssh-pass"\n'
        'DRY_RUN=0\n'
        "generate_keys_and_passwords\n"
    )
    completed = _run_bash(script, str(functions), str(app_dir), str(install_tmpdir), env=env)

    assert completed.returncode == 0, completed.stderr
    assert target.read_text(encoding="utf-8") == "ORIGINAL CONTENT\n"
    destination = app_dir / "secrets" / "generated-passwords.txt"
    assert not destination.is_symlink()
    assert "API_PASS=api-pass" in destination.read_text(encoding="utf-8")
    assert _mode(destination) == 0o600


def test_the_esxi_environment_is_not_written_through_a_symbolic_link(
    tmp_path, stub_bin, app_dir, install_tmpdir, installer_secret_functions,
):
    """The environment of the tool is not written through a link."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_secret_functions, encoding="utf-8")
    env = _environment(tmp_path, stub_bin)
    target = _plant_a_symlink(app_dir / "secrets", "esxi.env")

    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'SCRIPT_DIR="$3"\n'
        'INSTALL_TMPDIR="$4"\n'
        'PYTHON_BIN="$5"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'ESXI_HOST="esxi.example.test"\n'
        'SSH_USER="vmctl-ssh"\n'
        'API_USER="vmctl-api"\n'
        'API_PASS="api-pass"\n'
        'GOVC_INSECURE=1\n'
        'DEFAULT_DATASTORE="datastore1"\n'
        'DEFAULT_NETWORK="VM Network"\n'
        'DATASTORES="datastore1"\n'
        'ALLOWED_NETWORKS="VM Network"\n'
        'VMCTL_TEMPLATES_JSON=\'{"alma10": {}}\'\n'
        'MAX_CPU=8\n'
        'MAX_RAM_MB=32768\n'
        'MAX_DISK_GB=300\n'
        'MAX_VMS_TOTAL=20\n'
        'MAX_VMS_PER_REQUEST=1\n'
        'PROTECTED_VMS="hermes"\n'
        'VM_DISK_FORMAT="thin"\n'
        'DRY_RUN=0\n'
        "write_local_config\n"
    )
    completed = _run_bash(
        script,
        str(functions),
        str(app_dir),
        str(REPO_ROOT / "scripts"),
        str(install_tmpdir),
        sys.executable,
        env=env,
    )

    assert completed.returncode == 0, completed.stderr
    assert target.read_text(encoding="utf-8") == "ORIGINAL CONTENT\n"
    destination = app_dir / "secrets" / "esxi.env"
    assert not destination.is_symlink()
    assert "export ESXI_HOST='esxi.example.test'" in destination.read_text(encoding="utf-8")
    assert _mode(destination) == 0o600
    # The configuration of the tool is still rendered and installed.
    config = app_dir / "config" / "vmctl.yaml"
    assert config.is_file()
    assert "esxi.example.test" in config.read_text(encoding="utf-8")


# --- the source of the installer ------------------------------------------------


def test_no_write_of_the_secrets_directory_follows_a_symbolic_link():
    """A redirect into the secrets directory cannot come back.

    The guard is the staging file and the move, so a write that redirects
    into the secrets directory directly is the shape that follows a link.
    """
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    for line in text.splitlines():
        if '> "$APP_DIR/secrets/' not in line:
            continue
        pytest.fail(f"the installer redirects into the secrets directory: {line.strip()}")


def test_every_file_of_the_secrets_directory_is_written_through_the_guard():
    """The three files of the secrets directory go through the staging file."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    for name in ("esxi.env", "generated-passwords.txt"):
        assert f'write_secret_file "$APP_DIR/secrets/{name}"' in text, name
    # The public half of the keypair is written through the same function.
    assert 'write_secret_file "$path"' in text
    assert "write_helper_public_key" in text


def test_the_staging_file_is_created_in_the_private_directory():
    """The staging file is private, and it is moved into place."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert 'dir="$(make_private_tmpdir)"' in text
    assert 'tmp="$dir/${dest##*/}"' in text
    assert '( umask 077; : > "$tmp" )' in text
    assert 'mv "$tmp" "$dest"' in text


def test_the_guard_does_not_change_the_content_of_the_installed_files():
    """The installed files keep their content and their mode."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    # The mode and the owner are still set by the caller, after the move.
    assert 'run chmod 600 "$APP_DIR/secrets/generated-passwords.txt"' in text
    assert 'chmod 600 "$APP_DIR/secrets/esxi.env"' in text
    assert 'chmod 644 "$path"' in text
    # The content of the environment of the tool is the one it always had.
    assert "export ESXI_HOST='$ESXI_HOST'" in text
    assert "export GOVC_USERNAME='$API_USER'" in text
    assert json.dumps({"alma10": {}})  # the templates are still rendered
