"""Every operator-supplied name that becomes a path component is checked.

The names of the configuration are operator-supplied, so this is defence in
depth rather than a remote path - but a name that is concatenated into a path
of the datastore has to be a single safe path component, and the client and
the ESXi helper have to apply the same rule to it.

The disk of a template had that rule on both sides. The VMX of a template had
it on neither: the name was concatenated into the path of a
`govc datastore.download` and of a `govc datastore.ls`, so a configuration
that carried `"vmx": "../../otherds/_templates/x/x.vmx"` made the client read
a file outside the template root - and `sanitize_or_render_vmx()` copies
unknown `key = value` lines of that file into the VMX of the new VM.
"""
import argparse
import json
import pathlib
import re

import pytest

from test_vmctl_create_defaults import (
    FakeGovc,
    FakeHelper,
    _create_args,
    _install_seams,
    _nothing_was_created,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
HELPER_SCRIPT = REPO_ROOT / "scripts" / "bootstrap-esxi-side.sh"

# The names that must not be a file name of a template: they leave the
# template directory, or they are no name at all.
UNSAFE_NAMES = [
    "../../otherds/_templates/x/x.vmx",
    "../x.vmx",
    "sub/dir/x.vmx",
    "..",
    "/etc/passwd",
    "",
    "x.vmx\n",
    "x vmx",
]


def _helper_safe_file_pattern():
    """The pattern the ESXi helper's `safe_file()` enforces."""
    text = HELPER_SCRIPT.read_text(encoding="utf-8")
    start = text.index("safe_file() {")
    end = text.index("\n}\n", start)
    body = text[start:end]
    match = re.search(r"grep -Eq '([^']+)'", body)
    assert match, body
    return match.group(1)


# --- the client and the helper apply the same rule ----------------------------


def test_the_client_and_the_helper_apply_the_same_rule_to_a_template_file(vmctl):
    """The rule of the client is the rule of the helper.

    The helper checks the name of the disk of a template with `safe_file()`.
    The client checks it with its own pattern, and the two have to be the
    same rule - otherwise the client accepts a name the helper refuses, or
    the other way round.
    """
    client = vmctl.TEMPLATE_FILE_RE.pattern.replace(r"\A", "^").replace(r"\Z", "$")

    assert client == _helper_safe_file_pattern()


@pytest.mark.parametrize("name", UNSAFE_NAMES)
def test_a_name_that_is_not_a_file_name_is_refused(vmctl, name):
    """A name of a file of a template is a plain file name."""
    assert vmctl.is_safe_template_file_name(name) is False


@pytest.mark.parametrize(
    "name",
    ["template.vmx", "template_alma10_cert.vmdk", "a", "A0", "a.b-c_d"],
)
def test_an_ordinary_file_name_is_accepted(vmctl, name):
    assert vmctl.is_safe_template_file_name(name) is True


def test_the_disk_and_the_vmx_of_a_template_are_checked_by_the_same_rule(vmctl):
    """The two names of a template are treated the same way."""
    for key in ("vmx", "disk"):
        assert vmctl.is_safe_template_file_name("template_alma10_cert.vmx")
        assert not vmctl.is_safe_template_file_name("../other/x.vmx")


# --- a create refuses a template whose VMX is not a file name ----------------


def test_a_create_refuses_a_template_whose_vmx_is_not_a_file_name(
    vmctl, sandbox, monkeypatch, cfg,
):
    """The create refuses before the state is written and the datastore is touched."""
    cfg["templates"]["alma10"]["vmx"] = "../../otherds/_templates/x/x.vmx"
    helper = FakeHelper()
    govc = FakeGovc()
    _install_seams(vmctl, monkeypatch, cfg, helper, govc, stub_preflight=False)

    with pytest.raises(ValueError, match="unsafe template vmx"):
        vmctl.create_vm(_create_args())

    # Nothing was created and nothing was read from the datastore.
    _nothing_was_created(vmctl, helper)
    assert [call for call in govc.calls if call[0] == "datastore.download"] == []


def test_the_template_of_a_create_is_validated_as_a_whole(vmctl, cfg):
    """The name of the VMX is checked with the name of the disk."""
    cfg["templates"]["alma10"]["vmx"] = "sub/dir/x.vmx"

    with pytest.raises(ValueError, match="unsafe template vmx"):
        vmctl.validate_template(cfg, "alma10")


# --- the preflight reports a name that is not a file name --------------------


def _preflight(vmctl, monkeypatch, cfg, capsys):
    """Run the preflight and return its report."""
    monkeypatch.setattr(vmctl, "load_config", lambda: cfg)
    monkeypatch.setattr(vmctl, "load_env", lambda *a, **k: {
        "ESXI_HOST": "esxi.example.test",
        "ESXI_USER": "vmctl-ssh",
        "ESXI_SSH_KEY": "/tmp/vmctl_test_key",
    })
    monkeypatch.setattr(vmctl, "assert_no_install_env_drift", lambda cfg: None)
    govc = FakeGovc()
    monkeypatch.setattr(vmctl, "run_govc", govc)
    monkeypatch.setattr(vmctl, "run_esxi_helper", FakeHelper())

    args = argparse.Namespace(output_format="json", no_color=False)
    with pytest.raises(SystemExit):
        vmctl.preflight(args)

    report = json.loads(capsys.readouterr().out)
    return report, govc


def test_the_preflight_reports_a_vmx_that_is_not_a_file_name(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The preflight says that the name of the VMX is not usable.

    The preflight is the diagnostic of the configuration, so a name it cannot
    use has to be reported as a failed check - and no path of the datastore
    may be built from it.
    """
    cfg["templates"]["alma10"]["vmx"] = "../../otherds/_templates/x/x.vmx"

    report, govc = _preflight(vmctl, monkeypatch, cfg, capsys)

    checks = {check["name"]: check for check in report["checks"]}
    assert checks["alma10:vmx"]["ok"] is False
    assert checks["alma10:vmx"]["details"] == "../../otherds/_templates/x/x.vmx"
    # No path of the datastore was built from the name.
    assert [
        call for call in govc.calls
        if call[0] == "datastore.ls" and "otherds" in call[-1]
    ] == []


def test_the_preflight_reports_a_disk_that_is_not_a_file_name(
    vmctl, sandbox, monkeypatch, cfg, capsys,
):
    """The disk of a template gets the same treatment."""
    cfg["templates"]["alma10"]["disk"] = "../../otherds/_templates/x/x.vmdk"

    report, govc = _preflight(vmctl, monkeypatch, cfg, capsys)

    checks = {check["name"]: check for check in report["checks"]}
    assert checks["alma10:disk"]["ok"] is False
    assert [
        call for call in govc.calls
        if call[0] == "datastore.ls" and "otherds" in call[-1]
    ] == []


# --- the other names that become a path component ----------------------------


def test_the_name_of_the_tombstone_directory_is_a_safe_path_component(vmctl, cfg):
    """The tombstone directory of the configuration is a plain directory name.

    It is operator-supplied and it becomes a path component, so a name that
    climbs out of the datastore would make the check of the tombstone path
    vacuous.
    """
    cfg["datastores"]["datastore1"]["deleted_dir"] = "../../etc"

    with pytest.raises(ValueError, match="unsafe deleted dir"):
        vmctl.validate_safe_deleted_path(
            cfg, "datastore1", "/vmfs/volumes/datastore1/_deleted/vm1-20240101-120000"
        )


def test_an_ordinary_tombstone_directory_is_accepted(vmctl, cfg):
    """The name of the tombstone directory the configuration carries is fine."""
    cfg["datastores"]["datastore1"]["deleted_dir"] = "trash"

    vmctl.validate_safe_deleted_path(
        cfg, "datastore1", "/vmfs/volumes/datastore1/trash/vm1-20240101-120000"
    )
