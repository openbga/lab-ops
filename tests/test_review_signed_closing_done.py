"""Round-nine checks of isolated closing-reader faults and their diagnostics."""

import logging
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from core import signoffs
from nonconformance import signing
from tests import test_review_signed_closing_after as eighth
from tests.test_request_logging import capture

pytestmark = pytest.mark.django_db

admin = eighth.admin
agent = eighth.agent
clinic = eighth.clinic
ctx = eighth.ctx
helper = eighth.helper
lead = eighth.lead
lead2 = eighth.lead2
lis = eighth.lis
make_user = eighth.make_user
module_on = eighth.module_on
no_role = eighth.no_role
plain_static_storage = eighth.plain_static_storage
portal = eighth.portal
quick_password_hasher = eighth.quick_password_hasher
ready_record = eighth.ready_record
signed_history = eighth.signed_history
tech = eighth.tech


@contextmanager
def console_output():
    stream, handler = capture()
    try:
        yield stream
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def fault_quoting_signature(error_type, saved):
    signature, facts = saved
    try:
        raise ValueError(f"The reader quoted {facts['effectiveness']['note']}")
    except ValueError as cause:
        raise error_type(f"{facts['closing']['note']}\n{signature.checksum}") from cause


def assert_warnings(stream, reply, stored, expected):
    output = stream.getvalue()
    lines = [line for line in output.splitlines() if f" {signing.__name__} " in line]
    assert len(lines) == len(expected)
    for line, (number, error_type) in zip(lines, expected, strict=True):
        signature, _ = stored[number]
        message = (
            f"signed closing {number} of {signature.record_type} {signature.record_id} "
            f"could not be read: {error_type.__name__}"
        )
        assert f" WARNING {signing.__name__} request_id={reply['X-Request-ID']} " in line
        assert line.split("render_request_id=- ", 1)[1] == message
    # Check the full formatted stream, including any continuation lines or chained exceptions.
    assert "Traceback" not in output and "The reader quoted" not in output
    for signature, facts in stored.values():
        for held in (signature.checksum, facts["closing"]["note"], facts["effectiveness"]["note"]):
            assert held and held not in output


@pytest.mark.parametrize("bad", [2, 1], ids=["newer", "older"])
@pytest.mark.parametrize(
    "owner,name,error_type",
    [
        (signoffs, "checksum_of", ValueError),
        (signoffs, "signed", TypeError),
        (signoffs, "signed", RecursionError),
        (signing, "_shaped", KeyError),
        (signing, "_complete", AttributeError),
        (signing, "_complete", OverflowError),
        (signing, "_parsed", RuntimeError),
    ],
    ids=[
        "checksum",
        "decoder-type",
        "decoder-recursion",
        "shape",
        "rules-attribute",
        "rules-overflow",
        "timestamp",
    ],
)
def test_warning_identifies_one_failing_check_and_omits_its_quoted_facts(
    signed_history, bad, owner, name, error_type
):
    reader, address, stored = signed_history
    check = signing.closing_holds

    def check_one(row, *args):
        if row.number == bad:
            with patch.object(
                owner, name, side_effect=lambda *_: fault_quoting_signature(error_type, stored[bad])
            ):
                return check(row, *args)
        return check(row, *args)

    with patch.object(signing, "closing_holds", check_one), console_output() as stream:
        reply = reader.get(address)
    eighth.assert_only_one_mismatch(reply, bad, stored)
    assert_warnings(stream, reply, stored, [(bad, error_type)])


@pytest.mark.parametrize("bad", [2, 1], ids=["newer", "older"])
@pytest.mark.parametrize("boundary", ["after integrity check", "after closing check"])
def test_later_content_reads_have_the_same_warning_and_page_fallback(signed_history, bad, boundary):
    reader, address, stored = signed_history
    after_check = False
    failed = False
    read = signoffs.signed
    if boundary == "after integrity check":
        owner, name = signoffs, "intact"
    else:
        owner, name = signing, "closing_holds"
    check = getattr(owner, name)

    def checked(*args, **kwargs):
        nonlocal after_check
        result = check(*args, **kwargs)
        signature = args[0] if owner is signoffs else args[1]
        if signature.pk == stored[bad][0].pk and result:
            after_check = True
        return result

    def read_checked(signature):
        nonlocal failed
        if after_check and signature.pk == stored[bad][0].pk:
            failed = True
            fault_quoting_signature(ValueError, stored[bad])
        return read(signature)

    with (
        patch.object(owner, name, checked),
        patch.object(signoffs, "signed", read_checked),
        console_output() as stream,
    ):
        reply = reader.get(address)
    assert after_check
    if failed:
        eighth.assert_only_one_mismatch(reply, bad, stored)
        assert_warnings(stream, reply, stored, [(bad, ValueError)])
    else:
        # A reader that reuses its validated facts avoids the later decode.
        assert_healthy(reply, stored)
        assert_warnings(stream, reply, stored, [])


def assert_healthy(reply, stored):
    assert reply.status_code == 200
    assert [row.number for row in reply.context["closings"]] == [2, 1]
    for row in reply.context["closings"]:
        signature, facts = stored[row.number]
        panel = eighth.closing_panel(reply, row.number)
        assert row.intact and row.signed == facts and row.sign_off.checksum == signature.checksum
        assert facts["closing"]["note"] in panel and "<summary>What was signed</summary>" in panel


def test_two_read_errors_have_separate_warnings_and_the_next_request_recovers(signed_history):
    reader, address, stored = signed_history
    errors = {2: RuntimeError, 1: ValueError}

    def unreadable(row, *args):
        fault_quoting_signature(errors[row.number], stored[row.number])

    with patch.object(signing, "closing_holds", unreadable), console_output() as stream:
        reply = reader.get(address)
    assert reply.status_code == 200
    assert [row.number for row in reply.context["closings"]] == [2, 1]
    for row in reply.context["closings"]:
        panel = eighth.closing_panel(reply, row.number)
        assert not row.intact and row.signed == {} and "Does not match" in panel
        assert "<summary>What was signed</summary>" not in panel
        assert stored[row.number][0].checksum in panel
    assert_warnings(stream, reply, stored, list(errors.items()))
    with console_output() as retry_stream:
        retry = reader.get(address)
    assert_healthy(retry, stored)
    assert_warnings(retry_stream, retry, stored, [])
