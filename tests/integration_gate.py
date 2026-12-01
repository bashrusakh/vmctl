"""Opt-in gate for tests that need a live ESXi host.

Integration-marked tests are skipped during a normal run and only execute when
the operator explicitly opts in, either with `VMCTL_RUN_INTEGRATION=1` or with
`pytest -m integration`.
"""
import os

import pytest

MARKER_NAME = "integration"
ENV_VAR = "VMCTL_RUN_INTEGRATION"
SKIP_REASON = (
    f"{MARKER_NAME} test needs a live ESXi host; "
    f"set {ENV_VAR}=1 (or pass -m {MARKER_NAME}) to enable it"
)


def integration_enabled(config=None):
    """True when integration tests may run."""
    if os.environ.get(ENV_VAR, "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    if config is not None:
        markexpr = getattr(getattr(config, "option", None), "markexpr", "") or ""
        if MARKER_NAME in markexpr:
            return True
    return False


def apply_integration_gate(config, items):
    """Skip every integration-marked item unless integration tests are enabled."""
    if integration_enabled(config):
        return
    skip = pytest.mark.skip(reason=SKIP_REASON)
    for item in items:
        if MARKER_NAME in getattr(item, "keywords", ()):
            item.add_marker(skip)
