"""The classification of a delete that could not be continued.

The outcome of a failed delete is derived from the structured output of the
probe: the power state the host reports for the VM, and whether the VM
directory is still there. The wording of the helper's error message is only
consulted when the probe says nothing about the VM, so a change of that
wording on the far side cannot change the classification.
"""
import pytest


def _probe(dir=None, powered=None, registered=None):
    """The fields of the probe the helper reports."""
    fields = {}
    if dir is not None:
        fields["dir"] = dir
    if powered is not None:
        fields["powered"] = powered
    if registered is not None:
        fields["registered"] = registered
    return fields


# --- the classification comes from the probe -----------------------------------


def test_a_vm_that_is_powered_on_is_reported_as_powered_on(vmctl):
    """The host says the VM is running: it has to be powered off first."""
    reason = vmctl._delete_failure_reason(
        RuntimeError("some helper failure"), _probe(dir="1", powered="on")
    )

    assert reason == "vm_powered_on"


def test_a_vm_directory_that_is_still_there_is_reported_as_ambiguous(vmctl):
    """The source is there, so the tombstone is there as well."""
    reason = vmctl._delete_failure_reason(
        RuntimeError("some helper failure"), _probe(dir="1", powered="off")
    )

    assert reason == "delete_ambiguous"


def test_a_vm_directory_that_is_gone_is_reported_as_a_missing_source(vmctl):
    """The source is gone, so the tombstone is gone as well."""
    reason = vmctl._delete_failure_reason(
        RuntimeError("some helper failure"), _probe(dir="0", powered="off")
    )

    assert reason == "delete_source_missing"


def test_the_classification_does_not_depend_on_the_wording_of_the_message(vmctl):
    """A wording the client does not know still classifies the outcome."""
    for message in (
        "ESXi helper soft-delete failed: rc=1; detail=the state is confusing",
        "ESXi helper soft-delete failed: rc=1; detail=something else entirely",
        "",
    ):
        assert vmctl._delete_failure_reason(
            RuntimeError(message), _probe(dir="1", powered="off")
        ) == "delete_ambiguous"
        assert vmctl._delete_failure_reason(
            RuntimeError(message), _probe(dir="0", powered="off")
        ) == "delete_source_missing"
        assert vmctl._delete_failure_reason(
            RuntimeError(message), _probe(dir="1", powered="on")
        ) == "vm_powered_on"


# --- the message refines the reason when the probe says nothing ----------------


@pytest.mark.parametrize(
    "message,expected",
    [
        ("VM powered on", "vm_powered_on"),
        ("ESXi helper soft-delete failed: rc=1; detail=ambiguous delete state", "delete_ambiguous"),
        ("ESXi helper soft-delete failed: rc=1; detail=vm dir not found", "delete_source_missing"),
        ("ESXi helper soft-delete failed: rc=1; detail=connection reset", "delete_failed"),
    ],
)
def test_the_message_of_the_helper_refines_the_reason_without_the_probe(
    vmctl, message, expected,
):
    """A probe that says nothing leaves the message as the last word."""
    reason = vmctl._delete_failure_reason(RuntimeError(message), {})

    assert reason == expected


def test_a_probe_without_the_power_state_still_classifies_the_outcome(vmctl):
    """A helper of an earlier release does not report the power state."""
    reason = vmctl._delete_failure_reason(
        RuntimeError("ESXi helper soft-delete failed: rc=1; detail=vm dir not found"),
        _probe(dir="0", registered="0"),
    )

    assert reason == "delete_source_missing"
