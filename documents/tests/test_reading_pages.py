"""Reading pages of the controlled documents module through the test client: the To read list, the
acknowledgement form with the password entered again, who has read a version and its CSV, the
forms that assign a document for reading and remove an assignment, and what the document page
shows of reading to each audience. Synthetic data only."""

import csv
import io
import re
from datetime import timedelta

import pytest
from django.urls import reverse

from accounts.models import User
from core.models import AuditEvent, LabModule, SignOff
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from documents.reading_views import EXPORT_HEADER
from documents.tests.conftest import signed_submission
from teams.models import TeamMembership

from .conftest import PASSWORD
from .test_reading_requests import assign, release, remove, request_of
from .test_reviews import fresh

# The page's help quotes the label too: the fact is the label followed by the time.
ACKNOWLEDGED_FACT = '<dt>You acknowledged it</dt><dd><span class="vr-break-anywhere">'


def url(name, *args):
    return reverse(f"documents:{name}", args=args)


def messages_of(response):
    return [str(m) for m in response.context["messages"]]


def listed(response):
    return list(response.context["page_obj"])


def submit_offered(response):
    """The form's submit button (the page's help quotes its label, so look for the markup)."""
    return re.search(r"<button[^>]*>\s*Sign acknowledgement", response.content.decode()) is not None


def digest_of(response):
    found = re.search(r'name="shown_digest"[^>]*value="([0-9a-f]+)"', response.content.decode())
    if found is None:
        found = re.search(r'value="([0-9a-f]+)"[^>]*name="shown_digest"', response.content.decode())
    assert found is not None
    return found.group(1)


@pytest.fixture
def today(module_on):
    return services.laboratory_today()


@pytest.fixture
def start(today):
    return today - timedelta(days=30)


@pytest.fixture
def document(module_on, lead, team):
    return services.create_document(
        actor=lead,
        number="SOP-CHEM-012",
        title="Glucose assay",
        doc_type="procedure",
        owner_team=team,
    )


@pytest.fixture
def v1(lead, director, document, pdf, start):
    return release(lead, director, document, pdf, "1", start)


@pytest.fixture
def reader(make_user):
    return make_user("reader", "technical", first_name="Test", last_name="Reader")


@pytest.fixture
def other_reader(make_user):
    return make_user("reader2", "client_services", first_name="Other", last_name="Reader")


@pytest.fixture
def asked(lead, document, v1, reader):
    assign(lead, document, person=reader)
    return request_of(reader, v1)


def signed_in(client, user):
    client.force_login(user)
    return client


def acknowledge_url(document, version):
    return url("acknowledge", document.pk, version.pk)


# ------------------------------------------------------------------------------ To read


@pytest.mark.django_db
def test_every_staff_role_sees_only_their_own_requests(
    client, lead, admin, tech, agent, director, document, v1
):
    people = (lead, admin, tech, agent, director)
    for person in people:
        assign(lead, document, person=person)
    assert ReadingRequest.objects.count() == len(people)
    for person in people:
        signed_in(client, person)
        answer = client.get(url("to-read"))
        assert answer.status_code == 200
        rows = listed(answer)
        assert [r.person_id for r in rows] == [person.pk]
        assert acknowledge_url(document, v1).encode() in answer.content


@pytest.mark.django_db
def test_the_default_view_lists_only_what_waits(
    client, lead, document, v1, reader, other_reader, pdf, director, start
):
    assign(lead, document, person=reader)
    signed_in(client, reader)
    assert len(listed(client.get(url("to-read")))) == 1
    # Nothing is listed for someone not asked.
    signed_in(client, other_reader)
    answer = client.get(url("to-read"))
    assert answer.status_code == 200 and listed(answer) == []


@pytest.mark.django_db
def test_show_acknowledged_and_lapsed(
    client, lead, director, document, pdf, v1, reader, today, start
):
    assign(lead, document, person=reader)
    signed_in(client, reader)
    done = client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            PASSWORD,
            reason="Reviewed the document and its current version.",
        ),
        follow=True,
    )
    assert messages_of(done) == [f"Acknowledged: version 1 of {document.number}."]
    assert listed(client.get(url("to-read"))) == []
    shown = listed(client.get(url("to-read"), {"show": "acknowledged"}))
    assert [r.version_id for r in shown] == [v1.pk]
    assert listed(client.get(url("to-read"), {"show": "lapsed"})) == []
    # A second version takes effect: its request waits; version 1 stays acknowledged.
    v2 = release(lead, director, document, pdf, "2", today)
    waiting = listed(client.get(url("to-read")))
    assert [r.version_id for r in waiting] == [v2.pk]
    # A third replaces the second before it is read: that request lapses.
    v3 = release(lead, director, document, pdf, "3", today)
    assert [r.version_id for r in listed(client.get(url("to-read")))] == [v3.pk]
    lapsed = listed(client.get(url("to-read"), {"show": "lapsed"}))
    assert [r.version_id for r in lapsed] == [v2.pk]
    assert [r.version_id for r in listed(client.get(url("to-read"), {"show": "acknowledged"}))] == [
        v1.pk
    ]


@pytest.mark.django_db
def test_search_by_number_or_title(client, lead, director, team, document, v1, reader, pdf, start):
    other = services.create_document(
        actor=lead,
        number="POL-ADMIN-001",
        title="Complaints policy",
        doc_type="procedure",
        owner_team=team,
    )
    release(lead, director, other, pdf, "A", start)
    assign(lead, document, person=reader)
    assign(lead, other, person=reader)
    signed_in(client, reader)
    assert len(listed(client.get(url("to-read")))) == 2
    found = listed(client.get(url("to-read"), {"q": "POL-ADMIN"}))
    assert [r.version.document.number for r in found] == ["POL-ADMIN-001"]
    found = listed(client.get(url("to-read"), {"q": "glucose"}))
    assert [r.version.document.number for r in found] == ["SOP-CHEM-012"]
    assert listed(client.get(url("to-read"), {"q": "nothing-like-it"})) == []


@pytest.mark.django_db
def test_to_read_is_not_found_while_the_module_is_off(client, asked, reader):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert signed_in(client, reader).get(url("to-read")).status_code == 404


@pytest.mark.django_db
def test_a_portal_account_does_not_reach_to_read(client, portal, module_on):
    assert signed_in(client, portal).get(url("to-read")).status_code in (403, 404)


@pytest.mark.django_db
def test_an_account_without_a_role_does_not_reach_to_read(client, no_role, module_on):
    assert signed_in(client, no_role).get(url("to-read")).status_code in (403, 404)


@pytest.mark.django_db
def test_an_anonymous_visitor_is_sent_to_sign_in(client, module_on):
    answer = client.get(url("to-read"))
    assert answer.status_code == 302 and "login" in answer["Location"]


@pytest.mark.django_db
def test_to_read_is_never_cached(client, asked, reader):
    answer = signed_in(client, reader).get(url("to-read"))
    assert "no-store" in answer["Cache-Control"] or "no-cache" in answer["Cache-Control"]


# ------------------------------------------------------------------------------ acknowledging


@pytest.mark.django_db
def test_the_form_shows_the_facts_and_asks_for_the_password(client, document, v1, reader, asked):
    answer = signed_in(client, reader).get(acknowledge_url(document, v1))
    assert answer.status_code == 200
    html = answer.content.decode()
    assert "SOP-CHEM-012" in html and "Glucose assay" in html and v1.sha256 in html
    assert "Test Reader" in html
    assert 'name="confirm_password"' in html and 'name="shown_digest"' in html
    assert submit_offered(answer)
    assert url("version-file", document.pk, v1.pk) in html


@pytest.mark.django_db
def test_someone_not_asked_or_a_version_of_another_document_is_not_found(
    client, lead, director, team, document, v1, reader, other_reader, asked, pdf, start
):
    signed_in(client, other_reader)
    assert client.get(acknowledge_url(document, v1)).status_code == 404
    assert (
        client.post(acknowledge_url(document, v1), {"confirm_password": PASSWORD}).status_code
        == 404
    )
    other = services.create_document(
        actor=lead, number="SOP-OTHER-1", title="Other", doc_type="procedure", owner_team=team
    )
    other_version = release(lead, director, other, pdf, "1", start)
    signed_in(client, reader)
    assert client.get(url("acknowledge", document.pk, other_version.pk)).status_code == 404
    assert client.get(url("acknowledge", other.pk, other_version.pk)).status_code == 404
    assert client.get(url("acknowledge", document.pk, 99999)).status_code == 404
    assert client.get(url("acknowledge", 99999, v1.pk)).status_code == 404


@pytest.mark.django_db
def test_a_right_password_acknowledges_and_returns_to_the_list(client, document, v1, reader, asked):
    signed_in(client, reader)
    drawn = client.get(acknowledge_url(document, v1))
    answer = client.post(
        acknowledge_url(document, v1),
        signed_submission(drawn, PASSWORD, reason="Reviewed the document and its current version."),
    )
    assert answer.status_code == 302 and answer["Location"] == url("to-read")
    stored = ReadingRequest.objects.get(pk=asked.pk)
    assert stored.sign_off_id is not None
    assert stored.acknowledged_at == SignOff.objects.get(pk=stored.sign_off_id).signed_at
    assert AuditEvent.objects.filter(action="document.reading_acknowledged").count() == 1


@pytest.mark.django_db
def test_a_wrong_password_keeps_the_form_and_saves_nothing(client, document, v1, reader, asked):
    signed_in(client, reader)
    answer = client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            "not-it",
            reason="Reviewed the document and its current version.",
        ),
    )
    assert answer.status_code == 200
    assert b"Incorrect password" in answer.content
    assert submit_offered(answer)
    assert ReadingRequest.objects.get(pk=asked.pk).sign_off_id is None
    assert SignOff.objects.filter(meaning="acknowledged").count() == 0
    # And an empty password asks for it.
    empty = client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            "",
            reason="Reviewed the document and its current version.",
        ),
    )
    assert empty.status_code == 200 and ReadingRequest.objects.get(pk=asked.pk).sign_off_id is None


@pytest.mark.django_db
def test_a_form_acknowledged_already_or_lapsed_returns_to_the_document_with_the_reason(
    client, lead, director, document, pdf, v1, reader, asked, today
):
    signed_in(client, reader)
    client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            PASSWORD,
            reason="Reviewed the document and its current version.",
        ),
    )
    again = client.get(acknowledge_url(document, v1), follow=True)
    assert again.redirect_chain == [(url("detail", document.pk), 302)]
    assert reading.ACKNOWLEDGED in messages_of(again)
    v2 = release(lead, director, document, pdf, "2", today)
    lapsed_request = request_of(reader, v2)
    release(lead, director, document, pdf, "3", today)
    answer = client.get(acknowledge_url(document, v2), follow=True)
    assert answer.redirect_chain == [(url("detail", document.pk), 302)]
    assert reading.LAPSED in messages_of(answer)
    assert ReadingRequest.objects.get(pk=lapsed_request.pk).sign_off_id is None


@pytest.mark.django_db
def test_a_form_drawn_then_the_version_replaced_is_refused_without_a_submit(
    client, lead, director, document, pdf, v1, reader, asked, today
):
    signed_in(client, reader)
    drawn = client.get(acknowledge_url(document, v1))
    assert submit_offered(drawn)
    release(lead, director, document, pdf, "2", today)
    answer = client.post(
        acknowledge_url(document, v1),
        signed_submission(drawn, PASSWORD, reason="Reviewed the document and its current version."),
    )
    assert answer.status_code == 200
    html = answer.content.decode()
    assert reading.LAPSED in html
    assert not submit_offered(answer)
    assert 'name="confirm_password"' not in html
    assert ReadingRequest.objects.get(pk=asked.pk).sign_off_id is None


@pytest.mark.django_db
def test_a_form_whose_facts_changed_after_it_was_drawn_is_refused(
    client, document, v1, reader, asked
):
    signed_in(client, reader)
    drawn = client.get(acknowledge_url(document, v1))
    User.objects.filter(pk=reader.pk).update(first_name="Renamed")
    answer = client.post(
        acknowledge_url(document, v1),
        signed_submission(drawn, PASSWORD, reason="Reviewed the document and its current version."),
    )
    assert answer.status_code == 200
    assert services.SHOWN_CHANGED in answer.content.decode()
    assert ReadingRequest.objects.get(pk=asked.pk).sign_off_id is None
    # Drawn again as it now stands, the form can be signed.
    redrawn = client.post(
        acknowledge_url(document, v1),
        signed_submission(
            answer, PASSWORD, reason="Reviewed the document and its current version."
        ),
    )
    assert redrawn.status_code == 302
    assert ReadingRequest.objects.get(pk=asked.pk).sign_off_id is not None


@pytest.mark.django_db
def test_the_acknowledgement_form_is_not_found_while_the_module_is_off(
    client, document, v1, reader, asked
):
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    signed_in(client, reader)
    assert client.get(acknowledge_url(document, v1)).status_code == 404
    assert (
        client.post(acknowledge_url(document, v1), {"confirm_password": PASSWORD}).status_code
        == 404
    )


@pytest.mark.django_db
def test_an_anonymous_visitor_cannot_acknowledge(client, document, v1, asked):
    answer = client.post(acknowledge_url(document, v1), {"confirm_password": PASSWORD})
    assert answer.status_code == 302 and "login" in answer["Location"]
    assert ReadingRequest.objects.get(pk=asked.pk).sign_off_id is None


# ------------------------------------------------------------------------------ who has read it


@pytest.fixture
def readers_asked(lead, document, v1, reader, other_reader):
    assign(lead, document, person=reader)
    assign(lead, document, person=other_reader)


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["lead", "admin", "director"])
def test_supervisors_and_approvers_of_the_type_see_who_has_read_a_version(
    request, client, document, v1, readers_asked, who, reader
):
    signed_in(client, request.getfixturevalue(who))
    answer = client.get(url("version-reading", document.pk, v1.pk))
    assert answer.status_code == 200
    assert [r.person_id for r in answer.context["requests"]] and len(
        answer.context["requests"]
    ) == 2
    assert answer.context["counts"]["waiting"] == 2
    assert url("version-reading-export", document.pk, v1.pk).encode() in answer.content
    assert "no-store" in answer["Cache-Control"] or "no-cache" in answer["Cache-Control"]


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["tech", "agent", "policy_approver"])
def test_other_staff_do_not_find_the_reading_of_a_version(
    request, client, document, v1, readers_asked, who
):
    signed_in(client, request.getfixturevalue(who))
    for name in ("version-reading", "version-reading-export"):
        assert client.get(url(name, document.pk, v1.pk)).status_code == 404


@pytest.mark.django_db
def test_the_reading_page_needs_a_version_of_the_document_and_the_module(
    client, lead, team, document, v1, readers_asked, pdf, director, start
):
    other = services.create_document(
        actor=lead, number="SOP-OTHER-1", title="Other", doc_type="procedure", owner_team=team
    )
    other_version = release(lead, director, other, pdf, "1", start)
    signed_in(client, lead)
    assert client.get(url("version-reading", document.pk, other_version.pk)).status_code == 404
    assert (
        client.get(url("version-reading-export", document.pk, other_version.pk)).status_code == 404
    )
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    assert client.get(url("version-reading", document.pk, v1.pk)).status_code == 404


@pytest.mark.django_db
def test_the_reading_page_lists_each_status_for_each_person(
    client, lead, document, v1, readers_asked, reader, other_reader
):
    signed_in(client, reader)
    client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            PASSWORD,
            reason="Reviewed the document and its current version.",
        ),
    )
    signed_in(client, lead)
    answer = client.get(url("version-reading", document.pk, v1.pk))
    by_user = {r.person.username: r.status for r in answer.context["requests"]}
    assert by_user == {"reader": reading.ACKNOWLEDGED_STATUS, "reader2": reading.WAITING}
    assert answer.context["counts"]["acknowledged"] == 1


def rows_of(response):
    text = response.content.decode("utf-8-sig")
    table = list(csv.reader(io.StringIO(text)))
    return table[0], [dict(zip(table[0], row, strict=True)) for row in table[1:]]


@pytest.mark.django_db
def test_the_csv_has_the_header_a_bom_and_one_row_per_request(
    client, lead, document, v1, readers_asked, reader, today
):
    signed_in(client, reader)
    client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            PASSWORD,
            reason="Reviewed the document and its current version.",
        ),
    )
    signed_in(client, lead)
    answer = client.get(url("version-reading-export", document.pk, v1.pk))
    assert answer.status_code == 200
    assert answer["Content-Type"].startswith("text/csv")
    assert answer.content.startswith("﻿".encode())
    assert answer["Content-Disposition"].startswith("attachment; filename=")
    assert "no-store" in answer["Cache-Control"] or "no-cache" in answer["Cache-Control"]
    header, rows = rows_of(answer)
    assert tuple(header) == EXPORT_HEADER
    assert len(rows) == 2
    done = next(r for r in rows if r["Username"] == "reader")
    waiting = next(r for r in rows if r["Username"] == "reader2")
    assert done["Status"] == "Acknowledged" and done["Person"] == "Test Reader"
    assert done["Number"] == "SOP-CHEM-012" and done["Version"] == "1"
    assert done["Asked from"] == today.isoformat()
    assert done["Meaning"] == "Acknowledged" and waiting["Meaning"] == ""
    assert done["Acknowledged at"] != "" and done["Signed as"] == "Test Reader"
    assert waiting["Status"] == "Not yet acknowledged"
    assert waiting["Acknowledged at"] == "" and waiting["Signed as"] == ""
    assert done["Lapsed on"] == ""


@pytest.mark.django_db
def test_the_csv_marks_lapsed_requests_with_their_day(
    client, lead, director, document, pdf, v1, readers_asked, today
):
    release(lead, director, document, pdf, "2", today)
    signed_in(client, lead)
    _, rows = rows_of(client.get(url("version-reading-export", document.pk, v1.pk)))
    assert {r["Status"] for r in rows} == {"Lapsed"}
    assert {r["Lapsed on"] for r in rows} == {today.isoformat()}
    assert {r["Retired from"] for r in rows} == {today.isoformat()}


@pytest.mark.django_db
def test_the_csv_guards_cells_that_start_like_a_formula(
    client, lead, director, team, pdf, reader, start
):
    risky = services.create_document(
        actor=lead,
        number="SOP-RISK-1",
        title='=HYPERLINK("http://example.invalid","x")',
        doc_type="procedure",
        owner_team=team,
    )
    version = release(lead, director, risky, pdf, "1", start)
    User.objects.filter(pk=reader.pk).update(first_name="=Test", last_name="Reader")
    assign(lead, risky, person=reader)
    signed_in(client, lead)
    _, rows = rows_of(client.get(url("version-reading-export", risky.pk, version.pk)))
    (row,) = rows
    assert row["Title"] == '\'=HYPERLINK("http://example.invalid","x")'
    assert row["Person"] == "'=Test Reader"


# ------------------------------------------------------------------------------ assign / remove


def assign_post(client, document, **data):
    return client.post(
        url("reading-assign", document.pk),
        {
            "expected_revision": fresh(document).revision,
            "reason": "The assignee needs the current procedure.",
            **data,
        },
        follow=True,
    )


@pytest.mark.django_db
def test_a_supervisor_assigns_a_person_and_is_told_how_many_are_asked(
    client, lead, document, v1, reader
):
    signed_in(client, lead)
    form = client.get(url("reading-assign", document.pk))
    assert form.status_code == 200 and 'name="expected_revision"' in form.content.decode()
    answer = assign_post(client, document, person=reader.pk)
    assert answer.redirect_chain == [(url("detail", document.pk), 302)]
    assert messages_of(answer) == ["Assigned for reading. 1 person is asked."]
    assert ReadingAssignment.objects.filter(person=reader).count() == 1
    assert request_of(reader, v1).asked_on == services.laboratory_today()


@pytest.mark.django_db
def test_assigning_a_team_counts_the_people_asked(
    client, lead, document, v1, team, reader, other_reader
):
    for member in (reader, other_reader):
        TeamMembership.objects.create(team=team, user=member)
    signed_in(client, lead)
    answer = assign_post(client, document, team=team.pk)
    assert messages_of(answer) == ["Assigned for reading. 2 people are asked."]


@pytest.mark.django_db
def test_assigning_when_nobody_new_is_asked_says_so(client, lead, document, reader):
    signed_in(client, lead)
    answer = assign_post(client, document, person=reader.pk)
    assert messages_of(answer) == [
        "Assigned for reading. Nobody new is asked to read a version now."
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["tech", "agent", "director", "policy_approver"])
def test_only_a_supervisor_reaches_the_assign_and_remove_forms(
    request, client, lead, document, v1, reader, who
):
    assignment, _ = assign(lead, document, person=reader)
    signed_in(client, request.getfixturevalue(who))
    revision = fresh(document).revision
    assert client.get(url("reading-assign", document.pk)).status_code == 403
    assert (
        client.post(
            url("reading-assign", document.pk),
            {"expected_revision": revision, "person": reader.pk},
        ).status_code
        == 403
    )
    removal = url("reading-remove", document.pk, assignment.pk)
    assert client.get(removal).status_code == 403
    assert client.post(removal, {"reason": "x", "expected_revision": revision}).status_code == 403
    assert ReadingAssignment.objects.get(pk=assignment.pk).removed_at is None


@pytest.mark.django_db
def test_a_stale_assign_form_is_drawn_again_with_the_stale_message(client, lead, document, reader):
    signed_in(client, lead)
    drawn = fresh(document).revision
    assign(lead, document, person=reader)  # the document changes under the open form
    answer = client.post(
        url("reading-assign", document.pk),
        {"expected_revision": drawn, "team": "", "person": reader.pk},
    )
    assert answer.status_code == 200
    assert services.STALE in answer.content.decode()
    assert ReadingAssignment.objects.count() == 1


@pytest.mark.django_db
def test_the_assign_form_refuses_both_neither_and_a_retired_document(
    client, lead, document, team, reader, today
):
    signed_in(client, lead)
    both = assign_post(client, document, team=team.pk, person=reader.pk)
    assert reading.ASSIGN_ONE in both.content.decode()
    neither = assign_post(client, document)
    assert reading.ASSIGN_NONE in neither.content.decode()
    assert ReadingAssignment.objects.count() == 0
    current = fresh(document)
    services.retire_document(
        actor=lead,
        document=current,
        retired_on=today + timedelta(days=1),
        reason="Superseded.",
        expected_revision=current.revision,
    )
    answer = client.get(url("reading-assign", document.pk), follow=True)
    assert answer.redirect_chain == [(url("detail", document.pk), 302)]
    assert reading.ASSIGN_RETIRED in messages_of(answer)


@pytest.mark.django_db
def test_a_supervisor_removes_an_assignment_with_a_reason(
    client, lead, document, v1, reader, today
):
    assignment, _ = assign(lead, document, person=reader)
    signed_in(client, lead)
    removal = url("reading-remove", document.pk, assignment.pk)
    assert client.get(removal).status_code == 200
    # A reason is needed.
    missing = client.post(removal, {"reason": "", "expected_revision": fresh(document).revision})
    assert missing.status_code == 200
    assert ReadingAssignment.objects.get(pk=assignment.pk).removed_at is None
    answer = client.post(
        removal,
        {"reason": "Left the team.", "expected_revision": fresh(document).revision},
        follow=True,
    )
    assert answer.redirect_chain == [(url("detail", document.pk), 302)]
    assert messages_of(answer) == ["Assignment removed. Requests already made stay on record."]
    stored = ReadingAssignment.objects.get(pk=assignment.pk)
    assert stored.removed_at is not None and stored.removal_reason == "Left the team."
    assert ReadingRequest.objects.filter(person=reader, version=v1).exists()
    # Removed already: the form is not offered again.
    again = client.get(removal, follow=True)
    assert reading.ALREADY_REMOVED in messages_of(again)


@pytest.mark.django_db
def test_a_stale_remove_form_is_drawn_again_with_the_stale_message(
    client, lead, document, reader, other_reader
):
    assignment, _ = assign(lead, document, person=reader)
    signed_in(client, lead)
    drawn = fresh(document).revision
    assign(lead, document, person=other_reader)
    answer = client.post(
        url("reading-remove", document.pk, assignment.pk),
        {"reason": "Left.", "expected_revision": drawn},
    )
    assert answer.status_code == 200 and services.STALE in answer.content.decode()
    assert ReadingAssignment.objects.get(pk=assignment.pk).removed_at is None


@pytest.mark.django_db
def test_removing_an_assignment_of_another_document_is_not_found(
    client, lead, team, document, reader
):
    other = services.create_document(
        actor=lead, number="SOP-OTHER-1", title="Other", doc_type="procedure", owner_team=team
    )
    foreign, _ = assign(lead, other, person=reader)
    signed_in(client, lead)
    removal = url("reading-remove", document.pk, foreign.pk)
    assert client.get(removal).status_code == 404
    assert (
        client.post(
            removal, {"reason": "x", "expected_revision": fresh(document).revision}
        ).status_code
        == 404
    )
    assert ReadingAssignment.objects.get(pk=foreign.pk).removed_at is None
    assert client.get(url("reading-remove", document.pk, 99999)).status_code == 404


@pytest.mark.django_db
def test_the_forms_are_not_found_while_the_module_is_off(client, lead, document, reader):
    assignment, _ = assign(lead, document, person=reader)
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    signed_in(client, lead)
    assert client.get(url("reading-assign", document.pk)).status_code == 404
    assert client.get(url("reading-remove", document.pk, assignment.pk)).status_code == 404


# ------------------------------------------------------------------------------ document page


@pytest.mark.django_db
def test_the_reader_sees_the_notice_while_waiting_and_the_acknowledgement_after(
    client, document, v1, reader, asked
):
    signed_in(client, reader)
    page = client.get(url("detail", document.pk))
    html = page.content.decode()
    assert page.context["own_request"].status == reading.WAITING
    assert f'href="{acknowledge_url(document, v1)}"' in html
    assert "Read and acknowledge version 1</a>" in html
    assert ACKNOWLEDGED_FACT not in html
    client.post(
        acknowledge_url(document, v1),
        signed_submission(
            client.get(acknowledge_url(document, v1)),
            PASSWORD,
            reason="Reviewed the document and its current version.",
        ),
    )
    after = client.get(url("detail", document.pk))
    html = after.content.decode()
    assert after.context["own_request"].status == reading.ACKNOWLEDGED_STATUS
    assert ACKNOWLEDGED_FACT + after.context["own_request"].sign_off.signer_name in html
    assert "Read and acknowledge version 1</a>" not in html
    assert f'href="{acknowledge_url(document, v1)}"' not in html


@pytest.mark.django_db
def test_someone_not_asked_sees_no_notice(client, document, v1, other_reader, asked):
    page = signed_in(client, other_reader).get(url("detail", document.pk))
    assert page.status_code == 200
    assert page.context["own_request"] is None
    assert "Read and acknowledge version 1</a>" not in page.content.decode()
    assert ACKNOWLEDGED_FACT not in page.content.decode()


@pytest.mark.django_db
def test_the_reading_panel_is_for_supervisors_and_approvers_only(
    client, lead, director, tech, agent, policy_approver, document, v1, reader, asked
):
    for who in (lead, director):
        page = signed_in(client, who).get(url("detail", document.pk))
        html = page.content.decode()
        assert 'id="reading-heading"' in html
        assert url("version-reading", document.pk, v1.pk) in html
        assert page.context["assigned"][0].name == "Test Reader"
        (row,) = page.context["reading_rows"]
        assert row["version"].pk == v1.pk and row["asked"] == 1
        assert row["counts"][reading.WAITING] == 1
    for who in (tech, agent, policy_approver, reader):
        page = signed_in(client, who).get(url("detail", document.pk))
        html = page.content.decode()
        assert 'id="reading-heading"' not in html
        assert url("version-reading", document.pk, v1.pk) not in html
        assert page.context["assigned"] == [] and page.context["reading_rows"] == []


@pytest.mark.django_db
def test_remove_links_are_for_supervisors_only(client, lead, director, document, v1, reader, asked):
    assignment = ReadingAssignment.objects.get(person=reader)
    removal = url("reading-remove", document.pk, assignment.pk)
    as_lead = signed_in(client, lead).get(url("detail", document.pk))
    assert f'href="{removal}"' in as_lead.content.decode()
    assert f'href="{url("reading-assign", document.pk)}"' in as_lead.content.decode()
    as_approver = signed_in(client, director).get(url("detail", document.pk))
    assert as_approver.status_code == 200
    assert f'href="{removal}"' not in as_approver.content.decode()
    assert url("reading-assign", document.pk) not in as_approver.content.decode()


@pytest.mark.django_db
def test_a_removed_assignment_leaves_the_panel_and_the_reader_notice_stays_off_the_list(
    client, lead, document, v1, reader, asked
):
    assignment = ReadingAssignment.objects.get(person=reader)
    remove(lead, document, assignment)
    page = signed_in(client, lead).get(url("detail", document.pk))
    assert page.context["assigned"] == []
    (row,) = page.context["reading_rows"]
    assert row["counts"][reading.NO_LONGER] == 1
    assert listed(signed_in(client, reader).get(url("to-read"))) == []


@pytest.mark.django_db
def test_the_history_names_the_assignment_and_the_people_asked(
    client, lead, document, v1, team, reader, other_reader
):
    for member in (reader, other_reader):
        TeamMembership.objects.create(team=team, user=member)
    assignment, _ = assign(lead, document, team=team)
    remove(lead, document, assignment, reason="Moved on.")
    html = signed_in(client, lead).get(url("detail", document.pk)).content.decode()
    assert "Assigned for reading" in html
    assert "People asked to read" in html
    assert "Assignment for reading removed" in html
    assert "Chemistry (team)" in html
    assert "Version 1, 2 people" in html
    assert "Moved on." in html
