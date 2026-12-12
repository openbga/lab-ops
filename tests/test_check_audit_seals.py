"""Operator verification and signed checkpoint files, using synthetic history."""

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from core import audit_seals
from core.models import AuditEvent, AuditSeal
from jobs.models import JobState

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def operator(staff):
    return staff("seal_operator", "admin")


def _record(operator, number=1):
    return AuditEvent.objects.create(
        actor=operator,
        action="example.added",
        object_type="example.record",
        object_id=str(number),
        after={"note": "Synthetic record contents."},
    )


def _check(*args):
    stdout = io.StringIO()
    call_command("check_audit_seals", *args, stdout=stdout)
    return stdout.getvalue()


def test_verification_reports_pending_records_without_sealing_them(operator, tmp_path):
    _record(operator)
    output = _check()
    assert "No audit seals have been recorded." in output
    assert "Audit records awaiting a seal total 1." in output
    assert not AuditSeal.objects.exists()
    assert not JobState.objects.exists()

    checkpoint = tmp_path / "checkpoint.txt"
    with pytest.raises(CommandError, match="at least one verified audit seal"):
        _check("--write-checkpoint", str(checkpoint))
    assert not checkpoint.exists()


def test_verify_earlier_checkpoint_and_export_new_head_without_overwriting(operator, tmp_path):
    _record(operator)
    assert audit_seals.seal().ok
    first = tmp_path / "first.txt"
    _check("--write-checkpoint", str(first))
    original = first.read_bytes()

    _record(operator, 2)
    assert audit_seals.seal().ok
    second = tmp_path / "second.txt"
    output = _check("--checkpoint", str(first), "--write-checkpoint", str(second))
    assert "Verified 2 seals covering 2 audit records." in output
    assert "Verified the supplied checkpoint." in output
    assert "Synthetic record contents." not in output
    assert second.read_bytes() != original
    assert "Verified the supplied checkpoint." in _check("--checkpoint", str(second))

    with pytest.raises(CommandError, match="already exists"):
        _check("--checkpoint", str(first), "--write-checkpoint", str(first))
    assert first.read_bytes() == original
    assert not JobState.objects.exists()


@pytest.mark.parametrize(
    "contents",
    [b"", b"\xff", b"x" * (audit_seals.CHECKPOINT_LIMIT + 1), b"invalid signature\n"],
)
def test_invalid_checkpoint_fails_and_does_not_write_a_replacement(contents, tmp_path):
    first = tmp_path / "first.txt"
    first.write_bytes(contents)
    second = tmp_path / "second.txt"
    with pytest.raises(CommandError, match="checkpoint"):
        _check("--checkpoint", str(first), "--write-checkpoint", str(second))
    assert first.read_bytes() == contents
    assert not second.exists()
