"""Intake through a connected staff account and the shared creation boundary."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from assistants.schema import Context, Unavailable
from assistants.staff_intake import log_ticket, ticket_categories
from clients.models import PortalAccess
from core.models import AuditEvent
from desk.models import AuthorCapacity, Channel, EntryKind, ServiceRequest
from desk.visibility import is_client_visible
from region_access.models import RegionPolicy
from taxonomy import terms
from taxonomy.models import RequestCategory

from .test_contract import new_request, seen

pytestmark = pytest.mark.django_db


def context(user):
    return Context(user, frozenset(), connection_id=42)


def arguments(client, category):
    return {
        "client_id": client.pk,
        "channel": "phone",
        "category": category.key,
        "category_terms": terms.drawn([category]),
        "subject": "  Delivery question  ",
        "body": "  Confirm the new delivery window.  ",
    }


def test_category_pages_only_offer_available_unrestricted_choices(
    agent, category, sample_category, privacy_category, group
):
    RequestCategory.objects.create(key="private", name="Private", parent=group, preset="privacy")
    RequestCategory.objects.create(key="old", name="Old", parent=group, is_active=False)
    first = ticket_categories(context(agent), {"offset": 0, "limit": 1})
    assert first.next_offset == 1
    assert first.data[0]["category"] == category.key and first.data[0]["team"] is None
    last = ticket_categories(context(agent), {"offset": first.next_offset, "limit": 1})
    assert last.next_offset is None
    assert last.data == [
        {
            "category": sample_category.key,
            "name": sample_category.name,
            "category_terms": terms.drawn([sample_category]),
            "complaint": False,
            "team": sample_category.default_team.name,
            "priority": "high",
        }
    ]


def test_staff_note_uses_current_defaults_and_names_the_connection(
    agent, sample_category, clinic, clinic_site
):
    sample_category.is_complaint = True
    sample_category.save(update_fields=["is_complaint"])
    ticket, entry = log_ticket(
        context(agent), {**arguments(clinic, sample_category), "site_id": clinic_site.pk}
    )
    assert ticket.client == clinic and ticket.site == clinic_site
    assert ticket.created_by == agent and ticket.channel == Channel.PHONE
    assert ticket.subject == "Delivery question" and ticket.revision == seen(ticket)
    assert ticket.team == sample_category.default_team and ticket.assignee is None
    assert ticket.is_complaint and ticket.priority == "high"
    assert entry.request == ticket and entry.kind == EntryKind.NOTE
    assert entry.author == agent and entry.author_capacity == AuthorCapacity.LABORATORY
    assert entry.body == "Confirm the new delivery window." and not is_client_visible(entry)
    for action, obj in (("request.created", ticket), ("entry.added", entry)):
        event = AuditEvent.objects.get(action=action, object_id=str(obj.pk))
        assert event.actor == agent and event.after["assistant_connection_id"] == 42
        assert ticket.subject not in str(event.after) and entry.body not in str(event.after)


def test_staff_needs_current_access_and_an_active_matching_site(
    agent, category, clinic, clinic_site, water_site, clinic_portal
):
    args = arguments(clinic, category)
    clinic_site.is_active = False
    clinic_site.save()
    for site in (water_site, clinic_site):
        with pytest.raises(Unavailable):
            log_ticket(context(agent), {**args, "site_id": site.pk})
    with pytest.raises(Unavailable):
        log_ticket(context(clinic_portal), args)
    with pytest.raises(PermissionDenied):
        ticket_categories(context(clinic_portal), {"offset": 0, "limit": 1})
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(Unavailable):
        log_ticket(context(agent), args)
    assert not ServiceRequest.objects.exists()


def test_inactive_client_and_wrong_terms_refused(agent, category, sample_category, clinic):
    args = arguments(clinic, category)
    with pytest.raises(ValidationError) as error:
        log_ticket(context(agent), {**args, "category_terms": terms.drawn([sample_category])})
    assert "category" in error.value.message_dict
    clinic.is_active = False
    clinic.save()
    with pytest.raises(Unavailable):
        log_ticket(context(agent), args)
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize("change", [{"is_restricted": True}, {"preset": "privacy"}])
def test_protected_categories_refused_even_with_current_terms(agent, category, clinic, change):
    RequestCategory.objects.filter(pk=category.pk).update(**change)
    current = RequestCategory.objects.get(pk=category.pk)
    with pytest.raises(PermissionDenied):
        new_request(
            agent,
            category,
            client=clinic,
            drawn_terms=terms.drawn([current]),
            assistant_connection_id=42,
        )
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize(
    "extra",
    [
        {"channel": Channel.PORTAL},
        {"first_entry_kind": EntryKind.REPLY},
        {"client": None},
        {"drawn_terms": None},
        {"priority": "high"},
        {"team": object()},
        {"assignee": object()},
        {"follow_up_of": object()},
        {"on_created": lambda ticket: None},
    ],
)
def test_service_refuses_staff_overrides(agent, category, clinic, extra):
    with pytest.raises(PermissionDenied):
        new_request(
            agent,
            category,
            assistant_connection_id=42,
            **{"client": clinic, "drawn_terms": terms.drawn([category]), **extra},
        )
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize("on_created", [None, lambda ticket: None])
def test_portal_assistant_must_submit_a_form(clinic_portal, clinic, category, on_created):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    with pytest.raises(PermissionDenied):
        new_request(
            clinic_portal,
            category,
            assistant_connection_id=42,
            channel=Channel.PORTAL,
            first_entry_kind=EntryKind.REPLY,
            on_created=on_created,
        )
    assert not ServiceRequest.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()


def test_ordinary_intake_keeps_its_reply_and_history(agent, category, clinic):
    ticket = new_request(agent, category, client=clinic, first_entry_kind=EntryKind.REPLY)
    assert is_client_visible(ticket.entries.get(kind=EntryKind.REPLY))
    created = AuditEvent.objects.get(action="request.created")
    assert "assistant_connection_id" not in created.after
    assert AuditEvent.objects.get(action="entry.added").after == {"kind": "reply"}
