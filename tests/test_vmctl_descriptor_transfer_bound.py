"""The bound of the transfer of a template descriptor.

The descriptor of a VMDK is a small text file at the head of the disk file,
but the disk file of a monolithic template holds the whole disk: reading it
through an unbounded download transfers the entire virtual size of the
template disk - tens of gigabytes - on every create.

The client reads the descriptor through a BOUNDED transfer: the download is
streamed and stopped at the bound, so only the head of the file is
transferred, whatever the size of the file on the datastore is.

The tests drive the transport with a fake govc, so the bound is exercised
against a real process and a real pipe.
"""
import base64
import os
import pathlib
import stat

import pytest

GIB = 1024 ** 3
SECTORS_40GIB = 40 * GIB // 512

DESCRIPTOR_40GIB = (
    "# Disk DescriptorFile\n"
    "version=1\n"
    'createType="monolithicSparse"\n'
    f"RW {SECTORS_40GIB} SPARSE\n"
)

# The end of the stream the fake govc writes. A transfer that was not
# stopped carries it; a stopped one does not.
SENTINEL = b"END-OF-FILE"

FAKE_GOVC = '''#!/usr/bin/env python3
"""A fake govc that streams a file to its standard output.

The number of bytes it wrote is recorded in FAKE_GOVC_COUNT_FILE, so that a
test can measure how much of the file was transferred.
"""
import base64
import os
import sys

if os.environ.get("FAKE_GOVC_FAIL"):
    sys.stderr.write("fake govc: the file could not be read\\n")
    sys.exit(1)

count_file = os.environ.get("FAKE_GOVC_COUNT_FILE")
payload = os.environ.get("FAKE_GOVC_CONTENT")
if payload:
    sys.stdout.buffer.write(base64.b64decode(payload))
    sys.stdout.buffer.flush()
    if count_file:
        with open(count_file, "w") as fh:
            fh.write(str(len(base64.b64decode(payload))))
    sys.stdout.buffer.write(b"END-OF-FILE")
    sys.stdout.buffer.flush()
    sys.exit(0)

total = int(os.environ.get("FAKE_GOVC_BYTES", "1024"))
written = 0
while written < total:
    chunk = min(65536, total - written)
    sys.stdout.buffer.write(b"A" * chunk)
    sys.stdout.buffer.flush()
    written += chunk
    if count_file:
        with open(count_file, "w") as fh:
            fh.write(str(written))
sys.stdout.buffer.write(b"END-OF-FILE")
sys.stdout.buffer.flush()
'''


@pytest.fixture
def fake_govc(tmp_path):
    """A fake govc that streams a file to its standard output."""
    path = tmp_path / "fake-govc"
    path.write_text(FAKE_GOVC, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _env(fake_govc, **extra):
    """The environment the client runs the fake govc with."""
    env = {"GOVC_BIN": str(fake_govc)}
    env.update(extra)
    return env


def _transferred(count_file):
    """The number of bytes the fake govc wrote."""
    path = pathlib.Path(count_file)
    if not path.exists():
        return 0
    return int(path.read_text(encoding="utf-8") or 0)


# --- the transfer is stopped at the bound -------------------------------------


def test_a_bounded_download_stops_the_transfer_at_the_bound(vmctl, fake_govc, tmp_path):
    """Only the head of the file is transferred."""
    count_file = tmp_path / "count"
    env = _env(
        fake_govc,
        FAKE_GOVC_BYTES=str(1024 * 1024),
        FAKE_GOVC_COUNT_FILE=str(count_file),
    )

    data = vmctl._govc_datastore_download(
        env, "datastore1", "_templates/t/t.vmdk", limit=4096
    )

    # The head of the file, and nothing else: the end of the stream was
    # never transferred.
    assert len(data) == 4096
    assert SENTINEL not in data
    # The file was not transferred in full either: the fake govc was stopped
    # while it was writing it.
    assert _transferred(count_file) < 1024 * 1024


def test_a_bounded_download_of_a_small_file_reads_the_whole_file(vmctl, fake_govc):
    """A file that is smaller than the bound is read completely."""
    env = _env(fake_govc, FAKE_GOVC_BYTES="1024")

    data = vmctl._govc_datastore_download(
        env, "datastore1", "_templates/t/t.vmdk", limit=4096
    )

    assert data.endswith(SENTINEL)
    assert len(data) == 1024 + len(SENTINEL)


def test_an_unbounded_download_reads_the_whole_file(vmctl, fake_govc, tmp_path):
    """A download without a bound is not bounded."""
    count_file = tmp_path / "count"
    env = _env(
        fake_govc,
        FAKE_GOVC_BYTES=str(1024 * 1024),
        FAKE_GOVC_COUNT_FILE=str(count_file),
    )

    data = vmctl._govc_datastore_download(env, "datastore1", "_templates/t/t.vmdk")

    assert data.endswith(SENTINEL)
    assert len(data) == 1024 * 1024 + len(SENTINEL)
    assert _transferred(count_file) == 1024 * 1024


def test_a_failed_download_is_reported(vmctl, fake_govc):
    """A download that fails is an error, not an empty file."""
    env = _env(fake_govc, FAKE_GOVC_FAIL="1")

    with pytest.raises(RuntimeError) as excinfo:
        vmctl._govc_datastore_download(
            env, "datastore1", "_templates/t/t.vmdk", limit=4096
        )

    assert "datastore.download failed" in str(excinfo.value)


# --- the descriptor of a template --------------------------------------------


def _template(**overrides):
    """The template of the configuration fixture."""
    template = {
        "datastore": "datastore1",
        "path": "/vmfs/volumes/datastore1/_templates/template_alma10_cert",
        "vmx": "template_alma10_cert.vmx",
        "disk": "template_alma10_cert.vmdk",
    }
    template.update(overrides)
    return template


def test_the_capacity_of_a_template_is_read_from_the_head_of_the_disk_file(
    vmctl, fake_govc,
):
    """The capacity is read from a disk file that is as large as the disk.

    A template disk that holds its descriptor in the data file is as large
    as the whole disk. The capacity is read from its head, and the transfer
    is bounded.
    """
    env = _env(
        fake_govc,
        FAKE_GOVC_CONTENT=base64.b64encode(DESCRIPTOR_40GIB.encode("utf-8")).decode("ascii"),
    )

    min_disk_gb, min_disk_bytes, source = vmctl.template_min_disk_gb(
        env, _template(), "alma10", "datastore1"
    )

    assert min_disk_gb == 40
    assert min_disk_bytes == 40 * GIB
    assert source == "virtual capacity"


def test_the_transfer_of_a_monolithic_template_disk_is_bounded(vmctl, fake_govc, tmp_path):
    """A disk file of the size of the whole disk is not transferred in full."""
    count_file = tmp_path / "count"
    env = _env(
        fake_govc,
        FAKE_GOVC_BYTES=str(64 * 1024 * 1024),
        FAKE_GOVC_COUNT_FILE=str(count_file),
    )

    # The fake govc answers with data that is not a descriptor, so the
    # capacity cannot be read - but the transfer was bounded, and the
    # failure is reported instead of transferring 64 MiB.
    with pytest.raises(ValueError) as excinfo:
        vmctl.template_min_disk_gb(env, _template(), "alma10", "datastore1")

    assert "alma10" in str(excinfo.value)
    assert _transferred(count_file) < 1024 * 1024
