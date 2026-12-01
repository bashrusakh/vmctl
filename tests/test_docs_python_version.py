"""The Python version the documentation names has to be the one the project has.

The project supports one range of Python: the minimum the program declares and
the newest release the CI runs on. A version that is written by hand in a
document is a second source of truth: it drifts away from the program the
moment the program changes, and nothing notices until a developer installs an
interpreter the tool refuses. So the expected range is derived here from the
two places that own it - the `MIN_PYTHON_VERSION` constant of `bin/vmctl`,
which is the same constant the installer reads, and the matrix of the CI
workflow - and every version the documents claim is compared with it.

The documents that are checked are named below, one by one:

- `AGENTS.md`
- `CONTRIBUTING.md`
- `README.md`
- `requirements-dev.txt`
- `docs/development.md`
- `docs/installation.md`
- `docs/troubleshooting.md`

A document is checked because it states the supported Python version; a
document that states no version cannot drift. `CHANGELOG.md` is deliberately
not among them: a changelog records the versions of the past, so an entry
that describes an earlier release names the range of that release on purpose.
"""
import ast
import pathlib
import re

import pytest
import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PROGRAM = REPO_ROOT / "bin" / "vmctl"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "tests.yml"

# The documents that state the supported Python version.
DOCUMENTS = (
    REPO_ROOT / "AGENTS.md",
    REPO_ROOT / "CONTRIBUTING.md",
    REPO_ROOT / "README.md",
    REPO_ROOT / "requirements-dev.txt",
    REPO_ROOT / "docs" / "development.md",
    REPO_ROOT / "docs" / "installation.md",
    REPO_ROOT / "docs" / "troubleshooting.md",
)

# A version, as `major.minor` or `major.minor.patch`.
VERSION = r"\d+\.\d+(?:\.\d+)?"

# A version that is a lower bound: "Python 3.15+", "Python 3.15 or newer", and
# the badge of the README, whose `+` is a `%2B` in the URL.
MINIMUM_RE = re.compile(rf"(?P<version>{VERSION})\s*(?:\+|%2B\b|or newer)")

# A range of versions: "from 3.15 to 3.15.2".
RANGE_RE = re.compile(rf"(?P<low>{VERSION})\s+to\s+(?P<high>{VERSION})")

# The width of the context a claim is read in. A claim is about Python when
# the name of the language is in that context, and it is not about the ESXi
# version when the name of the platform is nearer to it.
CONTEXT_WIDTH = 60

# The end of a sentence. The period of a version number is not the end of a
# sentence: it is followed by a digit, not by a space.
SENTENCE_END_RE = re.compile(r"[.!?:](?=\s|$)")


def _normalize(text: str) -> str:
    """The text of a document as one line.

    The comment and heading markers are dropped and the line breaks become
    spaces, so that a claim that is wrapped in the source is one claim here.
    """
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            stripped = stripped.lstrip("#").lstrip()
        lines.append(stripped)
    return " ".join(" ".join(lines).split())


def _context(text: str, start: int) -> str:
    """The text before a claim, back to the end of its sentence.

    A claim is read in the sentence it is in, so that the version of another
    product in the same document is not read as the version of Python.
    """
    before = text[:start]
    ends = [match.end() for match in SENTENCE_END_RE.finditer(before)]
    if ends:
        before = before[ends[-1]:]
    return before[-CONTEXT_WIDTH:]


def _is_python_claim(context: str) -> bool:
    """Whether a claim in this context is about the Python version.

    The name of the language has to be in the context, and the name of the
    platform has to be further away than the name of the language: "ESXi 7.0
    or newer" is a claim about ESXi, and "Python 3.15+" is a claim about
    Python.
    """
    lowered = context.lower()
    language = lowered.rfind("python")
    if language == -1:
        return False
    platform = lowered.rfind("esxi")
    return platform < language


def _is_python_range(context: str) -> bool:
    """Whether a range in this context is the range of Python versions.

    A range is the range of Python when the sentence says so - it names the
    range, or it says what the range runs from - or when the name of the
    language is in it.
    """
    lowered = context.lower()
    if "range" in lowered or "from" in lowered:
        return True
    return "python" in lowered and lowered.rfind("esxi") < lowered.rfind("python")


def _program_min_version() -> str:
    """The minimum Python version the program declares.

    The constant is read with the parser of the standard library, the way the
    installer reads it, so that the program is not imported: importing it
    needs PyYAML, and it stops the interpreter that is too old.
    """
    tree = ast.parse(PROGRAM.read_text(encoding="utf-8"), filename=str(PROGRAM))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "MIN_PYTHON_VERSION":
                value = ast.literal_eval(node.value)
                return "%d.%d" % (value[0], value[1])
    raise AssertionError(f"{PROGRAM} does not declare MIN_PYTHON_VERSION")


def _program_min_version_text() -> str:
    """The minimum Python version as the program writes it in its message."""
    tree = ast.parse(PROGRAM.read_text(encoding="utf-8"), filename=str(PROGRAM))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "MIN_PYTHON_VERSION_TEXT":
                return ast.literal_eval(node.value)
    raise AssertionError(f"{PROGRAM} does not declare MIN_PYTHON_VERSION_TEXT")


def _ci_versions() -> list:
    """The Python versions the CI runs the suite on."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["pytest"]["strategy"]["matrix"]["python-version"]
    return list(matrix)


def _version_key(version: str):
    """A version as a tuple, so that the versions can be ordered."""
    return tuple(int(part) for part in version.split("."))


def _claims(path: pathlib.Path) -> list:
    """The version claims of a document, as `(kind, version)` pairs.

    A claim is a version the document names as the version of Python: the
    lower bound of the range, or the range itself.
    """
    text = _normalize(path.read_text(encoding="utf-8"))
    claims = []

    for match in MINIMUM_RE.finditer(text):
        if _is_python_claim(_context(text, match.start())):
            claims.append(("minimum", match.group("version")))

    for match in RANGE_RE.finditer(text):
        if _is_python_range(_context(text, match.start())):
            claims.append(("range", f"{match.group('low')} to {match.group('high')}"))

    return claims


@pytest.fixture(scope="module")
def minimum() -> str:
    """The minimum Python version the program declares."""
    return _program_min_version()


@pytest.fixture(scope="module")
def newest() -> str:
    """The newest Python version the CI runs the suite on."""
    return max(_ci_versions(), key=_version_key)


def test_the_program_and_its_message_name_the_same_minimum(minimum):
    """The tuple and the text of the program agree about the baseline."""
    assert _program_min_version_text() == minimum


def test_the_ci_runs_on_the_range_the_program_supports(minimum, newest):
    """The range of the CI starts at the baseline of the program.

    An interpreter that the program refuses is not part of the range the
    project supports, so the matrix cannot start below the baseline.
    """
    versions = _ci_versions()
    assert min(versions, key=_version_key) == minimum
    assert newest == max(versions, key=_version_key)


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda path: path.name)
def test_the_document_names_the_supported_version(path, minimum, newest):
    """Every version the document claims is the version the project has.

    This is the check that fails when a document names a range of its own:
    a hand-written version is a second source of truth, and it drifts.
    """
    claims = _claims(path)
    assert claims, f"{path.name} states no Python version, so the check reads nothing"

    for kind, claimed in claims:
        if kind == "minimum":
            assert claimed == minimum, (
                f"{path.name} names Python {claimed} as the minimum; the program "
                f"declares {minimum}"
            )
        else:
            assert claimed == f"{minimum} to {newest}", (
                f"{path.name} names the range {claimed}; the project supports "
                f"{minimum} to {newest}"
            )


def test_the_check_reads_both_kinds_of_claim():
    """The check sees the lower bounds and the ranges of the documents.

    Without this the check would pass if its patterns stopped matching, and
    it would guard nothing.
    """
    kinds = {kind for path in DOCUMENTS for kind, _claimed in _claims(path)}
    assert "minimum" in kinds
    assert "range" in kinds
