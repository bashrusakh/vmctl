"""The declared Python minimum, documentation and CI must agree."""
import ast
import pathlib

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAM = ROOT / "bin" / "vmctl"
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
DOCUMENTS = (
    ROOT / "README.md",
    ROOT / "docs" / "installation.md",
    ROOT / "docs" / "development.md",
    ROOT / "docs" / "troubleshooting.md",
)


def _minimum():
    tree = ast.parse(PROGRAM.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "MIN_PYTHON_VERSION":
                    major, minor = ast.literal_eval(node.value)
                    return f"{major}.{minor}"
    raise AssertionError("MIN_PYTHON_VERSION is not declared in bin/vmctl")


def test_program_and_startup_message_use_the_declared_minimum():
    minimum = _minimum()
    source = PROGRAM.read_text(encoding="utf-8")
    assert f"MIN_PYTHON_VERSION_TEXT = '{minimum}'" in source
    assert f"Python {{required}} or newer is required" in source


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda path: path.relative_to(ROOT).as_posix())
def test_operator_docs_state_the_actual_runtime_minimum(path):
    minimum = _minimum()
    text = path.read_text(encoding="utf-8")
    assert f"Python {minimum} or newer" in text or f"Python {minimum}+" in text


def test_ci_matrix_starts_at_the_declared_minimum():
    minimum = tuple(int(part) for part in _minimum().split("."))
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    versions = workflow["jobs"]["pytest"]["strategy"]["matrix"]["python-version"]
    parsed = [tuple(int(part) for part in version.split(".")) for version in versions]
    assert min(parsed) == minimum
