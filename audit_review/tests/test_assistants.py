"""Synthetic connections, reviewer scope and counts behind a patient's disclosure."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from assistants.base import record
from assistants.models import Activity, Connection, Disclosure
from audit_review.models import Source, UseKind, WorkspaceUse
from core.models import AccessKind
from locations.models import Region, RegionCountry

from .conftest import enable_limits
from .test_reviews import sign
from .test_workspace import export_rows, read, url


@pytest.fixture
def connection(agent):
    return Connection.objects.create(
        user=agent,
        client_name="=Example assistant",
        client_id="synthetic-client-identifier",
        redirect_uri="https://client.invalid/unused-callback",
        resource="https://lab.invalid/mcp",
        expires_at=timezone.now() + timedelta(days=1),
        end_reason="Synthetic internal explanation",
    )


def test_lifecycle_filters_export_and_review_link(client, reviewer, agent, connection):
    for action in (Activity.Action.APPROVAL, Activity.Action.TOKEN, Activity.Action.REFRESH):
        record(action, connection=connection)
    record(Activity.Action.ENDED, connection=connection, actor=reviewer)
    record(Activity.Action.REFUSAL, account=agent, outcome=Activity.Outcome.DENIED)
    record(Activity.Action.CALL, outcome=Activity.Outcome.INVALID)
    client.force_login(reviewer)
    page = client.get(url("assistants"))
    assert page.context["total"] == 6
    assert "Account None" not in page.content.decode()
    filtered = client.get(url("assistants", person=agent.pk))
    assert filtered.context["total"] == 5
    assert client.get(url("assistants", person=reviewer.pk)).context["total"] == 0
    assert client.get(url("assistants", outcome="denied")).context["total"] == 1
    record(Activity.Action.CALL, connection=connection, row_count=0, operation="search_tickets")
    export = client.get(filtered.context["export_url"])
    header, *lines = export_rows(export)
    assert len(lines) == 5
    rows = [dict(zip(header, line, strict=True)) for line in lines]
    [ended] = [row for row in rows if row["Event"] == "Connection ended"]
    assert ended["Ended by"] == reviewer.username
    assert ended["Username"] == agent.username
    assert ended["Assistant"] == "'=Example assistant"
    assert ended["Connection"].startswith("Approved ")
    for response in (export, page):
        for value in (connection.client_id, connection.redirect_uri, connection.end_reason):
            assert value not in response.content.decode()
    assert b"0 rows" in client.get(url("assistants-export")).content
    review = sign(reviewer, examined=[Source.ASSISTANTS])
    signed = client.get(reverse("audit_review:review", args=[review.pk]))
    assert signed.context["examined_links"] == [
        ("Assistants", url("assistants", date_from=review.period_from, date_to=review.period_to))
    ]


def test_review_of_a_lookup_shows_only_the_record_and_classes(
    client, reviewer, connection, make_ticket, clinic, water
):
    ticket = make_ticket(clinic)
    activity = Activity.objects.create(
        account=connection.user,
        connection=connection,
        action="call",
        outcome="allowed",
        client_name=connection.client_name,
        operation="get_ticket",
        request_ref="request-for-a-ticket",
        classes=[Disclosure.FACTS, Disclosure.LINKS],
        object_type="desk.servicerequest",
        object_id=str(ticket.pk),
    )
    for organization in (clinic, water):
        record(
            Activity.Action.CALL,
            connection=connection,
            object_type="clients.client",
            operation="get_client",
            object_id=organization.pk,
            classes=[Disclosure.FACTS],
        )
    record(
        Activity.Action.CALL,
        connection=connection,
        object_type="unknown.type",
        object_id="synthetic-hidden-value",
    )
    client.force_login(reviewer)
    assert client.get(url("assistants", organization=clinic.pk)).context["total"] == 2
    filters = dict(
        person=connection.user_id,
        organization=clinic.pk,
        action="call",
        ticket=ticket.number,
        outcome="allowed",
        disclosure="links",
    )
    page = client.get(url("assistants", **filters))
    assert page.context["total"] == 1
    export = client.get(page.context["export_url"])
    for response in (page, export):
        text = response.content.decode()
        for item in (
            ticket.number,
            clinic.name,
            activity.operation,
            activity.request_ref,
            Disclosure.LINKS.label,
        ):
            assert item in text
        assert ticket.subject not in text and water.name not in text
    use = WorkspaceUse.objects.get(source=Source.ASSISTANTS, kind=UseKind.EXPORTED)
    assert use.filters == {
        **{key: str(value) for key, value in filters.items()},
        "ticket": str(ticket.pk),
    }
    body = client.get(url("uses-export")).content.decode()
    assert "Outcome: Allowed" in body
    assert "Information: Links to external records" in body
    body = client.get(url("assistants-export")).content.decode()
    assert "synthetic-hidden-value" not in body and "unknown.type" not in body


def test_scope_is_rechecked_for_each_export_and_filter(
    client, reviewer, connection, make_ticket, clinic, water, make_user
):
    north = Region.objects.create(name="Northern service")
    RegionCountry.objects.create(region=north, country="CA")
    clinic.country = "CA"
    clinic.save()
    ticket = make_ticket(clinic)
    for item in (ticket, clinic, water):
        record(
            Activity.Action.CALL,
            connection=connection,
            object_type=item._meta.label_lower,
            object_id=item.pk,
        )
    outside = make_user("other_clinic", client=water)
    record(
        Activity.Action.REFUSAL,
        account=outside,
        outcome=Activity.Outcome.DENIED,
    )
    client.force_login(reviewer)
    previous = client.get(url("assistants", person=outside.pk))
    assert previous.context["total"] == 1
    enable_limits(reviewer, north)
    assert client.get(previous.context["export_url"]).status_code == 302
    assert outside.username.encode() not in client.get(url("uses-export")).content
    page = client.get(url("assistants"))
    assert page.context["total"] == 2
    assert ticket.number.encode() in page.content
    assert water.name.encode() not in page.content
    ticket.region = None
    ticket.save(update_fields=["region"])
    header, only = export_rows(client.get(page.context["export_url"]))
    assert only[header.index("Client organization")] == clinic.name
    assert ticket.number not in only
    for key, value in (
        ("ticket", ticket.number),
        ("person", outside.pk),
        ("organization", water.pk),
        ("outcome", "other"),
    ):
        invalid = client.get(url("assistants", **{key: value}))
        assert key in invalid.context["filter_form"].errors
        assert invalid.context["total"] == 0
        assert client.get(url("assistants-export", **{key: value})).status_code == 302


def test_disclosure_counts_open_distinct_reads_and_identify_the_assistant(
    client, reviewer, connection, agent, make_ticket, clinic
):
    ticket = make_ticket(clinic)
    for kind, model in (
        (AccessKind.PATIENT_ANSWER, "request_forms.fieldvalue"),
        (AccessKind.PERSON_KEY, "links.linkattachment"),
    ):
        read(
            agent,
            ticket,
            kind,
            object_type=model,
            object_id="1",
            assistant_connection_id=connection.pk,
        )
    read(agent, ticket, AccessKind.PERSON_KEY, object_type="links.linkattachment", object_id="2")
    read(agent, ticket, assistant_connection_id=connection.pk)
    client.force_login(reviewer)
    [person] = client.get(url("people", person=agent.pk)).context["page_obj"]
    assert person.counts["sent"] == 2 and person.counts["shown"] == 1
    for cell in person.cells:
        if not cell.label.startswith("Patient information"):
            continue
        result = client.get(cell.url)
        assert result.context["total"] == cell.value
        assert (connection.client_name.encode() in result.content) == (cell.value == 2)
    assert client.get(url("access", action=AccessKind.PERSON_KEY)).context["total"] == 1
    assert client.get(url("access", action=AccessKind.PATIENT_ANSWER)).context["total"] == 0
    access = client.get(url("access", action="assistant"))
    assert access.context["total"] == 3
    for response in (
        client.get(access.context["export_url"]),
        client.get(reverse("desk:request-access", args=[ticket.pk])),
    ):
        text = response.content.decode()
        assert connection.client_name in text
        assert "Sent a patient-marked answer to an assistant" in text
        assert "Sent a person-level key to an assistant" in text
        assert "Link 1" not in text and "Answer 1" not in text
        assert connection.client_id not in text and connection.redirect_uri not in text
