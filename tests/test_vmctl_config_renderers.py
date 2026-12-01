"""The two renderers of the vmctl configuration must agree.

`bin/vmctl` renders the configuration from the installer environment
(`render_cfg_from_install_env()`), and `tools/render_vmctl_config.py` renders
the same configuration from the same environment. The tool used to carry a
second copy of the rendering, and the copy had drifted away: it did not
produce the `delete` block of the configuration, so a configuration it
rendered was reported as drift by the drift check of wave 5 - and `vmctl
create` refuses to run when the configuration drifts.

The tool therefore delegates to the renderer of `bin/vmctl`, and this suite
pins that: the two renderers produce the same configuration, and a
configuration rendered by the tool passes the drift check.
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = REPO_ROOT / "tools" / "render_vmctl_config.py"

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
    """The installer environment the renderers read."""
    env = {
        "ESXI_HOST": "esxi.example.test",
        "SSH_USER": "vmctl-ssh",
        "APP_DIR": "/srv/hermes-vmctl",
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


def render_with_tool(env, *, drop=()):
    """Render the configuration with the tool and return the completed run."""
    environment = dict(os.environ)
    for key in drop:
        environment.pop(key, None)
    environment.update({k: v for k, v in env.items() if k not in drop})
    return subprocess.run(
        [sys.executable, str(TOOL)],
        capture_output=True,
        text=True,
        env=environment,
        timeout=120,
    )


def test_the_tool_renders_the_same_configuration_as_the_renderer(vmctl):
    """The two renderers produce the same configuration."""
    env = install_env()

    completed = render_with_tool(env)

    assert completed.returncode == 0, completed.stderr
    assert yaml.safe_load(completed.stdout) == vmctl.render_cfg_from_install_env(env)


def test_the_tool_renders_the_delete_block_of_the_installer(vmctl):
    """The divergence that made the tool useless is closed.

    The installer writes the `delete` block, and the tool did not: a
    configuration the tool rendered was reported as drift.
    """
    completed = render_with_tool(install_env())

    assert completed.returncode == 0, completed.stderr
    assert yaml.safe_load(completed.stdout)["delete"] == {"deleted_dir": "_deleted"}


def test_a_configuration_rendered_by_the_tool_passes_the_drift_check(vmctl):
    """The configuration of the tool is not reported as drift.

    This is what the drift check of wave 5 decides with: the configuration
    the installer renders against the configuration that is live.
    """
    env = install_env()

    completed = render_with_tool(env)
    assert completed.returncode == 0, completed.stderr
    rendered = yaml.safe_load(completed.stdout)

    ok, details = vmctl._drift_summary(rendered, vmctl.render_cfg_from_install_env(env))

    assert ok is True, details


def test_the_tool_renders_the_disk_capacity_of_a_template(vmctl):
    """A template that declares its capacity keeps the field."""
    completed = render_with_tool(install_env())

    assert completed.returncode == 0, completed.stderr
    rendered = yaml.safe_load(completed.stdout)

    assert rendered["templates"]["alma10"]["disk_gb"] == 40


@pytest.mark.parametrize(
    "missing",
    [
        "VMCTL_TEMPLATES_JSON",
        "ESXI_HOST",
        "SSH_USER",
        "APP_DIR",
        "DEFAULT_DATASTORE",
        "DEFAULT_NETWORK",
        "MAX_CPU",
        "MAX_RAM_MB",
        "MAX_DISK_GB",
        "MAX_VMS_TOTAL",
        "MAX_VMS_PER_REQUEST",
    ],
)
def test_the_tool_refuses_to_render_without_a_required_input(missing):
    """A missing input is reported, the way it always was."""
    completed = render_with_tool(install_env(), drop=(missing,))

    assert completed.returncode != 0
    assert missing in completed.stderr
    assert completed.stdout.strip() == ""
