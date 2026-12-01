"""The installer environment of the installation is read in one line.

`install.env` is placed by the operator, with the owner and the mode the
README names. A file that exists but that the runtime user cannot read is a
routine operator mistake, and every command that reads it has to say so in
the style of the module: one line on stderr, a non-zero exit status, no
traceback.

The defect covered here: `load_install_env()` read the file without
catching the `OSError` of a read that fails, so `vmctl sync-check` and
`vmctl create` ended in a `PermissionError` traceback, while `preflight` and
`doctor` - which catch the failure of the check - degraded gracefully.

The run happens in a process of its own, because the error of the tool is
printed by its own top level.
"""
import argparse
import json
import os
import pathlib

import pytest

from test_vmctl_output_format import fake_govc, fake_helper, run_in_a_process

# The root reads every file, so a file without the read bit is still readable
# for it. The test that needs a real unreadable file is skipped there.
runs_as_root = os.geteuid() == 0


def _install_env(sandbox, mode=0o000):
    """An installer environment in the sandbox, with the given mode."""
    path = sandbox / "install.env"
    path.write_text(
        'VMCTL_TEMPLATES_JSON={"alma10": {}}\n',
        encoding="utf-8",
    )
    path.chmod(mode)
    return path


def _secrets(sandbox):
    """A readable secrets file, so that the commands get past it."""
    path = sandbox / "secrets" / "esxi.env"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "ESXI_HOST=esxi.example.test\nESXI_USER=vmctl-ssh\n",
        encoding="utf-8",
    )
    return path


# --- the module reads the file in its own error style ------------------------


def test_an_unreadable_install_env_is_reported_in_one_line(vmctl, sandbox, monkeypatch):
    """The `OSError` of the read becomes the `RuntimeError` of the module."""
    path = _install_env(sandbox, mode=0o644)

    def refuse(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(pathlib.Path, "read_text", refuse)

    with pytest.raises(RuntimeError) as excinfo:
        vmctl.load_install_env(path)

    assert str(excinfo.value).startswith("install env not readable: ")
    assert str(path) in str(excinfo.value)
    assert "\n" not in str(excinfo.value)


def test_a_missing_install_env_is_still_reported_as_missing(vmctl, sandbox):
    """The message of the file that is not there is not reworded."""
    with pytest.raises(RuntimeError) as excinfo:
        vmctl.load_install_env(sandbox / "does-not-exist.env")

    assert str(excinfo.value).startswith("install env not found: ")


def test_an_install_env_that_is_a_directory_is_reported_in_one_line(vmctl, sandbox):
    """A path that cannot be read is reported, not raised."""
    path = sandbox / "install.env"
    path.mkdir()

    with pytest.raises(RuntimeError) as excinfo:
        vmctl.load_install_env(path)

    assert str(excinfo.value).startswith("install env not readable: ")


# --- the commands that read it say so in one line -----------------------------


@pytest.mark.skipif(runs_as_root, reason="root reads every file")
@pytest.mark.parametrize(
    "argv",
    [
        ["sync-check"],
        ["create", "--name", "vm1", "--template", "alma10"],
    ],
)
def test_the_commands_that_read_the_install_env_report_it_in_one_line(
    sandbox, sandbox_config, argv,
):
    """No path of the tool prints a traceback for a file it cannot read."""
    _secrets(sandbox)
    _install_env(sandbox)

    status, out, err = run_in_a_process(sandbox, argv)

    assert status == 1
    assert "Traceback" not in err
    assert err.strip().startswith("vmctl: install env not readable: ")
    assert len(err.strip().splitlines()) == 1
    assert out.strip() == ""


@pytest.mark.skipif(runs_as_root, reason="root reads every file")
def test_the_preflight_reports_the_unreadable_install_env_as_a_failed_check(
    vmctl, sandbox, sandbox_config, monkeypatch, capsys,
):
    """The check commands keep degrading gracefully."""
    _secrets(sandbox)
    _install_env(sandbox)
    monkeypatch.setattr(vmctl, "run_govc", fake_govc())
    monkeypatch.setattr(vmctl, "run_esxi_helper", fake_helper())

    with pytest.raises(SystemExit):
        vmctl.preflight(argparse.Namespace(output_format="json"))

    payload = json.loads(capsys.readouterr().out)
    check = {c["name"]: c for c in payload["checks"]}["config_drift_install_env"]
    assert check["ok"] is False
    assert check["details"].startswith("install env not readable: ")
    assert "Traceback" not in check["details"]
