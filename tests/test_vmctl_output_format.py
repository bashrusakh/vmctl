"""The output format of `preflight` and `doctor`, and the plain error lines.

issue #34 - the check commands print a compact report on a terminal and the
machine-readable JSON on a pipe. The JSON is the contract of the commands:
its schema, its values and its exit statuses do not change, so a script or
an agent that reads it keeps working.

issue #46 - an expected error is one concise line on stderr and a non-zero
exit status, without a traceback. An unexpected error still produces its
traceback, so a defect in the tool stays diagnosable.

The CLI is driven through `vmctl.main()` with the arguments of a real
invocation, so the exit status, the stdout and the stderr of a run are the
ones a shell would see. The two cases that need the semantics of a real
process - a missing configuration file and an unexpected error - run in a
process of their own.
"""
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest
import yaml

SSH_KEYGEN = shutil.which('ssh-keygen')

requires_ssh_keygen = pytest.mark.skipif(
    SSH_KEYGEN is None,
    reason='ssh-keygen is required to generate throwaway key material',
)

BIN_DIR = pathlib.Path(__file__).resolve().parent.parent / 'bin'

# The ANSI colour sequences of the report.
ANSI = re.compile(r'\033\[[0-9;]*m')

# A runner that loads `bin/vmctl` with its runtime paths redirected into a
# sandbox and calls `main()`. It is the module itself that decides how a
# failure is reported; the runner only gives it a place to run.
RUNNER = '''
import importlib.machinery
import importlib.util
import pathlib
import sys

bin_dir = pathlib.Path(sys.argv[1]).resolve()
base = pathlib.Path(sys.argv[2]).resolve()
sys.path.insert(0, str(bin_dir))

loader = importlib.machinery.SourceFileLoader('vmctl_cli', str(bin_dir / 'vmctl'))
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = module
loader.exec_module(module)

for sub in ('config', 'secrets', 'state', 'locks', 'logs'):
    (base / sub).mkdir(parents=True, exist_ok=True)
module.BASE = base
module.CFG_PATH = base / 'config' / 'vmctl.yaml'
module.INSTALL_ENV_PATH = base / 'install.env'
module.SECRETS_PATH = base / 'secrets' / 'esxi.env'
module.STATE = base / 'state'
module.LOCKS = base / 'locks'
module.AUDIT = base / 'logs' / 'audit.log'

sys.argv = ['vmctl'] + sys.argv[3:]
module.main()
'''


def plain(text):
    """The text without the ANSI colour sequences."""
    return ANSI.sub('', text)


class Stream(io.StringIO):
    """A stream that can pretend to be a terminal."""

    def __init__(self, tty=False):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


def run_cli(vmctl, monkeypatch, argv, *, tty=False):
    """Run the CLI with the given arguments.

    Returns the exit status, the stdout and the stderr of the run.
    """
    out = Stream(tty=tty)
    err = Stream(tty=False)
    monkeypatch.setattr(sys, 'stdout', out)
    monkeypatch.setattr(sys, 'stderr', err)
    monkeypatch.setattr(sys, 'argv', ['vmctl', *argv])
    status = 0
    try:
        vmctl.main()
    except SystemExit as exc:
        status = exc.code if isinstance(exc.code, int) else 1
    return status, out.getvalue(), err.getvalue()


def run_in_a_process(sandbox, argv):
    """Run the CLI in a process of its own; return status, stdout and stderr."""
    runner = pathlib.Path(sandbox) / 'runner.py'
    runner.write_text(RUNNER, encoding='utf-8')
    cp = subprocess.run(
        [sys.executable, str(runner), str(BIN_DIR), str(sandbox), *argv],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return cp.returncode, cp.stdout, cp.stderr


def fake_govc(*, version_ok=True, vm_info=''):
    """A govc that answers the read-only probes the check commands make.

    The fake honours `check` the way `subprocess.run` does, so a failing
    probe raises the error the real govc raises.
    """
    def run(env, args, check=True):
        if args and args[0] == 'vm.info':
            cp = subprocess.CompletedProcess(args, 0, vm_info, '')
        elif version_ok:
            cp = subprocess.CompletedProcess(args, 0, 'vSphere 8.0.0', '')
        else:
            cp = subprocess.CompletedProcess(args, 1, '', 'govc failed')
        if check and cp.returncode != 0:
            raise subprocess.CalledProcessError(cp.returncode, ['govc', *args])
        return cp
    return run


def fake_helper(*, ok=True):
    """An ESXi helper that answers the read-only preflight."""
    def run(env, args, stdin=None, check=True):
        if ok:
            cp = subprocess.CompletedProcess(args, 0, b'OK', b'')
        else:
            cp = subprocess.CompletedProcess(args, 1, b'', b'helper failed')
        if check and cp.returncode != 0:
            raise subprocess.CalledProcessError(cp.returncode, ['ssh', *args])
        return cp
    return run


def install_check_seams(vmctl, monkeypatch, *, govc_ok=True, helper_ok=True, vm_info=''):
    """Replace every seam the check commands reach out to."""
    monkeypatch.setattr(vmctl, 'run_govc', fake_govc(version_ok=govc_ok, vm_info=vm_info))
    monkeypatch.setattr(vmctl, 'run_esxi_helper', fake_helper(ok=helper_ok))
    monkeypatch.setattr(vmctl, 'assert_no_install_env_drift', lambda cfg: None)


def install_create_seams(vmctl, monkeypatch, cfg):
    """Replace every seam a create reaches out to before it provisions."""
    monkeypatch.setattr(vmctl, 'load_config', lambda: cfg)
    monkeypatch.setattr(
        vmctl, 'load_env',
        lambda *a, **k: {'ESXI_HOST': 'esxi.example.test', 'ESXI_USER': 'vmctl-ssh'},
    )
    monkeypatch.setattr(vmctl, 'assert_no_install_env_drift', lambda cfg: None)
    monkeypatch.setattr(vmctl, 'helper_preflight_ok', lambda env: True)


@pytest.fixture
def check_sandbox(sandbox, cfg):
    """A sandbox with a readable configuration and readable secrets."""
    (sandbox / 'config' / 'vmctl.yaml').write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding='utf-8')
    (sandbox / 'secrets' / 'esxi.env').write_text(
        'ESXI_HOST=esxi.example.test\nESXI_USER=vmctl-ssh\n', encoding='utf-8')
    return sandbox


@pytest.fixture
def create_cfg(cfg):
    """A configuration a create can be resolved against.

    The template carries the resources it defaults to and the configuration
    carries the guest user and the guest key, so a create gets as far as the
    check that is being tested.
    """
    result = dict(cfg)
    result['templates'] = dict(cfg['templates'])
    result['templates']['alma10'] = dict(cfg['templates']['alma10'])
    result['templates']['alma10']['defaults'] = {'cpu': 2, 'ram_mb': 4096, 'disk_gb': 40}
    result['defaults'] = {
        'user': 'vmctl',
        'ssh_key_file': '/nonexistent/guest_ssh_key.pub',
    }
    return result


def mismatched_keypair(directory):
    """A public key whose matching private half derives a different key."""
    first = pathlib.Path(directory) / 'first'
    second = pathlib.Path(directory) / 'second'
    for path in (first, second):
        subprocess.run(
            [SSH_KEYGEN, '-q', '-t', 'ed25519', '-N', '', '-C', 'vmctl-test@example',
             '-f', str(path)],
            check=True,
            capture_output=True,
        )
    public = pathlib.Path(directory) / 'guest_key.pub'
    private = pathlib.Path(directory) / 'guest_key'
    public.write_text(
        pathlib.Path(str(first) + '.pub').read_text(encoding='utf-8'), encoding='utf-8')
    private.write_bytes(second.read_bytes())
    os.chmod(private, 0o600)
    return public, private


def assert_one_error_line(status, out, err, expected):
    """The run failed with one concise line on stderr and without a traceback.

    The stdout of the run stays empty: the error is on stderr, so it stays
    recognisable next to a report that goes to stdout.
    """
    assert status != 0
    assert out == ''
    assert 'Traceback' not in err
    lines = [line for line in err.splitlines() if line.strip()]
    assert len(lines) == 1, lines
    assert lines[0] == expected


# --- the format of the report -------------------------------------------------


def test_a_pipe_gets_the_machine_readable_output(vmctl, check_sandbox, monkeypatch):
    """A run whose output is not a terminal keeps the JSON."""
    install_check_seams(vmctl, monkeypatch)

    status, out, err = run_cli(vmctl, monkeypatch, ['preflight'])

    assert status == 0
    assert err == ''
    payload = json.loads(out)
    assert set(payload) == {'ok', 'checks'}


def test_a_terminal_gets_the_report(vmctl, check_sandbox, monkeypatch):
    """A run whose output is a terminal gets the compact report."""
    install_check_seams(vmctl, monkeypatch)

    status, out, err = run_cli(vmctl, monkeypatch, ['preflight'], tty=True)

    assert status == 0
    assert err == ''
    report = plain(out)
    assert report.startswith('vmctl preflight: ')
    assert 'PASSED' in report
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


def test_the_report_names_the_result_and_groups_the_checks(vmctl, check_sandbox, monkeypatch):
    """The report opens with the overall result and groups the checks."""
    install_check_seams(vmctl, monkeypatch, govc_ok=False)

    status, out, err = run_cli(vmctl, monkeypatch, ['preflight'], tty=True)

    assert status == 2
    report = plain(out)
    assert report.startswith('vmctl preflight: FAIL')
    # The result is on the first line, the counts are on the second.
    assert report.splitlines()[1].strip().startswith('1 failed')
    # The groups name their class and hold their checks.
    assert 'FAILED (1)' in report
    assert '  x  govc_version' in report
    assert 'SKIPPED (1)' in report
    assert '  -  govc_runtime_checks_skipped' in report
    assert 'PASSED' in report
    assert '  +  config_readable' in report


def test_the_report_keeps_the_details_of_a_check(vmctl, check_sandbox, monkeypatch):
    """A long detail is kept, under the name of its check."""
    install_check_seams(vmctl, monkeypatch, govc_ok=False)

    _, out, _ = run_cli(vmctl, monkeypatch, ['preflight'], tty=True)

    report = plain(out)
    assert 'returned non-zero exit status 1' in report
    # The detail is on its own line, under the name of the check.
    lines = report.splitlines()
    index = lines.index('  x  govc_version')
    assert 'returned non-zero exit status 1' in lines[index + 1]


def test_the_four_classes_of_a_check_are_distinguishable(vmctl):
    """Passed, failed, skipped and advisory are four apart, with or without colour."""
    payload = {
        'ok': False,
        'checks': [
            {'name': 'a_passed_check', 'ok': True, 'details': 'fine'},
            {'name': 'a_failed_check', 'ok': False, 'details': 'broken'},
            {
                'name': 'govc_runtime_checks_skipped',
                'ok': True,
                'details': 'SKIP/ADVISORY: govc version check failed',
            },
            {
                'name': 'cloudinit_vmware_datasource_hint',
                'ok': True,
                'details': 'WARNING: a finding',
            },
        ],
    }

    report = vmctl._render_check_report('doctor', payload, vmctl._Palette(False))

    assert 'FAILED (1)' in report
    assert 'ADVISORY (1)' in report
    assert 'SKIPPED (1)' in report
    assert 'PASSED (1)' in report
    # Every class has its own marker, so the classes stay apart without colour.
    assert '  x  a_failed_check' in report
    assert '  !  cloudinit_vmware_datasource_hint' in report
    assert '  -  govc_runtime_checks_skipped' in report
    assert '  +  a_passed_check' in report


# --- the advisory check is not a failure ---------------------------------------


def test_the_advisory_check_does_not_fail_the_result(vmctl, check_sandbox, monkeypatch):
    """A finding in an advisory check is reported, but it is not a failure."""
    active = check_sandbox / 'state' / 'active'
    active.mkdir(parents=True, exist_ok=True)
    (active / 'vm1.json').write_text(
        json.dumps({'vm_name': 'vm1', 'ip': '10.0.0.5'}), encoding='utf-8')
    install_check_seams(vmctl, monkeypatch, vm_info='guestinfo.vmctl.managed = 1\n')

    status, out, err = run_cli(vmctl, monkeypatch, ['doctor'], tty=True)

    assert status == 0
    report = plain(out)
    assert report.startswith('vmctl doctor: OK')
    assert 'ADVISORY (1)' in report
    assert '  !  cloudinit_vmware_datasource_hint' in report
    assert 'WARNING' in report
    assert 'FAILED' not in report


def test_a_failed_strict_check_fails_the_result(vmctl, check_sandbox, monkeypatch):
    """A failed strict check is a failure of the command."""
    install_check_seams(vmctl, monkeypatch, govc_ok=False)

    status, out, err = run_cli(vmctl, monkeypatch, ['doctor'], tty=True)

    assert status == 2
    report = plain(out)
    assert report.startswith('vmctl doctor: FAIL')
    assert 'FAILED (1)' in report
    assert '  x  govc_version' in report


def test_a_skipped_check_is_reported_as_skipped(vmctl, check_sandbox, monkeypatch):
    """A check that could not run is reported as skipped, not as passed."""
    install_check_seams(vmctl, monkeypatch, govc_ok=False)

    status, out, err = run_cli(vmctl, monkeypatch, ['preflight'], tty=True)

    assert status == 2
    report = plain(out)
    assert 'SKIPPED (1)' in report
    assert '  -  govc_runtime_checks_skipped' in report


def test_the_break_glass_warning_is_advisory_too(vmctl, check_sandbox, monkeypatch, cfg):
    """The warning of the direct mode is advisory, like the cloud-init hint."""
    cfg['security'] = {'allow_direct_esxi': True}
    (check_sandbox / 'config' / 'vmctl.yaml').write_text(
        yaml.safe_dump(cfg, sort_keys=False), encoding='utf-8')
    install_check_seams(vmctl, monkeypatch)

    status, out, err = run_cli(
        vmctl, monkeypatch, ['--allow-direct-esxi', 'doctor'], tty=True)

    assert status == 0
    report = plain(out)
    assert report.startswith('vmctl doctor: OK')
    # The break-glass warning and the cloud-init hint are the two advisories.
    assert 'ADVISORY (2)' in report
    assert '  !  direct_mode_break_glass_warning' in report
    assert '  !  cloudinit_vmware_datasource_hint' in report
    assert 'FAILED' not in report


# --- the colour ----------------------------------------------------------------


def test_the_colour_is_only_used_on_a_terminal(vmctl, check_sandbox, monkeypatch):
    """A report that is piped or captured stays free of escape sequences."""
    install_check_seams(vmctl, monkeypatch)

    _, on_a_terminal, _ = run_cli(vmctl, monkeypatch, ['preflight'], tty=True)
    _, on_a_pipe, _ = run_cli(vmctl, monkeypatch, ['preflight'], tty=False)

    assert '\033[' in on_a_terminal
    assert '\033[' not in on_a_pipe


def test_no_color_switches_the_colour_off(vmctl, check_sandbox, monkeypatch):
    """The conventional NO_COLOR environment variable switches the colour off."""
    monkeypatch.setenv('NO_COLOR', '1')
    install_check_seams(vmctl, monkeypatch)

    _, out, _ = run_cli(vmctl, monkeypatch, ['preflight'], tty=True)

    assert '\033[' not in out


def test_the_no_color_flag_switches_the_colour_off(vmctl, check_sandbox, monkeypatch):
    """The --no-color flag switches the colour off, even on a terminal."""
    install_check_seams(vmctl, monkeypatch)

    _, out, _ = run_cli(vmctl, monkeypatch, ['preflight', '--no-color'], tty=True)

    assert '\033[' not in out
    assert plain(out).startswith('vmctl preflight: ')


# --- the machine-readable mode ------------------------------------------------


def test_the_machine_readable_mode_carries_the_keys_it_always_carried(
    vmctl, check_sandbox, monkeypatch,
):
    """The schema and the values of the JSON are the ones the command always had."""
    install_check_seams(vmctl, monkeypatch)

    status, out, err = run_cli(vmctl, monkeypatch, ['doctor', '--format', 'json'], tty=True)

    assert status == 0
    payload = json.loads(out)
    assert list(payload) == ['ok', 'checks']
    assert payload['ok'] is True
    assert payload['checks'] == [
        {'name': 'config_readable', 'ok': True, 'details': str(check_sandbox / 'config' / 'vmctl.yaml')},
        {'name': 'secrets_readable', 'ok': True, 'details': str(check_sandbox / 'secrets' / 'esxi.env')},
        {'name': 'env:ESXI_HOST', 'ok': True, 'details': 'esxi.example.test'},
        {'name': 'env:ESXI_USER', 'ok': True, 'details': 'vmctl-ssh'},
        {'name': 'direct_mode_effective', 'ok': True, 'details': 'False (source=default-deny)'},
        {'name': 'config_drift_install_env', 'ok': True, 'details': 'in sync'},
        {'name': 'govc_version', 'ok': True, 'details': 'ok'},
        {'name': 'helper_preflight_strict', 'ok': True, 'details': "rc=0 out='OK' err=''"},
        {
            'name': 'cloudinit_vmware_datasource_hint',
            'ok': True,
            'details': 'no cloud-init VMware datasource warning signals detected',
        },
    ]
    for check in payload['checks']:
        assert list(check) == ['name', 'ok', 'details']


def test_the_format_flag_forces_the_json_on_a_terminal(vmctl, check_sandbox, monkeypatch):
    """--format json reaches the machine-readable output from a terminal."""
    install_check_seams(vmctl, monkeypatch)

    status, out, err = run_cli(vmctl, monkeypatch, ['preflight', '--format', 'json'], tty=True)

    assert status == 0
    assert json.loads(out)['ok'] is True


def test_the_format_flag_forces_the_report_on_a_pipe(vmctl, check_sandbox, monkeypatch):
    """--format text reaches the report from a pipe."""
    install_check_seams(vmctl, monkeypatch)

    status, out, err = run_cli(vmctl, monkeypatch, ['preflight', '--format', 'text'], tty=False)

    assert status == 0
    assert plain(out).startswith('vmctl preflight: ')
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


def test_the_exit_status_does_not_depend_on_the_format(vmctl, check_sandbox, monkeypatch):
    """The exit status of a failed check is the same in both formats."""
    install_check_seams(vmctl, monkeypatch, govc_ok=False)

    for command in ('preflight', 'doctor'):
        text_status, _, _ = run_cli(
            vmctl, monkeypatch, [command, '--format', 'text'], tty=False)
        json_status, _, _ = run_cli(
            vmctl, monkeypatch, [command, '--format', 'json'], tty=False)

        assert text_status == json_status == 2, command


def test_a_successful_check_command_exits_zero(vmctl, check_sandbox, monkeypatch):
    """A run whose checks pass exits zero."""
    install_check_seams(vmctl, monkeypatch)

    for command in ('preflight', 'doctor'):
        status, out, err = run_cli(vmctl, monkeypatch, [command, '--format', 'json'])
        assert status == 0, command
        assert json.loads(out)['ok'] is True, command


# --- the expected errors are plain messages ------------------------------------


def test_an_invalid_vm_name_is_one_plain_line(vmctl, check_sandbox, monkeypatch):
    """A refused input is reported as one line, without a traceback."""
    status, out, err = run_cli(vmctl, monkeypatch, ['status', 'not a name'])

    assert_one_error_line(status, out, err, 'vmctl: invalid vm name')


def test_an_unknown_template_is_one_plain_line(vmctl, check_sandbox, monkeypatch, create_cfg):
    """A template that does not exist is reported as one line."""
    install_create_seams(vmctl, monkeypatch, create_cfg)

    status, out, err = run_cli(
        vmctl, monkeypatch, ['create', '--name', 'vm1', '--template', 'nosuch'])

    assert_one_error_line(status, out, err, 'vmctl: template not found: nosuch')


def test_a_non_positive_resource_is_one_plain_line(vmctl, check_sandbox, monkeypatch, create_cfg):
    """A resource that is not positive is reported as one line."""
    install_create_seams(vmctl, monkeypatch, create_cfg)

    status, out, err = run_cli(
        vmctl, monkeypatch, ['create', '--name', 'vm1', '--template', 'alma10', '--cpu', '0'])

    assert_one_error_line(status, out, err, 'vmctl: cpu must be positive')


@requires_ssh_keygen
def test_a_mismatched_ssh_keypair_is_one_plain_line(
    vmctl, check_sandbox, monkeypatch, create_cfg, tmp_path,
):
    """A keypair whose halves do not match is reported as one line."""
    public, private = mismatched_keypair(tmp_path)
    install_create_seams(vmctl, monkeypatch, create_cfg)

    status, out, err = run_cli(
        vmctl, monkeypatch,
        ['create', '--name', 'vm1', '--template', 'alma10', '--ssh-key-file', str(public)])

    assert_one_error_line(
        status, out, err,
        f'vmctl: ssh key pair mismatch: {public} does not match its private key '
        f'{private}; the private key must derive the same public key',
    )


def test_a_missing_configuration_file_is_one_plain_line(vmctl, sandbox, monkeypatch):
    """A configuration that is not there is reported as one line, in its own process."""
    status, out, err = run_in_a_process(sandbox, ['preflight'])

    assert_one_error_line(
        status, out, err, f'vmctl: config not found: {sandbox / "config" / "vmctl.yaml"}')


def test_a_broken_configuration_file_is_one_plain_line(vmctl, sandbox, monkeypatch):
    """A configuration that cannot be parsed is one line, even when it says why in several."""
    (sandbox / 'config' / 'vmctl.yaml').write_text(
        'esxi:\n  host: "unterminated\n', encoding='utf-8')

    status, out, err = run_in_a_process(sandbox, ['preflight'])

    assert status != 0
    assert out == ''
    assert 'Traceback' not in err
    lines = [line for line in err.splitlines() if line.strip()]
    assert len(lines) == 1, lines
    assert lines[0].startswith('vmctl: config is not valid YAML: ')


# --- an unexpected error is still a traceback ----------------------------------


def test_an_unexpected_error_still_produces_a_traceback(vmctl, sandbox):
    """A defect in the tool stays diagnosable: its traceback is not hidden.

    A configuration whose `security` block is not a mapping is a shape the
    module does not handle deliberately, so it raises an error that is not a
    ValueError and not a RuntimeError. Such an error must not be swallowed
    into a one-line message: the traceback is what makes it diagnosable.
    """
    (sandbox / 'config' / 'vmctl.yaml').write_text(
        yaml.safe_dump({'esxi': {}, 'security': 'broken'}), encoding='utf-8')
    (sandbox / 'secrets' / 'esxi.env').write_text(
        'ESXI_HOST=esxi.example.test\nESXI_USER=vmctl-ssh\n', encoding='utf-8')

    status, out, err = run_in_a_process(sandbox, ['preflight'])

    assert status != 0
    assert 'Traceback (most recent call last)' in err
    assert 'AttributeError' in err
