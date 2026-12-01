"""Shared fixtures for the vmctl test suite.

`bin/vmctl` is an extension-less script that computes every runtime path from a
hardcoded `BASE` at import time, so the module is loaded from its file path and
its path constants are redirected into a per-test sandbox. Nothing in the suite
is allowed to touch `/opt/hermes-vmctl` or the real filesystem.

The suite also runs the program, so it runs on the interpreter the program
supports. The check of the program runs here, before the program is loaded and
before the dependency of the program is imported: an interpreter that is too
old has to be reported with the message of the program, and not with the
internal error of pytest.
"""
import ast
import importlib.machinery
import importlib.util
import pathlib
import sys

import pytest

TESTS_DIR = pathlib.Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
BIN_DIR = REPO_ROOT / "bin"
VMCTL_PATH = BIN_DIR / "vmctl"

# The constants the check of the program reads, and the function that is the
# check itself.
BASELINE_CONSTANTS = ("MIN_PYTHON_VERSION", "MIN_PYTHON_VERSION_TEXT")
BASELINE_FUNCTION = "require_supported_python"


def _load_baseline_check():
    """The baseline check of the program, taken out of its source.

    The program checks the interpreter when it is loaded, and the suite loads
    the program, so the check has to run before that. The harness does not
    know the version the program supports - the program does - so the check
    is taken out of the source of the program with the parser of the standard
    library, the way the installer takes the constant out of it, and run
    here: the harness and the program cannot disagree about the version they
    support, and the message of the harness is the message of the program.

    The program itself is not imported: on an interpreter that is too old the
    import is what fails.
    """
    source = VMCTL_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(VMCTL_PATH))

    wanted = []
    declared = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = {target.id for target in node.targets if isinstance(target, ast.Name)}
            if names & set(BASELINE_CONSTANTS):
                wanted.append(node)
                declared |= names
        elif isinstance(node, ast.FunctionDef) and node.name == BASELINE_FUNCTION:
            wanted.append(node)

    if not declared >= set(BASELINE_CONSTANTS):
        raise AssertionError(f"{VMCTL_PATH} does not declare {BASELINE_CONSTANTS}")
    if not any(isinstance(node, ast.FunctionDef) and node.name == BASELINE_FUNCTION
               for node in wanted):
        raise AssertionError(f"{VMCTL_PATH} does not define {BASELINE_FUNCTION}()")

    namespace = {"sys": sys}
    exec(  # noqa: S102  (the check of the program, taken from the program)
        compile(ast.Module(body=wanted, type_ignores=[]), str(VMCTL_PATH), "exec"),
        namespace,
    )
    return namespace[BASELINE_FUNCTION]


# The check of the program, run before the program is loaded. On an
# interpreter that is too old it writes the message of the program and stops
# the run with the exit code of the program.
_load_baseline_check()()

import yaml  # noqa: E402  (after the version check: the check has to come first)

# Make the helpers in `tests/` importable from test modules and conftest alike.
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import integration_gate  # noqa: E402  (needs the sys.path entry above)


def _load_vmctl_module():
    """Import `bin/vmctl` as a module.

    The script does `from legacy_direct_esxi import run_ssh`, so `bin/` has to be
    importable before the module body runs.
    """
    if str(BIN_DIR) not in sys.path:
        sys.path.insert(0, str(BIN_DIR))
    loader = importlib.machinery.SourceFileLoader("vmctl_cli", str(VMCTL_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def pytest_collection_modifyitems(config, items):
    """Skip integration-marked tests unless they are explicitly enabled."""
    integration_gate.apply_integration_gate(config, items)


@pytest.fixture(scope="session")
def vmctl():
    """The `bin/vmctl` CLI module, imported once per session."""
    return _load_vmctl_module()


@pytest.fixture
def sandbox(tmp_path, vmctl, monkeypatch):
    """Redirect every vmctl path constant into a per-test temp directory.

    `load_env()` and `load_install_env()` resolve their default path from the
    module constant at call time, so patching the constants is enough to
    redirect the secrets and install.env files as well.
    """
    base = tmp_path / "hermes-vmctl"
    for sub in ("config", "secrets", "state", "locks", "logs"):
        (base / sub).mkdir(parents=True)

    for name, value in (
        ("BASE", base),
        ("CFG_PATH", base / "config" / "vmctl.yaml"),
        ("INSTALL_ENV_PATH", base / "install.env"),
        ("SECRETS_PATH", base / "secrets" / "esxi.env"),
        ("STATE", base / "state"),
        ("LOCKS", base / "locks"),
        ("AUDIT", base / "logs" / "audit.log"),
    ):
        monkeypatch.setattr(vmctl, name, value)
    return base


@pytest.fixture
def cfg():
    """A config dict shaped like `config/vmctl.yaml`."""
    return {
        "esxi": {
            "host": "esxi.example.test",
            "user": "vmctl-ssh",
            "ssh_port": 22,
            "default_datastore": "datastore1",
            "default_network": "VM Network",
            "vm_disk_format": "thin",
        },
        "datastores": {
            "datastore1": {
                "path": "/vmfs/volumes/datastore1",
                "deleted_dir": "_deleted",
                "templates_dir": "_templates",
            },
            "datastore2": {
                "path": "/vmfs/volumes/datastore2",
                "deleted_dir": "_deleted",
                "templates_dir": "_templates",
            },
        },
        "templates": {
            "alma10": {
                "datastore": "datastore1",
                "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
                "vmx": "template_alma10_cert.vmx",
                "disk": "template_alma10_cert.vmdk",
                # The virtual capacity of the template disk, in GiB. It is
                # the capacity the create compares a request with, and it is
                # the fallback that is used when the VMDK descriptor of the
                # template disk cannot be read.
                "disk_gb": 20,
                "guest_os": "rhel9-64",
                "allowed_datastores": ["datastore1", "datastore2"],
            },
        },
        "allowed_networks": ["VM Network"],
        "limits": {
            "max_cpu": 8,
            "max_ram_mb": 32768,
            "max_disk_gb": 300,
            "max_vms_total": 20,
            "max_vms_per_request": 1,
        },
        "protected_vms": ["hermes"],
        "security": {"allow_direct_esxi": False},
        "delete": {"deleted_dir": "_deleted"},
    }


@pytest.fixture
def sandbox_config(sandbox, cfg):
    """Write `cfg` into the sandbox and return the config file path."""
    path = sandbox / "config" / "vmctl.yaml"
    path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return path
