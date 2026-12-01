"""The installer renders the configuration with the one renderer of the tool.

`AGENTS.md` states that the configuration of the installation is rendered
from the installer environment by one function, `render_cfg_from_install_env()`
of `bin/vmctl`, and that nothing else may render it. The installer rendered
it with an inline Python heredoc - a second copy of the rendering, which
drifted: the copy was extended with the `defaults` block while the renderer
of the tool grew its own.

The installer therefore obtains the configuration through the renderer of the
tool, through `tools/render_vmctl_config.py`, which delegates to
`render_cfg_from_install_env()`. This suite pins that:

* the installer carries no rendering of the configuration of its own;
* the installer asks the renderer of the tool for the configuration;
* the configuration the installer installs is the configuration the renderer
  produces, with the mode the installer has always given it.
"""
import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-full-stack.sh"
RENDERER = REPO_ROOT / "tools" / "render_vmctl_config.py"

TEMPLATES = {
    "alma10": {
        "datastore": "datastore1",
        "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
        "vmx": "template_alma10_cert.vmx",
        "disk": "template_alma10_cert.vmdk",
        "disk_gb": 40,
        "allowed_datastores": ["datastore1", "datastore2"],
    },
}


def install_env(**overrides):
    """The installer environment the renderer reads."""
    env = {
        "ESXI_HOST": "esxi.example.test",
        "SSH_USER": "vmctl-ssh",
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


def _installer_text():
    return INSTALL_SCRIPT.read_text(encoding="utf-8")


def _python_heredocs(text):
    """The bodies of the Python heredocs of a shell script."""
    bodies = []
    marker = "<<'PY'\n"
    index = 0
    while True:
        start = text.find(marker, index)
        if start == -1:
            return bodies
        body_start = start + len(marker)
        body_end = text.find("\nPY\n", body_start)
        if body_end == -1:
            return bodies
        bodies.append(text[body_start:body_end])
        index = body_end + 1


def _installer_function(name):
    """The source of one function of the installer."""
    text = _installer_text()
    start = text.index(f"\n{name}() {{\n")
    end = text.index("\n}\n", start)
    return text[start + 1:end + 3]


# --- the installer has no rendering of the configuration of its own -----------


def test_the_installer_carries_no_second_renderer_of_the_configuration():
    """No Python block of the installer renders the configuration.

    The configuration is a schema: every field of it has to be generated in
    one place, or a change of the schema reaches the installation and the
    tool at two different times - and the drift check is the first place that
    notices.
    """
    bodies = _python_heredocs(_installer_text())

    assert bodies, "the installer runs no Python of its own any more"
    for body in bodies:
        assert "yaml.safe_dump" not in body, body
        assert "VMCTL_TEMPLATES_JSON" not in body, body
        assert "render_cfg_from_install_env" not in body, body


def test_the_installer_renders_the_configuration_with_the_renderer_of_the_tool():
    """The installer asks the renderer of the tool for the configuration."""
    text = _installer_text()

    assert "tools/render_vmctl_config.py" in text
    assert "render_vmctl_config.py" in str(RENDERER.relative_to(REPO_ROOT))


# --- the configuration the installer installs is the rendered one -------------


def run_write_local_config(tmp_path, env):
    """Run the function of the installer that writes the configuration.

    The function is run in isolation, with the helpers it needs stubbed and
    the ones it does not taken from the installer itself. It returns the
    completed run and the directory of the installation it wrote into.
    """
    app_dir = tmp_path / "app"
    (app_dir / "config").mkdir(parents=True)
    (app_dir / "secrets").mkdir(parents=True)
    install_tmpdir = tmp_path / "install-tmp"
    install_tmpdir.mkdir()

    harness = "\n".join([
        # The installer runs under `set -euo pipefail`, and the harness
        # mirrors it: a rendering that fails has to stop the installer.
        "set -eu",
        "log() { :; }",
        'die() { echo "ERROR: $*" >&2; exit 1; }',
        "chown() { :; }",
        _installer_function("create_private_file"),
        _installer_function("make_private_tmpdir"),
        _installer_function("random_hex"),
        _installer_function("write_secret_file"),
        _installer_function("write_local_config"),
        "write_local_config",
    ])

    environment = dict(os.environ)
    environment.setdefault("API_PASS", "api-password")
    environment.setdefault("API_USER", "api-user")
    environment.update(env)
    # The harness owns these: the installation is written into the temporary
    # directory of the test, and the renderer is the one of this repository.
    environment.update({
        "APP_DIR": str(app_dir),
        "GOVC_INSECURE": "1",
        "INSTALL_TMPDIR": str(install_tmpdir),
        "PYTHON_BIN": sys.executable,
        "SCRIPT_DIR": str(REPO_ROOT / "scripts"),
        "VMCTL_USER": environment.get("USER") or "vmctl",
        "VMCTL_GROUP": environment.get("USER") or "vmctl",
    })

    completed = subprocess.run(
        ["bash", "-c", harness],
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
    )
    return completed, app_dir


def effective_env(env, app_dir):
    """The environment the installer hands to the renderer."""
    effective = dict(env)
    effective["APP_DIR"] = str(app_dir)
    # The installer fills the two defaults of the access parameters in before
    # it renders the configuration.
    effective["GUEST_USER"] = env.get("GUEST_USER") or "vmctl"
    effective["GUEST_SSH_KEY_FILE"] = (
        env.get("GUEST_SSH_KEY_FILE")
        or f"{app_dir}/secrets/guest_ssh_key.pub"
    )
    return effective


def test_the_configuration_the_installer_installs_is_the_rendered_one(
    vmctl, tmp_path,
):
    """The installed configuration is the configuration the renderer produces.

    This is what the drift check compares the live configuration with, so a
    difference here would make every create refuse to run.
    """
    env = install_env()

    completed, app_dir = run_write_local_config(tmp_path, env)

    assert completed.returncode == 0, completed.stderr
    installed = app_dir / "config" / "vmctl.yaml"
    assert installed.exists()
    assert yaml.safe_load(installed.read_text(encoding="utf-8")) == (
        vmctl.render_cfg_from_install_env(effective_env(env, app_dir))
    )


def test_the_installed_configuration_passes_the_drift_check(vmctl, tmp_path):
    """The configuration the installer writes is not reported as drift."""
    env = install_env(GUEST_USER="hermes", GUEST_SSH_KEY_FILE="/srv/keys/id_ed25519.pub")

    completed, app_dir = run_write_local_config(tmp_path, env)

    assert completed.returncode == 0, completed.stderr
    installed = app_dir / "config" / "vmctl.yaml"
    live = yaml.safe_load(installed.read_text(encoding="utf-8"))

    ok, details = vmctl._drift_summary(
        live, vmctl.render_cfg_from_install_env(effective_env(env, app_dir))
    )

    assert ok is True, details
    assert live["defaults"]["user"] == "hermes"


def test_the_installed_files_keep_their_modes(tmp_path):
    """The mode of the installed files is the one the installer has always given."""
    env = install_env()

    completed, app_dir = run_write_local_config(tmp_path, env)

    assert completed.returncode == 0, completed.stderr
    config = app_dir / "config" / "vmctl.yaml"
    secrets = app_dir / "secrets" / "esxi.env"
    assert stat.S_IMODE(os.stat(config).st_mode) == 0o640
    assert stat.S_IMODE(os.stat(secrets).st_mode) == 0o600


def test_the_installer_writes_the_secrets_file_it_always_wrote(tmp_path):
    """The secrets file of the installation is unchanged."""
    env = install_env()

    completed, app_dir = run_write_local_config(tmp_path, env)

    assert completed.returncode == 0, completed.stderr
    secrets = (app_dir / "secrets" / "esxi.env").read_text(encoding="utf-8")
    assert "export ESXI_HOST='esxi.example.test'" in secrets
    assert "export ESXI_USER='vmctl-ssh'" in secrets
    assert "export GOVC_USERNAME='api-user'" in secrets
    assert f"export ESXI_SSH_KEY='{app_dir}/secrets/vmctl_ssh_key'" in secrets
    assert "export GOVC_DATASTORE='datastore1'" in secrets


@pytest.mark.parametrize(
    "missing",
    [
        "VMCTL_TEMPLATES_JSON",
        "ESXI_HOST",
        "SSH_USER",
        "DEFAULT_DATASTORE",
        "DEFAULT_NETWORK",
        "MAX_CPU",
    ],
)
def test_the_installer_refuses_to_render_without_a_required_input(missing, tmp_path):
    """A missing input is an error of the installer, not an empty configuration."""
    env = install_env()
    env.pop(missing)

    completed, app_dir = run_write_local_config(tmp_path, env)

    assert completed.returncode != 0
    installed = app_dir / "config" / "vmctl.yaml"
    assert not installed.exists() or installed.read_text(encoding="utf-8").strip() == ""
