"""What a staff member signed, and who may read it after later changes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core import history, signoffs
from core.models import AuditEvent, RecordRevision, SignOff, SignOffMeaning
from documents.tests.test_concurrency import in_thread, outcome
from training.declarations import services, signing
from training.declarations.models import DeclarationResponse
from training.personnel.services import set_supervisor

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
DISCLOSURE = "I advise a dispatch supplier."
CORRECTION = "My advisory work has ended."
NOTE = "Another staff member will compare the offers."


@pytest.fixture
def assignment(admin, tech):
    return services.assign(
        actor=admin,
        people=[tech],
        title="Dispatch interests",
        statement="I report interests in dispatch suppliers.\nI keep offers confidential.",
        repeat_months=1,
        first_due_on=date(2030, 3, 1),
    )[0]


def _sign(actor, record, **changes):
    return signing.sign(
        **{
            "actor": actor,
            "assignment": record,
            "expected_revision": record.revision,
            "shown_digest": signing.preview(record, actor)["digest"],
            "proof": None,
            "has_interest": False,
        }
        | changes
    )


def test_calendar_from_the_actual_signature_and_earlier_receipts(settings, tech, assignment):
    settings.TIME_ZONE = "America/New_York"
    moment = datetime(2028, 2, 1, 4, tzinfo=UTC)
    with timezone.override("Asia/Tokyo"), patch("django.utils.timezone.now", return_value=moment):
        preview = signing.preview(assignment, tech)
        assert not preview["early"]
        response = _sign(tech, assignment, has_interest=True, disclosure=DISCLOSURE)
        assert response.signed_on == date(2028, 1, 31)
        assert response.next_due_on == date(2028, 2, 29)
        assert response.due_on == assignment.first_due_on
        record = response.assignment
        assert record.next_due_on == response.next_due_on
        row = response.sign_off
        assert row.signed_at == moment and row.meaning == SignOffMeaning.ACKNOWLEDGED
        assert row.kind == signing.KIND and row.record_revision == 1
        assert row.record_id == assignment.pk and row.signed_by == tech
        assert signoffs.signed(row)["record"] == preview["facts"] | {
            "has_interest": True,
            "disclosure": DISCLOSURE,
            "reason": "",
        }
        assert preview["facts"]["statement"] == assignment.statement
        assert preview["facts"]["intent"] == signing.INTENT
        assert signing.preview(record, tech)["early"]
        with pytest.raises(ValidationError) as refused:
            _sign(tech, record, reason="   ")
        assert "reason" in refused.value.message_dict
        corrected = _sign(tech, record, reason=CORRECTION)
        assert corrected.due_on == corrected.next_due_on == response.next_due_on

    tech.first_name = "New name"
    tech.save(update_fields=["first_name"])
    with patch("django.utils.timezone.now", return_value=datetime(2028, 2, 29, 12, tzinfo=UTC)):
        renewed = _sign(tech, corrected.assignment)
        assert renewed.next_due_on == date(2028, 3, 29)
        assert renewed.sign_off.signer_name == "New name"
    previous = list(renewed.assignment.responses.select_related("sign_off"))
    assert len(previous) == 3 and all(map(signing.intact, previous))
    assert previous[0].sign_off.signer_name != renewed.sign_off.signer_name
    previous[0].disclosure = "A different answer."
    assert not signing.intact(previous[0])
    previous[1].sign_off = renewed.sign_off
    assert not signing.intact(previous[1])


@pytest.mark.parametrize(
    ("choice", "details", "field"),
    [
        (None, "", "has_interest"),
        (1, "Yes", "has_interest"),
        (True, " ", "disclosure"),
        (True, "x" * 2001, "disclosure"),
        (False, DISCLOSURE, "disclosure"),
    ],
)
def test_explicit_consistent_answer_required(assignment, tech, choice, details, field):
    with pytest.raises(ValidationError) as refused:
        _sign(tech, assignment, has_interest=choice, disclosure=details)
    assert field in refused.value.message_dict
    assert not SignOff.objects.exists()


def test_live_scope_for_preview_and_signing(assignment, tech, lead, admin, portal, module_on):
    shown = signing.preview(assignment, tech)["digest"]
    for other in (lead, admin, portal):
        assert signing.preview(assignment, other) is None
        with pytest.raises(PermissionDenied):
            signing.sign(
                actor=other,
                assignment=assignment,
                shown_digest=shown,
                expected_revision=1,
                has_interest=False,
                proof=None,
            )
    module_on.is_enabled = False
    module_on.save()
    assert signing.preview(assignment, tech) is None
    with pytest.raises(Http404):
        signing.sign(
            actor=tech,
            assignment=assignment,
            shown_digest=shown,
            expected_revision=1,
            has_interest=False,
            proof=None,
        )
    assert not SignOff.objects.exists()


def test_identity_day_and_history_are_rechecked_under_lock(assignment, tech):
    shown = signing.preview(assignment, tech)["digest"]
    tech.first_name = "Updated"
    tech.save(update_fields=["first_name"])
    with pytest.raises(ValidationError, match="signing details changed"):
        _sign(tech, assignment, shown_digest=shown)
    with patch("django.utils.timezone.now", return_value=datetime(2030, 3, 2, 12, tzinfo=UTC)):
        next_day = signing.preview(assignment, tech)
    with patch("django.utils.timezone.now", return_value=datetime(2030, 3, 3, 12, tzinfo=UTC)):
        with pytest.raises(ValidationError, match="signing details changed"):
            _sign(tech, assignment, shown_digest=next_day["digest"])
    stale = history.read_history(tech, signing.KIND, assignment.pk).boundary
    response = _sign(tech, assignment)
    with pytest.raises(ValidationError, match="history changed"):
        _sign(
            tech,
            response.assignment,
            proof=SimpleNamespace(kind=signing.KIND, history_boundary=stale),
            reason=CORRECTION,
        )
    assert SignOff.objects.count() == DeclarationResponse.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_submissions_sign_once(assignment, tech):
    digest = signing.preview(assignment, tech)["digest"]
    start = Barrier(2)

    def submit():
        start.wait(timeout=10)
        return signing.sign(
            actor=tech,
            assignment=assignment,
            shown_digest=digest,
            expected_revision=1,
            has_interest=False,
            proof=None,
        )

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(in_thread(submit)) for _ in range(2)]
        results = [outcome(future) for future in futures]
    assert sum(isinstance(result, ValidationError) for result in results) == 1, results
    assert sum(isinstance(result, DeclarationResponse) for result in results) == 1, results
    assert SignOff.objects.count() == DeclarationResponse.objects.count() == 1
    assert AuditEvent.objects.filter(action="training.declaration_signed").count() == 1
    assert RecordRevision.objects.filter(family=signing.KIND).count() == 2


def test_missing_event_rolls_back_the_receipt_and_schedule(tech, assignment):
    with (
        patch.object(services, "record_event"),
        pytest.raises(RuntimeError, match="No change event"),
    ):
        _sign(tech, assignment)
    assignment.refresh_from_db()
    assert assignment.revision == 1 and assignment.next_due_on == assignment.first_due_on
    assert not SignOff.objects.exists() and not assignment.responses.exists()


def test_comparison_and_exports_follow_current_supervisor_even_after_stopping(
    client, admin, lead, make_user, tech, assignment, portal, module_on
):
    file = set_supervisor(
        actor=admin, person=tech, supervisor=lead, expected_revision=0, reason="New team."
    )
    first = _sign(tech, assignment, has_interest=True, disclosure=DISCLOSURE)
    second = _sign(tech, first.assignment, reason=CORRECTION)
    record = services.stop(
        actor=lead, assignment=second.assignment, expected_revision=3, reason="Wording replaced."
    )
    services.review(actor=lead, assignment=record, response=first, expected_revision=4, note=NOTE)
    report = history.read_history(tech, signing.KIND, record.pk)
    assert report == history.read_history(lead, signing.KIND, record.pk)
    assert not report.incomplete and len(report.revisions) == 5
    assert report.since == report.revisions[-2:]
    assert [receipt.id for receipt in report.signatures] == [first.sign_off_id, second.sign_off_id]
    assert all(receipt.intact for receipt in report.signatures)
    assert report.revisions[2].reason == CORRECTION
    changes = report.compare(2, 5)
    assert any(item.before == item.after == DISCLOSURE for item in changes)
    assert any(item.before is None and item.after == NOTE for item in changes)
    assert any(item.before is None and item.after == CORRECTION for item in changes)

    successor = make_user("new-supervisor", "supervisor")
    set_supervisor(
        actor=admin,
        person=tech,
        supervisor=successor,
        expected_revision=file.revision,
        reason="New team lead.",
    )
    urls = {
        name: reverse(f"record_history:{name}", args=[signing.KIND, record.pk])
        for name in ("detail", "print", "csv")
    }
    client.force_login(successor)
    assert client.get(urls["detail"]).status_code == 200
    for name in ("csv", "print"):
        download = client.post(urls[name])
        assert download.status_code == 200
        content = b"".join(download.streaming_content).decode()
        for value in (DISCLOSURE, CORRECTION, NOTE, first.sign_off.checksum):
            assert value in content
    assert report == history.read_history(successor, signing.KIND, record.pk)
    for actor in (lead, portal, admin):
        if actor == admin:
            module_on.is_enabled = False
            module_on.save()
        client.force_login(actor)
        for name, url in urls.items():
            answer = client.get(url) if name == "detail" else client.post(url)
            assert answer.status_code == 404
            assert DISCLOSURE.encode() not in answer.content
    events = AuditEvent.objects.filter(object_type=signing.RECORD_TYPE)
    assert events.filter(action="record_history.exported").count() == 2
    for event in events:
        assert not event.reason
        for text in (assignment.title, DISCLOSURE, CORRECTION, NOTE):
            assert text not in str((event.before, event.after))


def test_unverified_declaration_cannot_be_exported(assignment, client, tech):
    _sign(tech, assignment)
    client.force_login(tech)
    with patch.object(signing, "intact", return_value=False):
        report = history.read_history(tech, signing.KIND, assignment.pk)
        assert report.signed_boundary is None
        assert not report.signatures[0].intact
        for name in ("csv", "print"):
            url = reverse(f"record_history:{name}", args=[signing.KIND, assignment.pk])
            assert client.post(url).status_code == 302
    assert not AuditEvent.objects.filter(action="record_history.exported").exists()


@pytest.mark.django_db(transaction=True)
def test_history_page_for_a_former_staff_member_with_only_declarations(
    client, tech, lead, admin, assignment
):
    _sign(tech, assignment, has_interest=True, disclosure=DISCLOSURE)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    url = reverse("record_history:detail", args=[signing.KIND, assignment.pk])
    client.force_login(lead)
    assert client.get(url).status_code == 404
    client.force_login(admin)
    page = client.get(url)
    assert page.status_code == 200 and DISCLOSURE.encode() in page.content
