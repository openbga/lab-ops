"""Staff timeline and supervisor appendix in printed and archived tickets."""

import pytest
from django.core.exceptions import PermissionDenied
from django.template.loader import render_to_string
from django.utils import timezone

from core.models import AuditEvent
from desk import services
from desk.models import EntryKind
from desk.record.conversation import read_conversation
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy

from .test_contract import new_request, seen
from .test_duplicate_details import mark

pytestmark = pytest.mark.django_db


def report(rf, actor, ticket):
    request = rf.get("/")
    request.user = actor
    conversation = read_conversation(actor, ticket, request=request)
    return render_to_string(
        "desk/record/report.html",
        {
            "ticket": ticket,
            "conversation": conversation,
            "exported_by": actor,
            "exported_at": timezone.now(),
            "answers": {},
            "files": [],
        },
        request=request,
    )


def test_staff_sees_withdrawn_reply_and_internal_contact_in_order(rf, agent, category, make_user):
    lead = make_user("reviewer", "supervisor")
    ticket = new_request(agent, category, first_entry_body="Check <details>")
    reply = services.add_entry(
        actor=agent, request=ticket, expected_revision=1, kind=EntryKind.REPLY, body="Office hours"
    )
    services.add_entry(
        actor=agent,
        request=ticket,
        expected_revision=seen(ticket),
        kind=EntryKind.CONTACT,
        body="Please call back",
        contact={
            "direction": "to_client",
            "channel": "phone",
            "with_whom": "Office manager",
            "outcome": "spoke_with",
        },
    )
    services.withdraw_reply(
        actor=lead, entry=reply, reason="Inaccurate hours", expected_revision=seen(ticket)
    )
    html = report(rf, agent, ticket)
    assert html.index("Internal note") < html.index("Office hours") < html.index("Please call back")
    assert "Check &lt;details&gt;" in html
    assert "To the client by phone, Office manager · Spoke with" in html
    assert "Reply, withdrawn from client view" in html
    assert "Withdrawn by reviewer" in html and "Inaccurate hours" in html
    assert "A reply was withdrawn from client view" in html
    assert "Audit history" not in html and "Entry added" not in html


def test_supervisor_gets_operational_changes_only(rf, category, make_user):
    lead = make_user("reviewer", "supervisor")
    ticket = new_request(lead, category, priority="normal")
    other = new_request(lead, category)
    services.update_properties(
        actor=lead, request=ticket, expected_revision=1, priority="urgent", category=category
    )
    for obj, action in [
        (ticket, "request.record_exported"),
        (ticket, "privacy.accounting_exported"),
        (other, "request.unrelated"),
    ]:
        AuditEvent.objects.create(
            actor=lead,
            object_type="desk.servicerequest",
            object_id=str(obj.pk),
            action=action,
            reason="Restricted correction text",
            before={"person_key": "confidential-key"},
            after={"answer": "protected-answer"},
        )
    html = report(rf, lead, ticket)
    assert html.index('id="files"') < html.index('id="audit"') < html.index("Ticket created")
    assert html.index("Ticket created") < html.index("Entry added")
    assert "From Normal to Urgent" in html and "Ticket record exported" in html
    for excluded in (
        "Privacy accounting exported",
        "Ticket unrelated",
        "Restricted correction text",
        "confidential-key",
        "protected-answer",
    ):
        assert excluded not in html


@pytest.mark.parametrize("hide_source", [True, False])
def test_links_respect_current_scope_in_both_directions(
    rf, make_user, clinic, category, hide_source
):
    lead = make_user("reviewer", "supervisor")
    north = Region.objects.create(name="North")
    RegionCountry.objects.create(region=north, country="CA")
    ticket = new_request(lead, category, client=clinic, country="CA")
    other = new_request(
        lead, category, client=clinic, country="AR", first_entry_body="Unrelated conversation"
    )
    source, target = (other, ticket) if hide_source else (ticket, other)
    mark(lead, source, target)
    ticket.refresh_from_db()
    before = report(rf, lead, ticket)
    assert "Unrelated conversation" not in before
    action = "Ticket duplicate linked" if hide_source else "Ticket status changed"
    assert action in before

    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(granted_by=lead, user=lead, region=north)
    after = report(rf, lead, ticket)
    assert action not in after and "A duplicate ticket was linked" not in after
    with pytest.raises(PermissionDenied):
        report(rf, lead, other)
