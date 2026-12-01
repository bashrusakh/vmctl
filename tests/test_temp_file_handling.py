"""Regression tests for the temporary-file handling in the install scripts.

Issue #45: `scripts/install-full-stack.sh` (root on the Hermes host) and
`scripts/bootstrap-esxi-side.sh` (root on the ESXi host) wrote to fixed,
predictable paths under `/tmp`. A `>` redirect or `curl -o` follows a
pre-existing symlink, so a local user who can create the name could make a
root write land on a file of their choosing. Independently of that, the
credential file was readable by every local user for the duration of the run.

The scripts need root and a real ESXi host, so most of what is checked here is
checked on the *source* of the scripts: every literal `/tmp` path is either
gone or is an `mktemp` template whose name is chosen at run time. The
behaviour that can be exercised without root - the private directory mode, the
credential file mode, the cleanup - is exercised by extracting the shell
functions from the scripts and running them in a sandbox, so the assertions
run against the code that is actually deployed.

The ESXi-side bootstrap is POSIX `sh` and runs under busybox ash on ESXi, so
its functions are exercised with a POSIX-only shell where one is available.
"""
import ast
import os
import pathlib
import re
import shutil
import stat
import subprocess

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-full-stack.sh"
BOOTSTRAP_SCRIPT = REPO_ROOT / "scripts" / "bootstrap-esxi-side.sh"

HEREDOC_START = "<<'HELPER_EOF'"
HEREDOC_END = "HELPER_EOF"

# POSIX-only shells to prefer, most faithful first. ESXi runs the helper and
# the bootstrap under busybox ash, so busybox is the closest available
# approximation of the host.
POSIX_SHELLS = (
    "dash",
    "busybox",
)

SHELL_SEARCH_DIRS = ("/bin", "/usr/bin", "/sbin", "/usr/sbin")

# The literal `/tmp` paths that may appear in the scripts. Every one of them
# is a template whose name is produced by `mktemp` (or by a command
# substitution), so no local user can predict or pre-create it. A path that is
# entirely literal is a fixed, predictable path and is rejected.
ACCEPTABLE_TMP_PATHS = frozenset(
    {
        # Private directory on the ESXi host, created with `mktemp -d`.
        "/tmp/vmctl-bootstrap.XXXXXXXXXX",
        # Same directory, created without `mktemp` from /dev/urandom.
        "/tmp/vmctl-bootstrap.$r",
    }
)

# A `/tmp` path in the sources: the leading part plus the name characters.
TMP_PATH_RE = re.compile(r"/tmp/[A-Za-z0-9._$-]*")

# A bare `/tmp` (the parent directory of a private temporary directory). The
# only acceptable use is the `${TMPDIR:-/tmp}` default.
BARE_TMP_RE = re.compile(r"/tmp(?!/)")

# The fixed paths that the issue reported. They must not come back.
FORBIDDEN_PATHS = (
    "/tmp/govc.tar.gz",
    "/tmp/govc-wrapper.sh",
    "/tmp/vmctl.yaml.",
    "/tmp/vmctl-bootstrap.env",
    "/tmp/vmctl-bootstrap.env.",
    "/tmp/vmctl-govc-version.out",
    "/tmp/vmctl-account-set.out",
    "/tmp/vmctl-account-add.out",
    "/tmp/vmctl-role-add.out",
    "/tmp/vmctl-perm.out",
    "/tmp/vmctl-$vm.vmx.b64",
    "/tmp/bootstrap-esxi-side.sh",
)

def _which(name):
    """Find an executable on PATH or in the standard system directories."""
    found = shutil.which(name)
    if found:
        return found
    for directory in SHELL_SEARCH_DIRS:
        candidate = pathlib.Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _available_posix_shells():
    """Return (argv, label) of the POSIX-only shells that are installed."""
    available = []
    for name in POSIX_SHELLS:
        path = _which(name)
        if not path:
            continue
        if name == "busybox":
            available.append(([path, "sh"], "busybox-sh"))
        else:
            available.append(([path], name))
    return available


def _select_posix_shell():
    """Return (argv, label) of the POSIX-only shell used for the ESXi side."""
    available = _available_posix_shells()
    if available:
        argv, label = available[0]
        return argv, label

    label = "/bin/sh"
    if "bash" in os.path.basename(os.realpath("/bin/sh")):
        label = "/bin/sh (bash)"
    return (["/bin/sh"],), label


SELECTED_SHELL, SELECTED_SHELL_LABEL = _select_posix_shell()


def pytest_generate_tests(metafunc):
    """Show the shell that proved a result in the id of every shell test."""
    if "shell_argv" in metafunc.fixturenames:
        metafunc.parametrize("shell_argv", [SELECTED_SHELL], ids=[SELECTED_SHELL_LABEL])


def _extract_heredoc() -> str:
    """Return the complete body of the generated ESXi helper."""
    lines = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8").splitlines()

    start = None
    for index, line in enumerate(lines):
        if line.strip().startswith("cat >") and HEREDOC_START in line:
            start = index + 1
            break
    if start is None:
        raise AssertionError("helper heredoc not found in bootstrap script")

    end = None
    for index in range(start, len(lines)):
        if lines[index].strip() == HEREDOC_END:
            end = index
            break
    if end is None:
        raise AssertionError("helper heredoc end marker not found")

    text = "\n".join(lines[start:end]) + "\n"
    text = text.replace("__ALLOWED_DATASTORES__", "datastore1,datastore2")
    text = text.replace("__DEFAULT_DATASTORE__", "datastore1")
    return text


# --- the helper commands ------------------------------------------------------
#
# The set of commands the client calls is DERIVED from `bin/vmctl`. A list
# that is maintained by hand cannot detect the drift it exists to prevent:
# dropping a command from the list leaves the suite green, and so does a new
# call in the client that the list does not mention.
#
# The other side of the comparison is derived from the generated helper: the
# arms of its `case`. Both directions are checked - a command the client
# calls that the helper does not offer is a call that fails on the host, and
# a command the helper offers that the client never calls is dead weight in
# the deployed interface.

VMCTL_PATH = REPO_ROOT / "bin" / "vmctl"

# The arms of the `case` of the generated helper: two spaces, the name of
# the command, a closing parenthesis.
HELPER_COMMAND_RE = re.compile(r"^  ([a-z][a-z0-9-]*)\)$", re.MULTILINE)


def _helper_calls():
    """Every call of the ESXi helper in `bin/vmctl`, with its command.

    The command of a call is the first element of the argument vector the
    call passes. A call whose command is not a literal is reported as
    `None`, so that a call the derivation cannot read is not silently
    dropped from the comparison.
    """
    tree = ast.parse(VMCTL_PATH.read_text(encoding="utf-8"))
    commands = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name != "run_esxi_helper":
            continue
        command = None
        for arg in node.args:
            if not isinstance(arg, ast.List) or not arg.elts:
                continue
            first = arg.elts[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                command = first.value
        commands.append(command)
    return commands


def _offered_helper_commands():
    """The commands the generated helper offers: the arms of its `case`."""
    return set(HELPER_COMMAND_RE.findall(_extract_heredoc()))


def _extract_assignment(text: str, name: str) -> str:
    """Return the top-level `name=...` assignment found in `text`."""
    for line in text.splitlines():
        if line.startswith(f"{name}="):
            return line
    raise AssertionError(f"assignment {name} not found")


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
def install_functions() -> str:
    """The installer's temporary-file helper functions."""
    return _extract_shell_functions(
        INSTALL_SCRIPT.read_text(encoding="utf-8"),
        {
            "make_private_tmpdir",
            "random_hex",
            "create_private_file",
            "write_private_file",
            "remove_install_tmpdir",
        },
    )


@pytest.fixture(scope="module")
def installer_cleanup_functions() -> str:
    """The installer's cleanup functions, including the EXIT trap handler."""
    return _extract_shell_functions(
        INSTALL_SCRIPT.read_text(encoding="utf-8"),
        {
            "make_private_tmpdir",
            "random_hex",
            "create_private_file",
            "write_private_file",
            "remove_install_tmpdir",
            "remove_remote_tmpdir",
            "cleanup_temp_files",
            "run",
            "run_sh",
        },
    )


@pytest.fixture(scope="module")
def installer_copy_functions() -> str:
    """The installer's copy/bootstrap step and the cleanup it relies on."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    functions = _extract_shell_functions(
        text,
        {
            "make_private_tmpdir",
            "random_hex",
            "create_private_file",
            "write_private_file",
            "remove_install_tmpdir",
            "remove_remote_tmpdir",
            "cleanup_temp_files",
            "run",
            "run_sh",
            "log",
            "die",
            "prompt_esxi_root_pass_if_needed",
            "build_esxi_ssh_cmd_prefix",
            "copy_and_run_esxi_bootstrap",
        },
    )
    # The remote command that creates the private directory on the ESXi host.
    return _extract_assignment(text, "REMOTE_MKTEMP_CMD") + "\n" + functions


@pytest.fixture(scope="module")
def bootstrap_functions() -> str:
    """The ESXi bootstrap's temporary-file helper functions."""
    return _extract_shell_functions(
        BOOTSTRAP_SCRIPT.read_text(encoding="utf-8"),
        {"make_tmp_dir", "random_hex", "create_private_file"},
    )


@pytest.fixture(scope="module")
def bootstrap_cleanup_functions() -> str:
    """The ESXi bootstrap's temporary-file helpers, including its trap."""
    return _extract_shell_functions(
        BOOTSTRAP_SCRIPT.read_text(encoding="utf-8"),
        {"make_tmp_dir", "random_hex", "create_private_file", "cleanup_tmp_dir"},
    )


def _run(shell_argv, script: str, *args, env=None):
    """Run a shell snippet; return the completed process."""
    return subprocess.run(
        [*shell_argv, "-c", script, "sh", *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def _mode(path: pathlib.Path) -> int:
    """Return the permission bits of `path`."""
    return stat.S_IMODE(path.stat().st_mode)


def _parse_assignments(stdout: str) -> dict:
    """Parse `KEY=value` lines printed by a shell snippet."""
    values = {}
    for line in stdout.strip().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


# ---------------------------------------------------------------------------
# 1. No fixed, predictable /tmp path may reappear.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "script_path",
    [INSTALL_SCRIPT, BOOTSTRAP_SCRIPT],
    ids=["install-full-stack", "bootstrap-esxi-side"],
)
def test_no_fixed_predictable_tmp_path_in_scripts(script_path):
    """Every literal `/tmp` path must be an `mktemp` template.

    A path that is entirely literal is predictable: a local user can create
    it (or a symlink with that name) before the root script writes to it.
    """
    text = script_path.read_text(encoding="utf-8")
    found = set(TMP_PATH_RE.findall(text))
    unexpected = sorted(path for path in found if path not in ACCEPTABLE_TMP_PATHS)
    assert not unexpected, (
        f"{script_path.name} writes to fixed, predictable /tmp paths: {unexpected}. "
        f"Only mktemp templates are acceptable: {sorted(ACCEPTABLE_TMP_PATHS)}"
    )


@pytest.mark.parametrize(
    "script_path",
    [INSTALL_SCRIPT, BOOTSTRAP_SCRIPT],
    ids=["install-full-stack", "bootstrap-esxi-side"],
)
def test_bare_tmp_is_only_used_as_the_mktemp_parent(script_path):
    """A bare `/tmp` may only appear as the `${TMPDIR:-/tmp}` default."""
    text = script_path.read_text(encoding="utf-8")
    # Comments may talk about /tmp; only executable text is checked.
    code = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    for match in BARE_TMP_RE.finditer(code):
        prefix = code[max(0, match.start() - 12) : match.start()]
        assert prefix.endswith("${TMPDIR:-"), (
            f"{script_path.name} uses a bare /tmp outside the TMPDIR default: "
            f"{prefix!r}/tmp"
        )


def test_scripts_route_their_temporary_files_through_a_private_directory():
    """Both scripts must build a private directory instead of using /tmp."""
    install = INSTALL_SCRIPT.read_text(encoding="utf-8")
    bootstrap = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")

    assert "make_private_tmpdir()" in install
    assert 'mktemp -d "$parent/vmctl-install.XXXXXXXXXX"' in install
    assert "make_tmp_dir()" in bootstrap
    assert 'mktemp -d "$tmp_parent/vmctl-bootstrap.XXXXXXXXXX"' in bootstrap


def test_no_fixed_tmp_path_in_the_generated_esxi_helper():
    """The installed helper must not write through a predictable path."""
    helper = _extract_heredoc()
    found = set(TMP_PATH_RE.findall(helper))
    assert not found, f"the generated helper writes to fixed /tmp paths: {sorted(found)}"


@pytest.mark.parametrize(
    "script_path",
    [INSTALL_SCRIPT, BOOTSTRAP_SCRIPT],
    ids=["install-full-stack", "bootstrap-esxi-side"],
)
def test_reported_fixed_tmp_paths_are_gone(script_path):
    """The paths reported in issue #45 must not be back."""
    text = script_path.read_text(encoding="utf-8")
    for forbidden in FORBIDDEN_PATHS:
        assert forbidden not in text, (
            f"{script_path.name} uses the fixed /tmp path {forbidden!r} again"
        )


def test_bootstrap_output_files_use_the_private_directory():
    """The esxcli/vim-cmd output files must not have a fixed path."""
    text = BOOTSTRAP_SCRIPT.read_text(encoding="utf-8")
    for name in ("ACCOUNT_SET_OUT", "ACCOUNT_ADD_OUT", "ROLE_ADD_OUT", "PERM_OUT"):
        assert f'"${name}"' in text, f"{name} is not used for the command output"
    # Every output path is derived from the private temporary directory.
    assert 'ACCOUNT_SET_OUT="$TMP_DIR/account-set.out"' in text
    assert 'ACCOUNT_ADD_OUT="$TMP_DIR/account-add.out"' in text
    assert 'ROLE_ADD_OUT="$TMP_DIR/role-add.out"' in text
    assert 'PERM_OUT="$TMP_DIR/perm.out"' in text


def test_credential_file_is_written_into_the_private_install_tmpdir():
    """The credential file must be written below the private directory.

    The credential file carries API_PASS and SSH_PASS, so it may only live in
    the private, randomly named directory and never at a fixed /tmp path.
    """
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert "API_PASS='$API_PASS'" in text
    assert 'tmp_env_local="$INSTALL_TMPDIR/vmctl-bootstrap.env"' in text
    assert 'write_private_file "$tmp_env_local"' in text
    # The old fixed path must not be assigned to the credential file.
    assert 'tmp_env_local="/tmp/' not in text


def test_scripts_parse_under_their_target_shells():
    """The installer is bash; the bootstrap must stay POSIX sh."""
    completed = subprocess.run(
        ["bash", "-n", str(INSTALL_SCRIPT)], capture_output=True, text=True, timeout=60
    )
    assert completed.returncode == 0, f"bash -n failed: {completed.stderr}"

    for argv, label in _available_posix_shells():
        completed = subprocess.run(
            [*argv, "-n", str(BOOTSTRAP_SCRIPT)], capture_output=True, text=True, timeout=60
        )
        assert completed.returncode == 0, f"{label} -n failed: {completed.stderr}"


def test_the_cleanup_trap_is_installed_exactly_once():
    """The EXIT trap that removes the temporary files must not be replaced.

    A second `trap ... EXIT` silently disables the cleanup, so exactly one
    EXIT trap may be installed per script.
    """
    expected = {
        "install-full-stack": ("cleanup_temp_files", INSTALL_SCRIPT),
        "bootstrap-esxi-side": ("cleanup_tmp_dir", BOOTSTRAP_SCRIPT),
    }
    for name, (handler, script_path) in expected.items():
        text = script_path.read_text(encoding="utf-8")
        assert text.count(f"trap {handler} EXIT") == 1, (
            f"{name} must install the cleanup trap exactly once"
        )
        exit_traps = re.findall(
            r"^\s*trap\s+(?!-)\S.*\bEXIT\b", text, flags=re.MULTILINE
        )
        assert len(exit_traps) == 1, (
            f"{name} installs more than one EXIT trap, which would replace the "
            f"cleanup: {exit_traps}"
        )


# ---------------------------------------------------------------------------
# 2. The credential file is created with restrictive permissions.
# ---------------------------------------------------------------------------


def test_credential_file_is_0600_inside_a_0700_private_directory(
    tmp_path, install_functions
):
    """The credential file must be 0600 inside a 0700 private directory."""
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()
    functions = tmp_path / "install-functions.sh"
    functions.write_text(install_functions, encoding="utf-8")

    script = (
        "set -eu\n"
        '. "$1"\n'
        'INSTALL_TMPDIR="$(make_private_tmpdir)"\n'
        'cred="$INSTALL_TMPDIR/vmctl-bootstrap.env"\n'
        "write_private_file \"$cred\" <<'CRED'\n"
        "API_USER='vmctl-api'\n"
        "API_PASS='sup3r-s3cret'\n"
        "SSH_PASS='an0ther-s3cret'\n"
        "CRED\n"
        'printf "DIR=%s\\n" "$INSTALL_TMPDIR"\n'
        'printf "CRED=%s\\n" "$cred"\n'
    )
    completed = _run(
        ("bash",), script, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == 0, completed.stderr

    values = _parse_assignments(completed.stdout)
    private_dir = pathlib.Path(values["DIR"])
    credential = pathlib.Path(values["CRED"])

    # The private directory must be inside the sandbox, not in the real /tmp.
    assert private_dir.parent == sandbox
    assert _mode(private_dir) == 0o700
    assert _mode(credential) == 0o600
    assert credential.parent == private_dir

    content = credential.read_text(encoding="utf-8")
    assert "API_PASS='sup3r-s3cret'" in content
    assert "SSH_PASS='an0ther-s3cret'" in content


def test_credential_file_is_removed_by_the_cleanup(tmp_path, install_functions):
    """The cleanup must remove the credential file and its directory."""
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()
    functions = tmp_path / "install-functions.sh"
    functions.write_text(install_functions, encoding="utf-8")

    create = (
        "set -eu\n"
        '. "$1"\n'
        'INSTALL_TMPDIR="$(make_private_tmpdir)"\n'
        'cred="$INSTALL_TMPDIR/vmctl-bootstrap.env"\n'
        "write_private_file \"$cred\" <<'CRED'\n"
        "API_PASS='sup3r-s3cret'\n"
        "CRED\n"
        'printf "DIR=%s\\n" "$INSTALL_TMPDIR"\n'
    )
    completed = _run(
        ("bash",), create, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == 0, completed.stderr
    private_dir = pathlib.Path(completed.stdout.strip().split("=", 1)[1])
    credential = private_dir / "vmctl-bootstrap.env"
    assert credential.is_file()

    cleanup = 'set -eu\n. "$1"\nINSTALL_TMPDIR="$2"\nremove_install_tmpdir\n'
    completed = _run(("bash",), cleanup, str(functions), str(private_dir))
    assert completed.returncode == 0, completed.stderr

    assert not private_dir.exists(), "the private temporary directory was not removed"
    assert not credential.exists(), "the credential file was not removed"


def test_credential_write_does_not_create_a_fixed_tmp_path(tmp_path, install_functions):
    """Writing the credentials must not leave a file at a fixed /tmp path."""
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()
    functions = tmp_path / "install-functions.sh"
    functions.write_text(install_functions, encoding="utf-8")

    def vmctl_entries():
        try:
            return sorted(name for name in os.listdir("/tmp") if name.startswith("vmctl"))
        except OSError:
            return []

    before = vmctl_entries()

    script = (
        "set -eu\n"
        '. "$1"\n'
        'INSTALL_TMPDIR="$(make_private_tmpdir)"\n'
        "write_private_file \"$INSTALL_TMPDIR/vmctl-bootstrap.env\" <<'CRED'\n"
        "API_PASS='sup3r-s3cret'\n"
        "CRED\n"
        "remove_install_tmpdir\n"
    )
    completed = _run(
        ("bash",), script, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == 0, completed.stderr

    after = vmctl_entries()
    assert after == before, (
        f"the run created entries under /tmp: {sorted(set(after) - set(before))}"
    )
    assert not os.path.exists("/tmp/vmctl-bootstrap.env")


def test_private_tmpdir_name_is_unpredictable(tmp_path, install_functions):
    """Two private directories must not share a name."""
    functions = tmp_path / "install-functions.sh"
    functions.write_text(install_functions, encoding="utf-8")
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()

    script = 'set -eu\n. "$1"\nmake_private_tmpdir\nmake_private_tmpdir\n'
    completed = _run(
        ("bash",), script, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == 0, completed.stderr
    names = [line for line in completed.stdout.strip().splitlines() if line]
    assert len(names) == 2
    assert names[0] != names[1]
    for name in names:
        assert name.startswith(str(sandbox))
        assert _mode(pathlib.Path(name)) == 0o700


@pytest.mark.parametrize("failing_status", [1, 42])
def test_exit_trap_removes_the_credential_file_on_failure(
    tmp_path, installer_cleanup_functions, failing_status
):
    """A failing run must still remove the credential file.

    The EXIT trap is the only cleanup that runs when the installer aborts, so
    it must remove the private directory even when the failing command is not
    a clean error.
    """
    functions = tmp_path / "installer-core.sh"
    functions.write_text(installer_cleanup_functions, encoding="utf-8")
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()

    script = (
        "set -eu\n"
        '. "$1"\n'
        "trap cleanup_temp_files EXIT\n"
        'INSTALL_TMPDIR="$(make_private_tmpdir)"\n'
        'cred="$INSTALL_TMPDIR/vmctl-bootstrap.env"\n'
        "write_private_file \"$cred\" <<'CRED'\n"
        "API_PASS='sup3r-s3cret'\n"
        "CRED\n"
        'printf "CRED=%s\\n" "$cred"\n'
        f"exit {failing_status}\n"
    )
    completed = _run(
        ("bash",), script, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == failing_status
    credential = pathlib.Path(completed.stdout.strip().split("=", 1)[1])
    assert not credential.exists(), "the credential file survived a failed run"
    assert not credential.parent.exists(), "the private directory survived a failed run"


# ---------------------------------------------------------------------------
# 3. The ESXi-side bootstrap.
# ---------------------------------------------------------------------------


def test_bootstrap_private_directory_is_0700_and_output_files_are_0600(
    shell_argv, tmp_path, bootstrap_functions
):
    """The bootstrap's private directory and its output files are private."""
    functions = tmp_path / "bootstrap-functions.sh"
    functions.write_text(bootstrap_functions, encoding="utf-8")
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()

    script = (
        "set -eu\n"
        '. "$1"\n'
        'TMP_DIR="$(make_tmp_dir)"\n'
        'out="$TMP_DIR/account-set.out"\n'
        'create_private_file "$out"\n'
        'printf "DIR=%s\\n" "$TMP_DIR"\n'
        'printf "OUT=%s\\n" "$out"\n'
    )
    completed = _run(
        shell_argv, script, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == 0, completed.stderr

    values = _parse_assignments(completed.stdout)
    private_dir = pathlib.Path(values["DIR"])
    output = pathlib.Path(values["OUT"])

    assert private_dir.parent == sandbox
    assert _mode(private_dir) == 0o700
    assert _mode(output) == 0o600
    assert output.parent == private_dir


def test_bootstrap_private_directory_survives_a_missing_mktemp(
    shell_argv, tmp_path, bootstrap_functions
):
    """Without `mktemp` the bootstrap must still use a private directory.

    `mkdir` never follows a symlink, so the fallback cannot be redirected
    through a pre-created path; the name is taken from /dev/urandom so it
    stays unpredictable.
    """
    functions = tmp_path / "bootstrap-functions.sh"
    functions.write_text(bootstrap_functions, encoding="utf-8")
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()

    # A PATH without mktemp, but with the tools the fallback needs.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool in ("mkdir", "chmod", "rm", "cat", "od", "tr"):
        source = _which(tool)
        if source:
            (fake_bin / tool).symlink_to(source)
    assert not (fake_bin / "mktemp").exists()

    script = (
        "set -eu\n"
        '. "$1"\n'
        'TMP_DIR="$(make_tmp_dir)"\n'
        'printf "DIR=%s\\n" "$TMP_DIR"\n'
    )
    completed = _run(
        shell_argv,
        script,
        str(functions),
        env={**os.environ, "TMPDIR": str(sandbox), "PATH": str(fake_bin)},
    )
    assert completed.returncode == 0, completed.stderr

    private_dir = pathlib.Path(completed.stdout.strip().split("=", 1)[1])
    assert private_dir.parent == sandbox
    assert _mode(private_dir) == 0o700
    # The name must not be the plain mktemp template.
    assert "XXXXXX" not in private_dir.name


def test_bootstrap_exit_trap_removes_the_private_directory_on_failure(
    shell_argv, tmp_path, bootstrap_cleanup_functions
):
    """A failing bootstrap must still remove its private directory."""
    functions = tmp_path / "bootstrap-core.sh"
    functions.write_text(bootstrap_cleanup_functions, encoding="utf-8")
    sandbox = tmp_path / "tmp-root"
    sandbox.mkdir()

    script = (
        "set -eu\n"
        '. "$1"\n'
        "trap cleanup_tmp_dir EXIT\n"
        'TMP_DIR="$(make_tmp_dir)"\n'
        'printf "DIR=%s\\n" "$TMP_DIR"\n'
        "exit 7\n"
    )
    completed = _run(
        shell_argv, script, str(functions), env={**os.environ, "TMPDIR": str(sandbox)}
    )
    assert completed.returncode == 7, completed.stderr
    private_dir = pathlib.Path(completed.stdout.strip().split("=", 1)[1])
    assert not private_dir.exists(), "the private directory survived a failed run"


# ---------------------------------------------------------------------------
# 4. The dead `write-vmx-b64` helper command.
# ---------------------------------------------------------------------------

def test_helper_no_longer_defines_the_dead_write_vmx_b64_command():
    """`write-vmx-b64` had no caller in bin/vmctl, so it is removed."""
    helper = _extract_heredoc()
    assert "write-vmx-b64" not in helper
    assert "/tmp/" not in helper


def test_the_helper_offers_exactly_the_commands_that_bin_vmctl_calls():
    """The client and the helper agree on the commands they share.

    Both directions are checked. A command the client calls that the helper
    does not offer is a call that fails on the host, and a command the
    helper offers that the client never calls is a command nobody can reach.
    """
    calls = _helper_calls()
    assert calls, "no call of the ESXi helper was found in bin/vmctl"
    assert None not in calls, (
        "a call of the ESXi helper does not name its command as a literal, "
        "so the derivation cannot compare it"
    )

    called = set(calls)
    offered = _offered_helper_commands()
    assert offered, "no command was found in the generated helper"

    assert called == offered, (
        "the client and the helper do not agree on the commands: "
        f"the client calls {sorted(called - offered)} that the helper does "
        f"not offer, and the helper offers {sorted(offered - called)} that "
        "the client never calls"
    )


def test_the_derived_commands_are_the_commands_of_the_helper():
    """The derivation reads the call sites of the client, not a list.

    The commands the client calls are read from the source of `bin/vmctl`.
    A list that is maintained by hand cannot detect the drift it exists to
    prevent, so the list is gone.
    """
    source = (REPO_ROOT / "bin" / "vmctl").read_text(encoding="utf-8")

    assert "CALLED_HELPER_COMMANDS" not in source
    calls = _helper_calls()
    assert len(calls) > len(set(calls)), (
        "the derivation found one call site per command, which is not what "
        "the client does: the preflight and the power state are asked for "
        "more than once"
    )


# ---------------------------------------------------------------------------
# 5. The ESXi-side copy fails: both temporary copies must be cleaned up.
# ---------------------------------------------------------------------------


def _remote_removal_script():
    """The shell snippet that removes a remote directory and reports the outcome."""
    return (
        "set -eu\n"
        '. "$1"\n'
        'ssh_opts=(-p 22)\n'
        "ESXI_ROOT_USER=root\n"
        "ESXI_HOST=esxi.example.test\n"
        'if remove_remote_tmpdir "$2"; then\n'
        '  printf "RESULT=removed\\n"\n'
        "else\n"
        '  printf "RESULT=not-removed\\n"\n'
        "fi\n"
    )


def test_a_confirmed_remote_removal_reports_success(tmp_path, installer_copy_functions):
    """A removal that is confirmed reports that the directory is gone."""
    functions = tmp_path / "installer-core.sh"
    functions.write_text(installer_copy_functions, encoding="utf-8")

    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    remote_dir = tmp_path / "remote"
    remote_dir.mkdir()

    (stub_bin / "ssh").write_text(
        "#!/bin/sh\n"
        'cmd=""\n'
        'for arg in "$@"; do cmd="$arg"; done\n'
        'case "$cmd" in\n'
        '  "rm -rf "*) rm -rf "${cmd#rm -rf }"; exit 0 ;;\n'
        '  "test ! -e "*) test ! -e "${cmd#test ! -e }"; exit $? ;;\n'
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    (stub_bin / "ssh").chmod(0o755)

    completed = _run(
        ("bash",),
        _remote_removal_script(),
        str(functions),
        str(remote_dir),
        env={**os.environ, "PATH": f"{stub_bin}:{os.environ['PATH']}"},
    )

    assert completed.returncode == 0, completed.stderr
    assert "RESULT=removed" in completed.stdout
    assert not remote_dir.exists()


def test_a_failed_remote_removal_is_retried_and_reported(tmp_path, installer_copy_functions):
    """A directory that could not be removed must not be reported as removed.

    The directory holds the credentials of the bootstrap, so the removal is
    confirmed: it is retried, and a directory that is still there is
    reported as an error instead of being silently ignored.
    """
    functions = tmp_path / "installer-core.sh"
    functions.write_text(installer_copy_functions, encoding="utf-8")

    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    calls = tmp_path / "ssh-calls"

    # Every ssh call fails: the connection is dropped, so neither the
    # removal nor the check that confirms it can be carried out.
    (stub_bin / "ssh").write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$SSH_CALLS"\n'
        "exit 1\n",
        encoding="utf-8",
    )
    (stub_bin / "ssh").chmod(0o755)

    completed = _run(
        ("bash",),
        _remote_removal_script(),
        str(functions),
        "/tmp/vmctl-bootstrap.abc123",
        env={
            **os.environ,
            "PATH": f"{stub_bin}:{os.environ['PATH']}",
            "SSH_CALLS": str(calls),
        },
    )

    assert completed.returncode == 0, completed.stderr
    assert "RESULT=not-removed" in completed.stdout
    # The removal was retried instead of being given up on.
    attempts = [line for line in calls.read_text(encoding="utf-8").splitlines() if line]
    assert len(attempts) >= 2, attempts
    # The failure was reported, and not swallowed.
    assert any(
        "still holds the bootstrap credentials" in line
        for line in completed.stdout.splitlines()
    ), completed.stdout


def test_failed_copy_removes_the_local_and_the_remote_credentials(tmp_path, installer_copy_functions):
    """A failed copy must not leave the credentials on either side.

    The ssh/scp calls are replaced by stubs so that the copy sequence can be
    driven without an ESXi host: the stubbed `scp` fails on the credential
    copy, and the stubbed `ssh` creates and removes the "remote" directory.
    """
    functions = tmp_path / "installer-core.sh"
    functions.write_text(installer_copy_functions, encoding="utf-8")

    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    remote_dir = tmp_path / "remote"
    counter = tmp_path / "scp-calls"

    (stub_bin / "ssh").write_text(
        "#!/bin/sh\n"
        'cmd=""\n'
        'for arg in "$@"; do cmd="$arg"; done\n'
        'case "$cmd" in\n'
        '  *"mktemp -d"*) mkdir -p "$FAKE_REMOTE_DIR"; printf "%s\\n" "$FAKE_REMOTE_DIR"; exit 0 ;;\n'
        '  "rm -rf "*) rm -rf "${cmd#rm -rf }"; exit 0 ;;\n'
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    (stub_bin / "scp").write_text(
        "#!/bin/sh\n"
        'count=$(cat "$SCP_COUNTER" 2>/dev/null || echo 0)\n'
        'count=$((count + 1))\n'
        'printf "%s" "$count" > "$SCP_COUNTER"\n'
        'if [ "$count" -ge 2 ]; then echo "stubbed scp failure" >&2; exit 1; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    for name in ("ssh", "scp"):
        (stub_bin / name).chmod(0o755)

    app_dir = tmp_path / "app"
    (app_dir / "secrets").mkdir(parents=True)
    (app_dir / "secrets" / "vmctl_ssh_key.pub").write_text("ssh-ed25519 AAAA test\n", encoding="utf-8")

    local_tmp_root = tmp_path / "local-tmp"
    local_tmp_root.mkdir()

    script = (
        "set -eu\n"
        '. "$1"\n'
        "trap cleanup_temp_files EXIT\n"
        'INSTALL_TMPDIR="$(make_private_tmpdir)"\n'
        'printf "DIR=%s\\n" "$INSTALL_TMPDIR"\n'
        "copy_and_run_esxi_bootstrap\n"
    )
    env = {
        **os.environ,
        "PATH": f"{stub_bin}:{os.environ['PATH']}",
        "TMPDIR": str(local_tmp_root),
        "FAKE_REMOTE_DIR": str(remote_dir),
        "SCP_COUNTER": str(counter),
        "DRY_RUN": "0",
        "APP_DIR": str(app_dir),
        "SCRIPT_DIR": str(REPO_ROOT / "scripts"),
        "ESXI_ROOT_USER": "root",
        "ESXI_HOST": "esxi.example.test",
        "ESXI_ROOT_PORT": "22",
        "ESXI_ROOT_SSH_KEY": str(tmp_path / "id_esxi"),
        "API_USER": "vmctl-api",
        "API_PASS": "sup3r-s3cret",
        "SSH_USER": "vmctl-ssh",
        "SSH_PASS": "an0ther-s3cret",
        "HERMES_IP": "10.0.0.5",
        "DATASTORES": "datastore1",
        "DEFAULT_DATASTORE": "datastore1",
        "SSH_ROLE": "Admin",
        "INSTALL_HELPER": "1",
        "VM_DISK_FORMAT": "thin",
    }
    completed = _run(("bash",), script, str(functions), env=env)

    # The copy of the credential file failed, so the run must fail.
    assert completed.returncode != 0, completed.stdout

    private_dir = pathlib.Path(
        [line for line in completed.stdout.splitlines() if line.startswith("DIR=")][0].split("=", 1)[1]
    )
    assert not private_dir.exists(), "the local credential file survived a failed copy"
    assert not remote_dir.exists(), "the remote credential file survived a failed copy"
