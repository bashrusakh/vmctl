#!/usr/bin/env python3
"""Render the vmctl configuration from the installer environment.

The rendering itself belongs to `bin/vmctl`. This tool used to carry a second
copy of it, and the copy had drifted away from the one the installer uses: it
did not produce the `delete` block of the configuration, so a configuration it
rendered was reported as drift and `vmctl create` refused to run. The tool
therefore delegates to `render_cfg_from_install_env()` instead of rendering
the configuration itself, so that the two cannot drift apart again.

The interface of the tool is unchanged: the installer environment is read
from the environment, and the configuration is written to the standard output
as YAML.
"""
import importlib.machinery
import importlib.util
import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "bin"

# The inputs the tool has always required. The renderer has a default for
# some of them, but a configuration rendered without them is not usable, so
# the tool keeps refusing to render one.
REQUIRED_INPUTS = (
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
)


def load_renderer():
    """Return `render_cfg_from_install_env()` of `bin/vmctl`.

    `bin/vmctl` is an extension-less script, so it is loaded from its path -
    the same way the test suite loads it.
    """
    if str(BIN_DIR) not in sys.path:
        sys.path.insert(0, str(BIN_DIR))
    loader = importlib.machinery.SourceFileLoader("vmctl_cli", str(BIN_DIR / "vmctl"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module.render_cfg_from_install_env


def main():
    ienv = dict(os.environ)
    for key in REQUIRED_INPUTS:
        # A missing input is reported the way it always was: as the key that
        # is not in the environment.
        ienv[key] = os.environ[key]

    cfg = load_renderer()(ienv)

    # The dependency is imported after the program was loaded: the version
    # check of the program runs before the dependency is needed, so that an
    # interpreter that is too old is named as the reason and not as a
    # missing module.
    import yaml

    sys.stdout.write(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))


if __name__ == "__main__":
    main()
