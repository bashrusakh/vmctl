"""The `integration` marker must be registered and must stay opt-in.

Integration tests need a live ESXi host, so they are skipped during a normal
run and only execute when the operator opts in explicitly.
"""
import os
import pathlib
import subprocess
import sys
import textwrap

from integration_gate import (
    ENV_VAR,
    MARKER_NAME,
    SKIP_REASON,
    apply_integration_gate,
    integration_enabled,
)

TESTS_DIR = pathlib.Path(__file__).resolve().parent


def test_integration_marker_is_registered(pytestconfig):
    markers = pytestconfig.getini("markers")
    names = [getattr(marker, "name", None) or str(marker).split(":", 1)[0] for marker in markers]

    assert any(name.strip() == MARKER_NAME for name in names)


def test_integration_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)

    assert integration_enabled() is False


def test_integration_can_be_enabled_by_environment_variable(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")

    assert integration_enabled() is True


class _FakeItem:
    def __init__(self, keywords):
        self.keywords = set(keywords)
        self.markers = []

    def add_marker(self, marker):
        self.markers.append(marker)


def test_gate_skips_integration_items_by_default(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    item = _FakeItem({MARKER_NAME})

    apply_integration_gate(None, [item])

    assert len(item.markers) == 1
    assert item.markers[0].mark.name == "skip"
    assert SKIP_REASON in item.markers[0].mark.kwargs["reason"]


def test_gate_leaves_items_alone_when_integration_is_enabled(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "1")
    item = _FakeItem({MARKER_NAME})

    apply_integration_gate(None, [item])

    assert item.markers == []


def _run_pytest_with_integration_test(tmp_path, env_value):
    """Run a nested pytest that contains one integration-marked test."""
    (tmp_path / "test_live.py").write_text(
        textwrap.dedent(
            """
            import os

            import pytest


            @pytest.mark.integration
            def test_requires_live_esxi():
                with open(os.environ["VMCTL_TEST_SENTINEL"], "w", encoding="utf-8") as handle:
                    handle.write("ran")
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    integration: needs a live ESXi host\n", encoding="utf-8"
    )
    (tmp_path / "gate_plugin.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(TESTS_DIR)!r})\n"
        "from integration_gate import apply_integration_gate\n"
        "\n"
        "\n"
        "def pytest_collection_modifyitems(config, items):\n"
        "    apply_integration_gate(config, items)\n",
        encoding="utf-8",
    )

    sentinel = tmp_path / "sentinel"
    env = dict(os.environ, PYTHONPATH=str(TESTS_DIR), VMCTL_TEST_SENTINEL=str(sentinel))
    env.pop(ENV_VAR, None)
    if env_value is not None:
        env[ENV_VAR] = env_value

    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-q",
            "-c", str(tmp_path / "pytest.ini"),
            "-p", "gate_plugin",
            str(tmp_path / "test_live.py"),
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    return result, sentinel


def test_integration_test_is_skipped_by_default(tmp_path):
    result, sentinel = _run_pytest_with_integration_test(tmp_path, None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 skipped" in result.stdout
    assert not sentinel.exists()


def test_integration_test_runs_when_explicitly_enabled(tmp_path):
    result, sentinel = _run_pytest_with_integration_test(tmp_path, "1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert sentinel.read_text(encoding="utf-8") == "ran"
