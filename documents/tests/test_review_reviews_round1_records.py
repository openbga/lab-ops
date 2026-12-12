"""Contract checks for the periodic review record and its transaction, using synthetic documents."""

import hashlib
import json
import logging
from datetime import timedelta

import pytest
from django.contrib.messages import get_messages
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Review, ReviewOutcome
from jobs.models import Notice

from .conftest import PASSWORD
from .test_review_pages import detail_url, period_url, review_form, review_url
from .test_reviews import fresh, in_effect, new_document, review, set_period, sign_review

pytestmark = pytest.mark.django_db


@pytest.fixture
def effective_document(module_on, lead, director, team, pdf):
    document = new_document(lead, team)
    return document, in_effect(lead, director, document, pdf)


@pytest.mark.parametrize("operation", ["period", "review"])
def test_audit_failure_rolls_back_the_entire_operation(
    effective_document, lead, director, monkeypatch, operation
):
    document, version = effective_document
    before = fresh(document)
    original_event = services.record_event

    class SimulatedAuditFailure(Exception):
        pass

    def fail_after_audit(**kwargs):
        original_event(**kwargs)
        raise SimulatedAuditFailure

    monkeypatch.setattr(services, "record_event", fail_after_audit)
    with pytest.raises(SimulatedAuditFailure):
        if operation == "period":
            set_period(lead, document, 12)
        else:
            review(director, document, version, ReviewOutcome.REVISION_NEEDED, "Revise references.")

    after = fresh(document)
    assert (after.revision, after.review_months) == (before.revision, before.review_months)
    assert not Review.objects.exists()
    assert not SignOff.objects.filter(meaning="reviewed").exists()
    assert not AuditEvent.objects.filter(
        action__in=["document.reviewed", "document.review_period_set"]
    ).exists()

    monkeypatch.setattr(services, "record_event", original_event)
    if operation == "period":
        assert set_period(lead, document, 12)[1]
    else:
        assert review(director, document, version).sign_off.meaning == "reviewed"
    assert fresh(document).revision == before.revision + 1


def test_successful_browser_changes_correlate_with_the_audit_and_access_log(
    effective_document, client, director, lead, caplog, mailoutbox
):
    document, version = effective_document
    reason = "Synthetic-cycle-3127"
    note = "Synthetic-review-1093"
    caplog.set_level(logging.INFO, logger="lab_ops.request")
    queued_before = Notice.objects.count()

    client.force_login(lead)
    period_page = client.get(period_url(document))
    period = client.post(
        period_url(document),
        {
            "expected_revision": period_page.context["form"]["expected_revision"].value(),
            "review_months": 12,
            "reason": reason,
        },
    )
    client.force_login(director)
    sign_page = client.get(review_url(document, version))
    signed = client.post(
        review_url(document, version),
        review_form(
            document,
            director,
            ReviewOutcome.NO_CHANGE,
            note,
            revision=sign_page.context["form"]["expected_revision"].value(),
        ),
    )

    for response in (period, signed):
        assert response.status_code == 302
        assert response["Location"] == detail_url(document)
        messages = [str(message) for message in get_messages(response.wsgi_request)]
        assert messages
        assert all(value not in str(messages) for value in (note, reason, PASSWORD))

    events = AuditEvent.objects.filter(object_id=str(document.pk), object_type="documents.document")
    period_event = events.get(action="document.review_period_set")
    assert (period_event.request_ref, period_event.reason) == (period["X-Request-ID"], reason)
    event = events.get(action="document.reviewed")
    row = Review.objects.get()
    assert row.note == note
    assert event.request_ref == row.sign_off.request_ref == signed["X-Request-ID"]
    assert period_event.request_ref != event.request_ref
    assert (event.after["review"], event.after["sign_off"]) == (row.pk, row.sign_off_id)
    assert event.after["checksum"] == hashlib.sha256(row.sign_off.content.encode()).hexdigest()
    payloads = json.dumps(list(events.values("before", "after", "reason")))
    assert note not in payloads and PASSWORD not in payloads
    assert (
        reason not in str(event.after)
        and event.reason == "Checked the recorded facts and supporting evidence."
    )
    log_lines = [r.getMessage() for r in caplog.records if r.name == "lab_ops.request"]
    assert sum("method=POST" in line and "status=302" in line for line in log_lines) == 2
    for value in (reason, note, PASSWORD):
        assert value not in caplog.text
    assert Notice.objects.count() == queued_before and not mailoutbox


def test_signed_note_and_name_remain_readable_after_profile_and_title_change(
    effective_document, lead, director, client, tech
):
    document, version = effective_document
    director.first_name, director.last_name = "Mara", "López"
    director.save(update_fields=["first_name", "last_name"])
    note = "Vérifier le § 2.\nKeep the original unit, µL."
    review_record = review(director, document, version, ReviewOutcome.REVISION_NEEDED, note)
    signed_content = review_record.sign_off.content

    director.last_name = "Ortiz"
    director.save(update_fields=["last_name"])
    services.edit_document(
        actor=lead,
        document=document,
        expected_revision=fresh(document).revision,
        title="Updated procedure title",
        owner_team=document.owner_team,
        reason="Correct the details of the synthetic document.",
    )
    client.force_login(tech)
    response = client.get(detail_url(document))
    assert response.status_code == 200
    row = response.context["reviews"][0]
    assert (row.pk, row.note, row.sign_off.signer_name) == (review_record.pk, note, "Mara López")
    assert row.sign_off.content == signed_content and signoffs.intact(row.sign_off)
    assert json.loads(signed_content)["record"]["document"]["title"] == document.title
    html = response.content.decode()
    assert all(
        part in html for part in ["Updated procedure title", "Mara López", *note.splitlines()]
    )


@pytest.mark.parametrize("length", [1999, 2000, 2001])
def test_form_and_signed_record_agree_at_note_length_boundary(
    effective_document, director, client, length
):
    document, version = effective_document
    client.force_login(director)
    note = "é" * length
    response = client.post(
        review_url(document, version),
        review_form(document, director, ReviewOutcome.REVISION_NEEDED, note),
    )
    if length <= 2000:
        assert response.status_code == 302
        row = Review.objects.get()
        assert row.note == json.loads(row.sign_off.content)["record"]["review"]["note"] == note
    else:
        assert response.status_code == 200 and "note" in response.context["form"].errors
        assert not Review.objects.exists()
        assert not SignOff.objects.filter(meaning="reviewed").exists()


@pytest.mark.parametrize(
    "case", ["valid", "previous_day", "approval", "unrelated_type", "other_note"]
)
def test_sql_insert_contract_for_review_records(effective_document, director, case):
    document, version = effective_document
    day = version.effective_from
    note = "Update the cited reference."
    outcome = ReviewOutcome.REVISION_NEEDED
    if case == "approval":
        signature = version.approval
    elif case == "unrelated_type":
        with transaction.atomic():
            signature = signoffs.sign(
                signer=director,
                record_type="tests.fixture",
                record_id=version.pk,
                meaning="reviewed",
                facts=services.review_facts(document, version, outcome, note),
            )
    else:
        signature = sign_review(director, version, outcome, note)
    if case == "previous_day":
        day -= timedelta(days=1)
    if case == "other_note":
        note = "A different review."

    def insert():
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO documents_review
                   (document_id, version_id, sign_off_id, reviewed_on, outcome, note)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                [document.pk, version.pk, signature.pk, day, outcome, note],
            )
            return cursor.fetchone()[0]

    if case == "valid":
        row = Review.objects.get(pk=insert())
        assert row.sign_off_id == signature.pk and row.note == note
    else:
        message = "in effect on its day" if case == "previous_day" else "signed for its version"
        with pytest.raises(DatabaseError, match=message):
            insert()
        assert not Review.objects.exists()


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE documents_review SET reviewed_on = %s WHERE id = %s",
        "DELETE FROM documents_review WHERE reviewed_on = %s AND id = %s",
    ],
)
def test_sql_keeps_even_same_day_reviews_immutable(effective_document, director, statement):
    document, version = effective_document
    first = review(director, document, version, note="First decision.")
    second = review(director, document, version, note="Second decision.")
    day = timezone.localdate()
    assert first.reviewed_on == second.reviewed_on == day
    with pytest.raises(DatabaseError, match="cannot be updated or deleted"):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement, [day, first.pk])
    assert list(Review.objects.order_by("pk").values_list("pk", "note")) == [
        (first.pk, "First decision."),
        (second.pk, "Second decision."),
    ]
