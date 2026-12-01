"""The `preflight` command of the ESXi helper changes nothing on the host.

`preflight` is a health check: it reports whether the host can serve the
helper commands. Every command of the client runs it before it does its own
work, so a health check that writes to the datastore changes the host even
when the command that follows it is refused - a create with an invalid
guest keypair, for example, must not leave anything behind on ESXi.

The tombstone area (`_deleted`) is the one thing the preflight used to
create. The `soft-delete` command needs it and creates it itself, with a
plain `mkdir` that never follows a symbolic link, so the health check does
not have to.

The generated helper is run against a sandboxed datastore root, exactly as
the helper-path suite does it: the command bodies that run in the sandbox
are the text that is deployed to the ESXi host.
"""
import pytest

# The fixtures and the parametrization hook of the helper-path suite are
# reused: the generated helper and the sandboxed datastore root are the same
# ones that suite drives.
from test_esxi_helper_paths import (  # noqa: F401  (fixtures and hooks)
    pytest_generate_tests,
    stub_host,
)


def _deleted_dirs(host):
    """The tombstone areas of the sandboxed datastore root."""
    return sorted(path for path in host.fs_root.glob("*/_deleted"))


def test_the_preflight_creates_nothing_on_the_datastore(stub_host):
    """A health check must not write to the datastore."""
    result = stub_host.run("preflight")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK"
    # The tombstone area is not created by the preflight.
    assert _deleted_dirs(stub_host) == []
    # The datastore root itself is untouched.
    assert sorted(path.name for path in stub_host.fs_root.iterdir()) == [
        "datastore1",
        "datastore2",
    ]


def test_the_preflight_leaves_an_existing_tombstone_area_alone(stub_host):
    """An existing tombstone area is a legitimate state and stays as it is."""
    deleted = stub_host.fs_root / "datastore1" / "_deleted"
    deleted.mkdir()

    result = stub_host.run("preflight")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "OK"
    assert deleted.is_dir()
    assert list(deleted.iterdir()) == []


def test_the_soft_delete_creates_the_tombstone_area_it_needs(stub_host):
    """The command that needs the tombstone area creates it itself."""
    vm_dir = stub_host.write_vm(vm="vm1")

    result = stub_host.run("soft-delete datastore1 vm1 vm1-20260101-000000")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "status=moved"
    assert not vm_dir.exists()
    assert stub_host.tombstone().is_dir()


def test_the_preflight_does_not_create_the_tombstone_area_of_a_second_datastore(
    stub_host,
):
    """The preflight walks every datastore of the allowlist and writes to none."""
    result = stub_host.run("preflight")

    assert result.returncode == 0, result.stderr
    assert _deleted_dirs(stub_host) == []
    for datastore in ("datastore1", "datastore2"):
        assert not (stub_host.fs_root / datastore / "_deleted").exists()


def test_the_preflight_still_refuses_a_symlinked_tombstone_area(stub_host):
    """A link at `_deleted` is refused, and nothing is created through it."""
    outside = stub_host.sandbox / "outside"
    outside.mkdir()
    (stub_host.fs_root / "datastore1" / "_deleted").symlink_to(outside)

    result = stub_host.run("preflight")

    assert result.returncode != 0
    assert result.stdout.strip() == ""
    assert "deleted dir is not a real directory" in result.stderr
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("datastore", ["datastore1", "datastore2"])
def test_the_preflight_answers_ok_for_every_allowed_datastore(stub_host, datastore):
    """The output format does not change: exactly one `OK` line, exit 0."""
    result = stub_host.run("preflight")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "OK\n"
    assert not (stub_host.fs_root / datastore / "_deleted").exists()
