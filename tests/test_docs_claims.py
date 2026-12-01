"""The documentation has to say what the code does.

Some claims of the documentation are contracts with the code, and the code
can change without the documentation noticing it. The four that this file
guards are:

- the rotation of the vmctl -> ESXi helper keypair: the installer replaces
  an ed25519 key on every run, because an ESXi host in FIPS mode rejects
  ed25519 keys, and the old public half stays in the `authorized_keys` of
  the ESXi host, because the bootstrap only appends to that file;
- the upgrade path of an installation that was made with an earlier
  release: the generated configuration gained a `defaults` block, a
  configuration without that block is reported as drift, and the installer
  has to run again;
- the installer environment: `bin/vmctl` reads it from
  `/opt/vmctl/install.env`, the runtime user has to be able to read it, and
  the tool says what is missing;
- the output convention of the ESXi helper, which the client does not rely
  on for `mkdir-vm`, `clone-disk` and `expand-disk`.

The assertions are about the text of the documentation, because the text is
the contract with the operator. A guard that only checked the code would
pass while the documentation still claims the opposite.
"""
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

README = REPO_ROOT / "README.md"
BOOTSTRAP_GUIDE = REPO_ROOT / "README.bootstrap.md"
INSTALLATION = REPO_ROOT / "docs" / "installation.md"
PROGRAM = REPO_ROOT / "bin" / "vmctl"
INSTALLER = REPO_ROOT / "scripts" / "install-full-stack.sh"
BOOTSTRAP_SCRIPT = REPO_ROOT / "scripts" / "bootstrap-esxi-side.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "tests.yml"

# The message the tool prints when the configuration drifts away from the
# installer environment. It is the symptom an operator of an installation
# that predates the `defaults` block sees.
# The message the tool prints when the installer environment is not there.
MISSING_ENV_MESSAGE = "install env not found"


def _read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    """The text as one line, so that a claim is not split by a wrap."""
    return " ".join(text.split())


def _comment_text(text: str) -> str:
    """The comment lines of a block, as one line of prose."""
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            lines.append(stripped.lstrip("#").strip())
    return " ".join(" ".join(lines).split())


# ---------------------------------------------------------------------------
# The rotation of the helper keypair.
# ---------------------------------------------------------------------------


def test_the_documentation_does_not_claim_that_no_keypair_is_rotated():
    """The claim that the installer never rotates a keypair is not true."""
    for path in (README, BOOTSTRAP_GUIDE, INSTALLATION):
        text = _read(path)
        assert "never rotates a valid keypair" not in text, path
        assert "The two keypairs are never rotated" not in text, path


def test_the_only_keypair_that_is_never_rotated_is_the_guest_keypair():
    """Every claim that a keypair is not rotated is about the guest one."""
    for path in (README, BOOTSTRAP_GUIDE, INSTALLATION):
        text = _read(path)
        for match in re.finditer(r"never rotat\w*", text):
            window = text[max(0, match.start() - 160):match.end() + 160]
            assert "guest" in window.lower(), (path, match.group(0))


def test_the_documentation_states_the_ed25519_rotation_and_its_consequence():
    """The rotation is documented with its reason and with its consequence."""
    text = _read(BOOTSTRAP_GUIDE)
    assert "ed25519" in text
    assert "FIPS" in text
    # The consequence: the old public half stays on the ESXi host,
    # because the bootstrap only appends to the authorized_keys.
    assert "authorized_keys" in text
    assert "appends" in text


# ---------------------------------------------------------------------------
# The upgrade path of an installation that predates the `defaults` block.
# ---------------------------------------------------------------------------


def test_the_upgrade_path_is_documented_with_its_symptom_and_its_remedy():
    """An existing installation is told to run the installer again."""
    text = _flat(_read(BOOTSTRAP_GUIDE)).lower()
    assert "defaults" in text
    assert "drift" in text
    assert "install-full-stack.sh" in text
    assert "rerunning the installer" in text


# ---------------------------------------------------------------------------
# The installer environment.
# ---------------------------------------------------------------------------


def test_the_installer_environment_is_documented_with_its_fixed_path_and_its_reader():
    """The path of the environment and the user that reads it are named."""
    for path in (BOOTSTRAP_GUIDE, INSTALLATION):
        text = _read(path)
        assert "/opt/vmctl/install.env" in text, path
        # The runtime user has to be able to read it.
        assert "runtime user" in text, path
        # What the tool reports when the file is not there.
        assert MISSING_ENV_MESSAGE in text, path


def test_the_installer_does_not_copy_the_installer_environment():
    """The documentation tells the operator to place the file; the installer
    does not do it, so the file is not there after an installer run."""
    text = _read(INSTALLER)
    assert "$APP_DIR/install.env" not in text
    for line in text.splitlines():
        assert not ("install.env" in line and "APP_DIR" in line), line


# ---------------------------------------------------------------------------
# The output convention of the ESXi helper.
# ---------------------------------------------------------------------------


def test_the_protocol_note_states_the_deviation_of_the_output_convention():
    """The note names the commands that do not follow the convention."""
    text = _read(PROGRAM)
    start = text.index("# The helper protocol")
    end = text.index("def _helper_status")
    note = text[start:end]
    for command in ("mkdir-vm", "clone-disk", "expand-disk"):
        assert command in note, command
    # The client does not depend on the deviation.
    assert "never requires the stdout of a helper call to be empty" in _comment_text(note)


# ---------------------------------------------------------------------------
# The shell of the ESXi side.
# ---------------------------------------------------------------------------


def test_the_esxi_side_bootstrap_states_its_deviation_from_posix():
    """The script says that it is not POSIX-only, and why that is fine."""
    text = _read(BOOTSTRAP_SCRIPT)
    assert "`local` is not in POSIX" in text
    assert "busybox ash" in text


# ---------------------------------------------------------------------------
# The CI.
# ---------------------------------------------------------------------------


def test_the_ci_runs_the_suite_under_busybox_ash():
    """The shell the ESXi host uses is exercised in the CI."""
    text = _read(WORKFLOW)
    assert "Run test suite under busybox ash" in text
    assert "VMCTL_HELPER_SHELL" in text
    assert "busybox" in text


def test_the_installer_has_no_hermes_specific_environment_aliases_or_placeholder_cli():
    """The installer uses generic agent/host names and requires the real CLI."""
    loader = _read(REPO_ROOT / "scripts" / "lib" / "load-env.sh")
    installer = _read(INSTALLER)
    bootstrap = _read(BOOTSTRAP_SCRIPT)
    for source in (loader, installer, bootstrap):
        assert "HERMES_USER" not in source
        assert "HERMES_IP" not in source
    assert "AGENT_USER" in loader and "VMCTL_HOST_IP" in loader
    assert "verify_vmctl_source_tree" in installer
    assert "placeholder installed" not in installer


def test_the_installer_enforces_the_runtime_base_path():
    loader = _read(REPO_ROOT / "scripts" / "lib" / "load-env.sh")
    assert 'APP_DIR "/opt/vmctl"' in loader
    assert 'APP_DIR must be /opt/vmctl' in loader
