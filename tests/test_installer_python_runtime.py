"""The installer must state and check the Python it uses (issues #30, #31).

The README advertised Python 3.8+, and the version the syntax of `bin/vmctl`
needs is 3.10: the annotations of the module - `bytes | None` and
`list[str]` - are evaluated when the module is loaded, because the
evaluation of the annotations is not postponed. On an older interpreter the
tool stopped with a `TypeError` from deep inside the module, which says
nothing about what the operator has to do.

The project targets the latest stable release of Python, so the baseline is
that release and not the version the syntax happens to need.

The installer had two problems of its own:

- it installed the dependency with `pip install --user` as root, so the
  dependency landed in the user site of root, which is not on the import path
  of the runtime user that runs the tool;
- it never said which interpreter it used, and it went on with an interpreter
  that cannot run the tool.

The installer is a shell script that needs root, so its functions are
extracted from the script and sourced in a bash subprocess with stubbed
binaries: the assertions run against the code that is actually installed, and
they need neither root nor a network.
"""
import os
import pathlib
import re
import shutil
import subprocess

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-full-stack.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "tests.yml"
README = REPO_ROOT / "README.md"
VMCTL = REPO_ROOT / "bin" / "vmctl"

# The baseline of the program: the latest stable release of Python. The
# authority is the MIN_PYTHON_VERSION constant of the program; the test
# proves that everything else names the same version.
SUPPORTED_PYTHON = "3.15"


def _extract_shell_functions(text: str, names) -> str:
    """Return the named top-level shell functions found in `text`."""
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


def _extract_assignment(text: str, name: str) -> str:
    """Return the top-level `name=...` assignment found in `text`."""
    for line in text.splitlines():
        if line.startswith(f"{name}="):
            return line
    raise AssertionError(f"assignment {name} not found")


def _run_bash(script: str, *args, env=None):
    """Run a bash snippet; return the completed process."""
    return subprocess.run(
        ["bash", "-c", script, "sh", *[str(arg) for arg in args]],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )


# ---------------------------------------------------------------------------
# The baseline of the program.
# ---------------------------------------------------------------------------


def test_the_program_declares_the_baseline_as_a_constant(vmctl):
    """The minimum supported version is a named constant of the program."""
    assert vmctl.MIN_PYTHON_VERSION == (3, 15)
    assert vmctl.MIN_PYTHON_VERSION_TEXT == SUPPORTED_PYTHON


def test_an_old_interpreter_is_refused_with_a_clear_message(vmctl, capsys):
    """The check produces a message, not a `TypeError` from the module."""
    with pytest.raises(SystemExit) as exit_info:
        vmctl.require_supported_python((3, 9, 18))

    assert exit_info.value.code == 1
    message = capsys.readouterr().err
    assert "3.15 or newer is required" in message
    assert "3.9.18" in message


def test_a_supported_interpreter_is_accepted(vmctl):
    """The baseline itself, and everything above it, is accepted."""
    vmctl.require_supported_python((3, 15, 0))
    vmctl.require_supported_python((3, 15, 2))
    vmctl.require_supported_python((4, 0, 0))


def test_the_check_runs_when_the_program_is_loaded():
    """The check is part of the start of the program, before the syntax."""
    text = VMCTL.read_text(encoding="utf-8")
    # The check is called at the top level of the module.
    assert re.search(r"^require_supported_python\(\)$", text, re.M)
    # The check comes before the import of the dependency, so that an old
    # interpreter is named as the reason and not as a missing module.
    assert text.index("require_supported_python()") < text.index("import yaml")
    # The check comes before the first annotation that needs the baseline.
    assert text.index("require_supported_python()") < text.index("stdin: bytes | None")


def test_the_installer_fallback_names_the_same_version():
    """The fallback of the installer and the program agree about the baseline."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assignment = _extract_assignment(text, "VMCTL_MIN_PYTHON_VERSION")
    assert assignment == f'VMCTL_MIN_PYTHON_VERSION="{SUPPORTED_PYTHON}"'


# ---------------------------------------------------------------------------
# The stubs of the installer.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def real_python() -> str:
    """The real python3 of the host."""
    path = shutil.which("python3")
    if not path:
        pytest.skip("python3 is not available")
    return path


PYTHON_STUB = """#!/bin/sh
# A stub `python3` for the installer tests.
#
# It answers the version query, the import check and the pip install from the
# state of the test, so that the installer can be exercised without a network
# and without touching the Python of the host. Every other call is passed to
# the real interpreter.
case "$1" in
  -c)
    case "$2" in
      *sys.executable*)
        printf '@SELF@\\n'
        exit 0
        ;;
      *version_info*)
        printf '@VERSION@\\n'
        exit 0
        ;;
      "import yaml")
        if [ -f "@MARKER@" ]; then
          exit 0
        fi
        exit 1
        ;;
    esac
    ;;
  -m)
    if [ "$2" = "pip" ]; then
      printf 'pip %s\\n' "$*" >> "@CALL_LOG@"
      case " $4 " in
        " @PIP_ALLOWED@ ")
          : > "@MARKER@"
          exit 0
          ;;
      esac
      exit 1
    fi
    ;;
esac
exec "@REAL_PYTHON@" "$@"
"""

PACKAGE_STUB = """#!/bin/sh
# A stub package manager: it records the call and answers like a package that
# installs the dependency.
printf '%s %s\\n' "@NAME@" "$*" >> "@CALL_LOG@"
if [ -n "@STATUS@" ] && [ "@STATUS@" != "0" ]; then
  exit "@STATUS@"
fi
: > "@MARKER@"
exit 0
"""

SUDO_STUB = """#!/bin/sh
# A stub `sudo`: it drops the user option and runs the command as it is.
printf 'sudo %s\\n' "$*" >> "@CALL_LOG@"
if [ -n "@SUDO_STATUS@" ] && [ "@SUDO_STATUS@" != "0" ]; then
  exit "@SUDO_STATUS@"
fi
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


class _Stub:
    """The stubbed environment of one installer run."""

    def __init__(self, tmp_path, real_python, python_version="3.15"):
        self.tmp_path = tmp_path
        self.bin = tmp_path / "stub-bin"
        self.bin.mkdir()
        self.marker = tmp_path / "yaml-installed.marker"
        self.call_log = tmp_path / "calls.log"
        self.call_log.write_text("", encoding="utf-8")
        self.python_version = python_version
        self.pip_allowed = "--break-system-packages"
        self.dnf_status = "0"
        self.sudo_status = "0"
        self.real_python = real_python

    def write(self, name: str, body: str) -> pathlib.Path:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def build(self) -> pathlib.Path:
        self.write(
            "python3",
            PYTHON_STUB.replace("@VERSION@", self.python_version)
            .replace("@SELF@", str(self.bin / "python3"))
            .replace("@MARKER@", str(self.marker))
            .replace("@CALL_LOG@", str(self.call_log))
            .replace("@PIP_ALLOWED@", self.pip_allowed)
            .replace("@REAL_PYTHON@", self.real_python),
        )
        self.write("sudo", SUDO_STUB.replace("@CALL_LOG@", str(self.call_log)).replace("@SUDO_STATUS@", self.sudo_status))
        for name in ("dnf", "apt-get"):
            self.write(
                name,
                PACKAGE_STUB.replace("@NAME@", name)
                .replace("@CALL_LOG@", str(self.call_log))
                .replace("@MARKER@", str(self.marker))
                .replace("@STATUS@", self.dnf_status),
            )
        return self.bin

    def calls(self):
        """The recorded calls of the stubbed binaries."""
        text = self.call_log.read_text(encoding="utf-8")
        return [line for line in text.splitlines() if line]

    def install_calls(self):
        """The recorded calls that install something."""
        return [call for call in self.calls() if not call.startswith("sudo ")]

    def env(self) -> dict:
        """The environment of a run."""
        env = dict(os.environ)
        env["PATH"] = f"{self.bin}:{env['PATH']}"
        return env


@pytest.fixture
def stub(tmp_path, real_python):
    """A stubbed environment for the installer."""
    return _Stub(tmp_path, real_python)


@pytest.fixture(scope="module")
def installer_functions() -> str:
    """The installer's interpreter and dependency functions."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    functions = _extract_shell_functions(
        text,
        {
            "install_packages",
            "select_python_interpreter",
            "required_python_version",
            "program_min_python_version",
            "runtime_python",
            "python_version",
            "version_at_least",
            "runtime_can_import_yaml",
            "install_distro_dependency",
            "install_dependency_with_pip",
            "install_runtime_dependency",
            "run",
            "run_sh",
            "log",
            "die",
        },
    )
    constants = "\n".join(
        [
            _extract_assignment(text, "RUNTIME_PATH"),
            _extract_assignment(text, "VMCTL_MIN_PYTHON_VERSION"),
        ]
    )
    return constants + "\n" + functions


def _program(tmp_path, version: str = SUPPORTED_PYTHON) -> pathlib.Path:
    """A vmctl program that declares a minimum version."""
    app_dir = tmp_path / "app"
    (app_dir / "bin").mkdir(parents=True, exist_ok=True)
    program = app_dir / "bin" / "vmctl"
    program.write_text(f'MIN_PYTHON_VERSION = ({version.split(".")[0]}, {version.split(".")[1]})\n', encoding="utf-8")
    return program


def _select_script(functions: pathlib.Path) -> str:
    """A shell snippet that selects the interpreter."""
    return (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'SCRIPT_DIR="$3"\n'
        'RUNTIME_PATH="$4"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'DRY_RUN=0\n'
        "select_python_interpreter\n"
        'printf "PYTHON_BIN=%s\\n" "$PYTHON_BIN"\n'
    )


def _run_select(tmp_path, stub, installer_functions, app_dir):
    """Run the interpreter selection of the installer."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir(exist_ok=True)
    return _run_bash(
        _select_script(functions),
        str(functions),
        str(app_dir),
        str(empty),
        str(stub.bin),
        env=stub.env(),
    )


# ---------------------------------------------------------------------------
# The interpreter of the runtime.
# ---------------------------------------------------------------------------


def test_the_interpreter_of_the_runtime_is_selected(tmp_path, stub, installer_functions):
    """The installer states the interpreter it uses."""
    stub.build()
    app_dir = _program(tmp_path).parent.parent

    completed = _run_select(tmp_path, stub, installer_functions, app_dir)

    assert completed.returncode == 0, completed.stderr
    assert f"PYTHON_BIN={stub.bin / 'python3'}" in completed.stdout
    # The installer says which interpreter it uses.
    assert "Using the Python interpreter" in completed.stdout
    assert stub.python_version in completed.stdout


def test_an_interpreter_below_the_baseline_is_refused(tmp_path, stub, installer_functions):
    """The installer stops instead of installing a tool that cannot start."""
    stub.python_version = "3.9"
    stub.build()
    app_dir = _program(tmp_path).parent.parent

    completed = _run_select(tmp_path, stub, installer_functions, app_dir)

    assert completed.returncode != 0
    assert "3.15 or newer" in completed.stderr
    # The message names what has to be installed.
    assert "dnf module install" in completed.stderr
    assert "apt-get install" in completed.stderr
    # The example command names the baseline, not an older release.
    assert "python:3.15" in completed.stderr
    assert "python3.15" in completed.stderr


def test_the_baseline_of_the_program_is_the_one_that_is_enforced(tmp_path, stub, installer_functions):
    """The installer follows the program, not its own fallback."""
    # The interpreter satisfies the fallback of the installer, but not the
    # baseline of the program.
    stub.python_version = "3.15"
    stub.build()
    # The program needs a newer version than the fallback of the installer.
    app_dir = _program(tmp_path, version="3.16").parent.parent

    completed = _run_select(tmp_path, stub, installer_functions, app_dir)

    assert completed.returncode != 0
    assert "3.16 or newer" in completed.stderr


def test_the_fallback_is_used_when_the_program_is_not_there(tmp_path, stub, installer_functions):
    """Without a program, the fallback of the installer is the baseline."""
    stub.build()
    app_dir = tmp_path / "app"
    app_dir.mkdir()

    completed = _run_select(tmp_path, stub, installer_functions, app_dir)

    assert completed.returncode == 0, completed.stderr
    assert "3.15 or newer" in completed.stdout


def test_the_runtime_path_of_the_installer_is_the_one_of_the_runtime():
    """The helper calls of the runtime use the path of the runtime."""
    text = INSTALL_SCRIPT.read_text(encoding="utf-8")
    assert _extract_assignment(text, "RUNTIME_PATH") == (
        'RUNTIME_PATH="/usr/local/bin:/usr/bin:/bin"'
    )


def test_a_dry_run_goes_on_without_the_runtime_user(tmp_path, stub, installer_functions):
    """A dry run does not create the runtime user, and does not stop either."""
    # The runtime user does not exist yet, so it cannot be asked.
    stub.sudo_status = "1"
    stub.build()
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    app_dir = _program(tmp_path).parent.parent
    empty = tmp_path / "empty"
    empty.mkdir()
    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'SCRIPT_DIR="$3"\n'
        'RUNTIME_PATH="$4"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'DRY_RUN=1\n'
        "select_python_interpreter\n"
    )

    completed = _run_bash(
        script,
        str(functions),
        str(app_dir),
        str(empty),
        str(stub.bin),
        env=stub.env(),
    )

    assert completed.returncode == 0, completed.stderr
    assert "could not be asked" in completed.stdout


# ---------------------------------------------------------------------------
# The dependency of the runtime.
# ---------------------------------------------------------------------------


def _dependency_script(functions: pathlib.Path) -> str:
    """A shell snippet that installs the dependency of the runtime."""
    return (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'SCRIPT_DIR="$3"\n'
        'PYTHON_BIN="$4"\n'
        'RUNTIME_PATH="$5"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'VMCTL_GROUP="vmctl"\n'
        'DRY_RUN=0\n'
        "install_runtime_dependency\n"
    )


def _install_dependency(tmp_path, stub, installer_functions):
    """Run the dependency step of the installer."""
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    return _run_bash(
        _dependency_script(functions),
        str(functions),
        str(app_dir),
        str(empty),
        str(stub.bin / "python3"),
        str(stub.bin),
        env=stub.env(),
    )


def test_the_dependency_is_installed_from_the_package_of_the_distribution(
    tmp_path, stub, installer_functions
):
    """The package of the distribution is the first strategy."""
    stub.build()
    completed = _install_dependency(tmp_path, stub, installer_functions)

    assert completed.returncode == 0, completed.stderr
    calls = stub.calls()
    assert any(call.startswith("dnf ") for call in calls)
    assert not any(call.startswith("pip ") for call in calls)
    assert "installed from the package of the distribution" in completed.stdout


def test_the_dependency_is_installed_with_pip_when_there_is_no_package(
    tmp_path, stub, installer_functions
):
    """A system whose Python is externally managed is served by pip."""
    stub.dnf_status = "1"
    stub.build()
    completed = _install_dependency(tmp_path, stub, installer_functions)

    assert completed.returncode == 0, completed.stderr
    calls = stub.calls()
    assert any(call.startswith("pip ") for call in calls)
    assert "--break-system-packages" in " ".join(calls)
    assert "installed with pip" in completed.stdout


def test_the_user_site_of_the_runtime_user_is_the_fallback_of_pip(
    tmp_path, stub, installer_functions
):
    """A pip that refuses the flag falls back to the user site of the runtime."""
    stub.dnf_status = "1"
    stub.pip_allowed = "--user"
    stub.build()
    completed = _install_dependency(tmp_path, stub, installer_functions)

    assert completed.returncode == 0, completed.stderr
    calls = stub.calls()
    # The flag is tried first, and the user site of the runtime user second.
    assert any("--break-system-packages" in call for call in calls)
    assert any("--user" in call for call in calls)
    assert calls.index(next(c for c in calls if "--break-system-packages" in c)) < calls.index(
        next(c for c in calls if "--user" in c)
    )


def test_nothing_is_installed_when_the_dependency_is_already_importable(
    tmp_path, stub, installer_functions
):
    """The installer is idempotent: a dependency that is there is left alone."""
    stub.marker.write_text("", encoding="utf-8")
    stub.build()
    completed = _install_dependency(tmp_path, stub, installer_functions)

    assert completed.returncode == 0, completed.stderr
    assert stub.install_calls() == []
    assert "already importable by the runtime user" in completed.stdout


def test_a_dependency_that_cannot_be_installed_fails_the_installation(
    tmp_path, stub, installer_functions
):
    """The installer does not go on without a usable dependency."""
    stub.dnf_status = "1"
    stub.pip_allowed = ""
    stub.build()
    completed = _install_dependency(tmp_path, stub, installer_functions)

    assert completed.returncode != 0
    assert "PyYAML" in completed.stderr
    assert "import yaml" in completed.stderr or "not importable" in completed.stderr


def test_the_dependency_is_checked_as_the_runtime_user(tmp_path, stub, installer_functions):
    """The check runs as the runtime user, with the python3 of the runtime."""
    stub.build()
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'RUNTIME_PATH="$3"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'DRY_RUN=0\n'
        "runtime_can_import_yaml python3\n"
    )

    completed = _run_bash(script, str(functions), str(app_dir), str(stub.bin), env=stub.env())

    assert completed.returncode != 0
    # The dependency is not installed yet, so the runtime user cannot import it.
    assert stub.install_calls() == []


def test_the_check_is_the_command_the_runtime_uses(tmp_path, stub, installer_functions):
    """The check is the `sudo -u <runtime user> python3 -c 'import yaml'`."""
    stub.build()
    functions = tmp_path / "installer-functions.sh"
    functions.write_text(installer_functions, encoding="utf-8")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    script = (
        "set -eu\n"
        '. "$1"\n'
        'APP_DIR="$2"\n'
        'RUNTIME_PATH="$3"\n'
        'VMCTL_USER="vmctl-runner"\n'
        'DRY_RUN=0\n'
        "runtime_can_import_yaml python3\n"
    )

    _run_bash(script, str(functions), str(app_dir), str(stub.bin), env=stub.env())

    assert "sudo -u vmctl-runner python3 -c import yaml" in stub.calls()


def test_the_interpreter_is_asked_from_the_runtime_user(tmp_path, stub, installer_functions):
    """The interpreter is the one the runtime user resolves."""
    stub.build()
    app_dir = _program(tmp_path).parent.parent

    completed = _run_select(tmp_path, stub, installer_functions, app_dir)

    assert completed.returncode == 0, completed.stderr
    assert any(
        call.startswith("sudo -u vmctl-runner python3 -c import sys; print(sys.executable)")
        for call in stub.calls()
    ), stub.calls()


# ---------------------------------------------------------------------------
# The declaration and the CI matrix.
# ---------------------------------------------------------------------------


def test_the_readme_declares_the_runtime_minimum_without_a_version_badge():
    """The README states the minimum as a requirement, not a feature badge."""
    text = README.read_text(encoding="utf-8")
    assert "Python 3.15 or newer" in text
    assert "Python-3.15%2B" not in text
    assert "Python 3.8+" not in text


def test_the_ci_matrix_covers_the_supported_range():
    """The workflow runs the suite on the whole supported range."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    versions = workflow["jobs"]["pytest"]["strategy"]["matrix"]["python-version"]
    assert "3.15" in versions
    assert "3.15.2" in versions
    # The matrix is a range and not a single entry.
    assert len(versions) > 1
    # The range starts at the declared baseline: an interpreter that the
    # program refuses is not part of the matrix.
    assert min(versions, key=lambda v: [int(p) for p in v.split(".")]) == "3.15"


def test_the_obsolete_comment_of_the_matrix_is_gone():
    """The comment that announced a later widening is obsolete."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "widen to the supported Python range later" not in text
