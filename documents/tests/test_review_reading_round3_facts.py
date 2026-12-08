"""Removal reasons and the help attached to the reader's actual list."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from documents import services
from documents.models import NOT_BLANK, ReadingAssignment, ReadingRequest
from teams import services as teams

from .test_flow import fresh, new_document
from .test_reading_requests import ack, assign, release, remove
from .test_reviews import at

pytestmark = pytest.mark.django_db


def test_postgresql_reason_pattern_matches_python_for_every_storable_code_point():
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT n FROM (
                SELECT generate_series(1, 55295) AS n
                UNION ALL
                SELECT generate_series(57344, 1114111) AS n
            ) AS characters WHERE chr(n) !~ %s ORDER BY n
            """,
            [NOT_BLANK],
        )
        blank = [row[0] for row in cursor]
    assert blank == [n for n in range(0x110000) if chr(n).isspace()]


def test_deployed_constraint_rejects_every_python_space_and_accepts_nonblank_reasons(
    module_on, lead, team, tech
):
    document = new_document(lead, team)
    assignment, _ = assign(lead, document, person=tech)
    row = ReadingAssignment.objects.filter(pk=assignment.pk)
    for n in range(0x110000):
        char = chr(n)
        if char.isspace():
            with pytest.raises(IntegrityError) as error, transaction.atomic():
                row.update(removed_at=timezone.now(), removed_by=lead, removal_reason=char)
            assert (
                error.value.__cause__.diag.constraint_name == "document_reading_removal_complete"
            ), hex(n)
    assert fresh(assignment).removed_at is None
    for reason in ["\u0085Ended.\u3000", "\u200b", "\U0001f9ea"]:
        with transaction.atomic():
            assert (
                row.update(removed_at=timezone.now(), removed_by=lead, removal_reason=reason) == 1
            )
            assert fresh(assignment).removal_reason == reason
            transaction.set_rollback(True)


def test_a_new_team_assignment_can_excuse_a_reader_who_signed_before_joining(
    module_on, client, lead, director, team, tech, pdf
):
    doc = new_document(lead, team)
    today = services.laboratory_today()
    first = release(lead, director, doc, pdf, "1", today)
    old, _ = assign(lead, doc, person=tech)
    ack(tech, doc, first)
    remove(lead, doc, old)
    tomorrow = today + timedelta(days=1)
    minor = release(lead, director, doc, pdf, "2", today, effective=tomorrow, needs_reading=False)
    assign(lead, doc, team=team)
    with at(tomorrow):
        teams.add_member(actor=lead, user=tech, team=team)
        assert not ReadingRequest.objects.filter(person=tech, version=minor).exists()
        client.force_login(tech)
        response = client.get(reverse("documents:to-read"))
        assert response.status_code == 200 and not list(response.context["page_obj"])
        help_data = response.context["page_documentation"]
        item = next(
            item
            for section in help_data["sections"]
            for item in section.get("items", [])
            if item["label"] == "No new reading needed"
        )
        assert "Someone newly assigned is asked in any case." not in item["description"], (
            "The newly assigned reader is excused, but the field reference says "
            "they are always asked."
        )


def test_help_distinguishes_a_retained_request_from_a_row_on_the_default_to_read_list(
    module_on, client, lead, director, team, tech, pdf
):
    today = services.laboratory_today()
    doc = new_document(lead, team)
    release(lead, director, doc, pdf, "1", today - timedelta(days=2))
    current = release(lead, director, doc, pdf, "2", today, needs_reading=False)
    assign(lead, doc, person=tech)
    client.force_login(tech)
    address = reverse("documents:to-read")
    before = client.get(address)
    assert [r.version_id for r in before.context["page_obj"]] == [current.pk]
    ack(tech, doc, current)
    after = client.get(address)
    signed = client.get(address, {"show": "acknowledged"})
    assert not list(after.context["page_obj"])
    assert [r.version_id for r in signed.context["page_obj"]] == [current.pk]
    help_text = " ".join(after.context["page_documentation"]["good_to_know"])
    assert "A later acknowledgement takes nothing off." not in help_text, (
        "Acknowledging this version removed it from To read and retained it under Acknowledged."
    )
