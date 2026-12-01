"""The command surface of `bin/vmctl`, derived from the program itself.

The documentation guard has to know which subcommands the CLI has and which
options each of them accepts. That knowledge lives in exactly one place: the
`argparse` setup of `bin/vmctl`. This module builds that parser by running the
program's own parser construction and capturing the result, so a guard can
never drift away from the CLI the way a hand-written list would.

The parser is captured by intercepting `parse_args()`: it is the first call
the program makes on the parser it built, so the capture yields the fully
built parser - with every subparser and every option of it - without running
a single command and without touching a configuration file, a secret or a
datastore.
"""
import argparse
import importlib.machinery
import importlib.util
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VMCTL_PATH = REPO_ROOT / 'bin' / 'vmctl'


class _ParserCaptured(Exception):
    """Raised to stop the program right after it built its parser."""


def load_vmctl():
    """Import `bin/vmctl` as a module.

    The program is an extension-less script that imports `legacy_direct_esxi`
    from its own directory, so that directory has to be importable first. The
    module is loaded under a name of its own, the way the test suite loads
    it everywhere else.
    """
    if 'vmctl_cli' in sys.modules:
        return sys.modules['vmctl_cli']
    bin_dir = str(VMCTL_PATH.parent)
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    loader = importlib.machinery.SourceFileLoader('vmctl_cli', str(VMCTL_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def build_parser(vmctl=None):
    """Return the `argparse.ArgumentParser` of `bin/vmctl`.

    `vmctl` is the imported program (the test suite loads `bin/vmctl` the same
    way it does everywhere else). It is loaded here when the caller does not
    pass it.
    """
    if vmctl is None:
        vmctl = load_vmctl()
    captured = {}

    def capture(parser_self, *args, **kwargs):
        captured["parser"] = parser_self
        raise _ParserCaptured()

    original = argparse.ArgumentParser.parse_args
    argparse.ArgumentParser.parse_args = capture
    try:
        vmctl._run()
    except _ParserCaptured:
        pass
    finally:
        argparse.ArgumentParser.parse_args = original

    parser = captured.get("parser")
    if parser is None:
        raise RuntimeError("bin/vmctl did not build a parser")
    return parser


def _subparsers_action(parser):
    """The action of `parser` that holds the subparsers."""
    for action in parser._actions:
        # The subparsers action is the only one that maps a name to a parser.
        mapping = getattr(action, "_name_parser_map", None)
        if isinstance(mapping, dict):
            return action
    raise RuntimeError("bin/vmctl has no subcommands")


def subcommands(parser):
    """Map every subcommand name of the CLI to its parser."""
    action = _subparsers_action(parser)
    mapping = getattr(action, "_name_parser_map", None)
    if not isinstance(mapping, dict):
        mapping = getattr(action, "choices", None)
    if not isinstance(mapping, dict):
        raise RuntimeError("the subcommands of bin/vmctl cannot be read")
    return dict(mapping)


def option_strings(subparser):
    """The long option strings a subparser accepts."""
    options = set()
    for action in subparser._actions:
        for option in action.option_strings:
            if option.startswith('--'):
                options.add(option)
    return options


def global_options(parser):
    """The long option strings the top level parser accepts."""
    options = set()
    for action in parser._actions:
        for option in action.option_strings:
            if option.startswith('--'):
                options.add(option)
    return options


def surface(vmctl=None):
    """The whole documented surface: the subcommands with their options.

    Returns a `(subcommands, global_options)` pair, where `subcommands` maps
    a command name to the set of its long options.
    """
    parser = build_parser(vmctl)
    commands = {
        name: option_strings(subparser)
        for name, subparser in subcommands(parser).items()
    }
    return commands, global_options(parser)
