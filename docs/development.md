# Developing vmctl

The repository of `vmctl`, the dependencies, the tests and the release.

## The repository

```text
bin/vmctl                    the program: the CLI, the state model, the ESXi helper calls
bin/legacy_direct_esxi.py   the break-glass direct backend
config/vmctl.yaml            an example of the configuration
docs/                        the documentation and the engineering records
install.env.example          the annotated template of the installer environment
scripts/install-full-stack.sh  the full-stack installer
scripts/bootstrap-esxi-side.sh  the ESXi-side bootstrap: the forced-command helper
scripts/lib/load-env.sh      the shared shell helpers of the scripts
skills/devops/vmctl-ops/     the operator skill for an agent
tests/                       the test suite
tools/render_vmctl_config.py renders the configuration from the installer environment
```

`bin/vmctl` is one file. It holds the CLI, the state model, the calls to
the ESXi helper and the checks of `preflight` and `doctor`. The installer
and the bootstrap are POSIX shell scripts; `scripts/lib/load-env.sh` holds
the helpers they share.

## The dependencies

| Dependency | Where | Why |
| --- | --- | --- |
| Python 3.15+ | runtime, development | The baseline the program declares: the latest stable release of Python. The test suite imports the program, so it needs the same interpreter. |
| PyYAML | runtime | The configuration is YAML. |
| `govc` | runtime | The vSphere CLI. The installer can install it. |
| `pytest` | development | The test suite. |
| `bash`, `ssh-keygen` | development | The installer tests exercise the shell functions and generate throwaway key material. |

The test dependencies are pinned in `requirements-dev.txt`:

```bash
python3 -m pip install -r requirements-dev.txt
```

The runtime dependency of the program is PyYAML only, and it is not pinned:
the interpreter of the runtime user decides which build of it is used.

## The tests

The suite is pytest-based, lives in `tests/` and needs no ESXi host, no
credentials and no network access:

```bash
python3 -m pytest
```

The ESXi helper runs under `/bin/sh` on the host, where `/bin/sh` is
busybox ash. The conformance tests are therefore run a second time with a
POSIX-only shell:

```bash
VMCTL_HELPER_SHELL=busybox python3 -m pytest
```

The CI runs the suite on the whole supported range, from 3.15 to 3.15.2, and
it runs it a second time under busybox ash, the shell the ESXi helper runs
under on the host.

Tests that need a live ESXi host are marked `integration` and are skipped by
default. Opt in explicitly with:

```bash
VMCTL_RUN_INTEGRATION=1 python3 -m pytest -m integration
```

### The documentation guards

Two of the tests read the documentation of the repository and check it
against the code:

| Test | What it checks |
| --- | --- |
| `tests/test_docs_links.py` | Every relative link of every Markdown file resolves to a file and a heading that exist. |
| `tests/test_docs_commands.py` | Every `vmctl <subcommand>` the documentation names is a command of the CLI, and every option it names is an option of that command. |

The names of the commands and the options are taken from the parser of
`bin/vmctl` itself, through `tests/vmctl_parser.py`. The parser is built
by running the program's own parser construction and capturing the result,
so the guard follows every change of the CLI. A hand-written list of the
commands would be a second source of truth, and it would drift away from
the program exactly when the program changes.

## The contribution workflow

The branch model, the commit convention, the pull request and the triage
labels are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## The release

A release is a tag and a GitHub release with real notes:

```bash
git tag -a v<version> -m "vmctl <version>"
git push origin v<version>
gh release create v<version> --title "vmctl <version>" --notes-file CHANGELOG.md
```

The notes are the entries of the [changelog](../CHANGELOG.md) of that
version. Use the commits, the merged pull requests, the linked issues and
the final code changes — never an invented entry. A release whose body is
empty or is a copy of the changelog without a review is unfinished.

The release notes have to name the user-visible changes, the breaking
changes, the migrations, the compatibility changes, the security changes and
the changes of the default or the data format, when there are any.
