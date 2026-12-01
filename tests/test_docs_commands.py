"""Every command and option the documentation names has to exist.

The documentation has to match the CLI as it is now. A command that the
documentation names and the parser does not have is a command an operator
runs into an error, and an option that does not exist is a flag the tool
rejects - both are worse than a missing sentence.

The names are taken from the parser of `bin/vmctl` itself, never from a list
written by hand: a hand-written list is a second source of truth, and it
drifts away from the program exactly when the program changes. The parser is
built by the program, so the guard follows every change of the CLI.
"""
import pathlib

import pytest

from docs_scan import GLOBAL_HEADING, REPO_ROOT, invocations, markdown_files, sections
from vmctl_parser import surface

# The commands the CLI has, read from the program itself. The section check
# needs them at collection time, before the fixtures run.
CLI_COMMANDS = set(surface()[0])


def _relative_to_root(path):
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


@pytest.fixture(scope='module')
def cli_surface(vmctl):
    """The commands and options of the CLI, as `bin/vmctl` defines them."""
    return surface(vmctl)


def _documented_invocations():
    """Every documented invocation, as `(path, subcommand, options)`."""
    found = []
    for path in markdown_files():
        for sub, options in invocations(path.read_text(encoding='utf-8')):
            found.append((path, sub, options))
    return found


def _documented_sections(commands=None):
    """Every section that documents one command, as `(path, command, options)`."""
    found = []
    for path in markdown_files():
        for command, options in sections(path.read_text(encoding='utf-8'), commands):
            found.append((path, command, options))
    return found


@pytest.mark.parametrize(
    'path,sub,options',
    _documented_invocations(),
    ids=lambda value: _relative_to_root(value) if isinstance(value, pathlib.Path) else '',
)
def test_documented_command_exists(path, sub, options, cli_surface):
    """Every `vmctl <subcommand>` the documentation names is a command."""
    commands, _globals = cli_surface
    assert sub in commands, (
        f'{_relative_to_root(path)} documents "vmctl {sub}", '
        f'which is not a command of the CLI; the commands are {sorted(commands)}'
    )


@pytest.mark.parametrize(
    'path,sub,options',
    _documented_invocations(),
    ids=lambda value: _relative_to_root(value) if isinstance(value, pathlib.Path) else '',
)
def test_documented_option_exists_for_its_command(path, sub, options, cli_surface):
    """Every option an invocation names is an option of that command."""
    commands, _globals = cli_surface
    if sub not in commands:
        pytest.skip(f'{sub} is not a command of the CLI')
    unknown = sorted(options - commands[sub])
    assert not unknown, (
        f'{_relative_to_root(path)} documents {unknown} for "vmctl {sub}", '
        f'which the command does not accept; it accepts {sorted(commands[sub])}'
    )


@pytest.mark.parametrize(
    'path,command,options',
    _documented_sections(CLI_COMMANDS) or [(None, None, None)],
    ids=lambda value: _relative_to_root(value) if isinstance(value, pathlib.Path) else '',
)
def test_documented_section_option_exists_for_its_command(path, command, options, cli_surface):
    """Every option a command's section names is an option of that command."""
    if command is None:
        pytest.skip('no section of the documentation documents a command')
    commands, globals_ = cli_surface
    if command == GLOBAL_HEADING:
        # The options of the CLI itself, before the subcommand.
        known = globals_
    elif command in commands:
        known = commands[command]
    else:
        pytest.skip(f'{command} is not a command of the CLI')
    unknown = sorted(options - known)
    assert not unknown, (
        f'{_relative_to_root(path)} documents {unknown} for "vmctl {command}", '
        f'which does not accept them; it accepts {sorted(known)}'
    )

def test_the_command_check_reads_the_documentation():
    """The guard sees the documented commands, not an empty set."""
    found = _documented_invocations()
    assert found, 'no documented vmctl command was found in the documentation'
    subs = {sub for _path, sub, _options in found}
    assert 'create' in subs
    assert 'reconcile' in subs


def test_the_option_check_reads_the_documented_options():
    """The guard sees the documented options, not an empty set."""
    found = []
    for path in markdown_files():
        found.extend(invocations(path.read_text(encoding='utf-8')))
    options = {option for _sub, options in found for option in options}
    assert '--name' in options
    assert '--apply' in options


def test_the_cli_reference_documents_every_command_and_option(cli_surface):
    """The CLI reference is complete: it names every command and every option.

    The reference is the one place that has to carry the whole surface. The
    other documents may leave a command out - they are not the reference -
    but the reference that leaves one out is a reference an operator cannot
    use.
    """
    commands, globals_ = cli_surface
    reference = REPO_ROOT / 'docs' / 'cli.md'
    assert reference.exists(), 'the CLI reference is missing'
    documented = {}
    for command, options in sections(reference.read_text(encoding='utf-8'), commands):
        documented.setdefault(command, set()).update(options)

    missing_commands = sorted(set(commands) - set(documented))
    assert not missing_commands, (
        f'the CLI reference does not document {missing_commands}'
    )

    for name, options in commands.items():
        # `--help` is added by argparse to every command; the reference
        # documents the options an operator uses, not the built-in help.
        expected = options - {'--help'}
        missing = sorted(expected - documented.get(name, set()))
        assert not missing, (
            f'the CLI reference does not document {missing} for "vmctl {name}"'
        )

    expected_globals = globals_ - {'--help'}
    missing_globals = sorted(expected_globals - documented.get(GLOBAL_HEADING, set()))
    assert not missing_globals, (
        f'the CLI reference does not document {missing_globals} for the CLI itself'
    )
