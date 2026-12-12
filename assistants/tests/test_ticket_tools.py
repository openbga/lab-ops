"""Synthetic reads through every ticket and directory declaration."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from assistants.models import Disclosure
from assistants.schema import Context, Unavailable
from assistants.ticket_tools import TOOLS
from clients.models import Client, ClientContact, ClientSite, OrganizationType, PortalAccess
from desk.models import ComplaintReview, RequestEntry, ServiceRequest
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from region_access.models import RegionPolicy
from request_forms.models import FieldValue, FilledForm, RequestTemplate, TemplateField
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db
ORIGIN = "https://lab.example"
TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}
ORDINARY = ("text", "contacts", "links")


def read(user, name, *classes, **args):
    tool = TOOLS_BY_NAME[name]
    context = Context(user=user, classes=frozenset(("facts", *classes)))
    if tool.many:
        args = {"limit": 25, "offset": 0, **args}
    tool.validator.validate(args)
    result = tool.handler(context, args)
    if name in ("get_ticket", "portal_get_ticket"):
        assert result.record == result.ticket
        assert result.record.number == args["number"].upper()
        assert result.data["revision"] == result.record.revision
    data, sent = tool.project(result, context.classes)
    assert set(sent) <= context.classes
    assert Disclosure.PATIENT not in sent
    # Also check that the handlers themselves only supplied allowed fields.
    assert result.data == (data["items"] if tool.many else data)
    return data


@pytest.fixture
def desk(settings):
    settings.PUBLIC_URL = ORIGIN
    staff = User.objects.create_user(
        "worker", "worker@example.invalid", first_name="Jo", last_name="Example"
    )
    staff.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    team = Team.objects.create(slug="parcel", name="Parcels")
    group = RequestCategory.objects.create(key="delivery", name="Delivery")
    category = RequestCategory.objects.create(
        key="parcel", name="Shipping", client_label="My parcel", parent=group, client_may_raise=True
    )
    restricted = RequestCategory.objects.create(
        key="private", name="Private", parent=group, is_restricted=True, client_may_raise=True
    )
    client = Client.objects.create(
        name="Example Office",
        account_number="EX01",
        email="office@example.invalid",
        phone="555-0000",
        notes="Directory note",
    )
    other = Client.objects.create(name="Another Office", account_number="EX02")
    site = ClientSite.objects.create(
        client=client, name="Warehouse", phone="555-1111", instructions="Use the side door"
    )
    contact = ClientContact.objects.create(client=client, name="Alex Example", phone="555-2222")
    portal = User.objects.create_user("portal", "portal@example.invalid", client=client)
    access = PortalAccess.objects.create(client=client, user=portal)
    access.sites.add(site)

    def ticket(n, **changes):
        defaults = dict(
            number=f"REQ-{n:06}",
            created_by=staff,
            category=category,
            team=team,
            client=client,
            site=site,
            channel="email",
            subject="Where is the parcel?",
        )
        return ServiceRequest.objects.create(**(defaults | changes))

    return SimpleNamespace(
        staff=staff,
        portal=portal,
        access=access,
        client=client,
        other=other,
        team=team,
        site=site,
        contact=contact,
        category=category,
        restricted=restricted,
        ticket=ticket,
    )


def test_filters_order_and_schema(desk):
    d = desk
    first = d.ticket(1)
    second = d.ticket(2, priority="high", assignee=d.staff)
    ServiceRequest.objects.filter(pk=second.pk).update(
        created_at=first.created_at, updated_at=first.updated_at
    )
    today = timezone.localdate(first.created_at).isoformat()
    filters = dict(
        number=second.number,
        category="shipping",
        status="open",
        priority="high",
        team="Parcels",
        client="EX01",
        assignee="Jo Example",
        clock="none",
        created_from=today,
        created_to=today,
        updated_from=today,
        updated_to=today,
    )
    page = read(d.staff, "search_tickets", **filters)
    assert [r["number"] for r in page["items"]] == [second.number]
    assert "subject" not in page["items"][0]
    assert "revision" not in page["items"][0]
    assert page["items"][0]["assigned"] and "assignee" not in page["items"][0]
    assert page["items"][0]["url"] == ORIGIN + reverse("desk:request-detail", args=[second.pk])
    for key, value in dict(
        status="closed",
        priority="low",
        team="Unknown",
        category="Unknown",
        assignee="unassigned",
        client="EX02",
        clock="overdue",
        created_to="2000-01-01",
        updated_from="2200-01-01",
    ).items():
        assert not read(d.staff, "search_tickets", number=second.number, **{key: value})["items"]
    assert read(d.staff, "search_tickets", assignee="me", client=d.client.name) == page
    assert read(d.staff, "search_tickets", limit=1) == {**page, "next_offset": 1}
    end = read(d.staff, "search_tickets", "text", offset=1, limit=1)
    assert end["items"][0]["subject"] == first.subject and end["next_offset"] is None
    assert end["items"][0]["number"] == first.number
    with pytest.raises(ValidationError):
        read(d.staff, "search_tickets", created_from="2026-02-30")
    with pytest.raises(ValidationError):
        read(d.staff, "search_tickets", updated_from="2026-02-01", updated_to="2025-02-01")
    for tool in TOOLS:
        assert not tool.validator.is_valid({"patient_key": "not a filter"})
        if tool.many:
            assert not tool.validator.is_valid({"limit": 51})
    assert not TOOLS_BY_NAME["portal_search_tickets"].validator.is_valid({"assignee": "me"})


def test_visibility_and_current_access(desk):
    d = desk
    allowed = d.ticket(1)
    elsewhere = ClientSite.objects.create(client=d.client, name="Annex")
    hidden = d.ticket(2, site=elsewhere)
    other = d.ticket(3, site=None, client=d.other)
    own = d.ticket(4, site=elsewhere, created_by=d.portal, channel="portal")
    restricted = d.ticket(5, category=d.restricted, created_by=d.portal, channel="portal")
    assert [r["number"] for r in read(d.portal, "portal_search_tickets")["items"]] == [
        own.number,
        allowed.number,
    ]
    for number in [hidden.number, other.number, restricted.number, "REQ-000099"]:
        with pytest.raises(Unavailable):
            read(d.portal, "portal_get_ticket", *ORDINARY, number=number)
    assert not read(d.staff, "search_tickets", number=restricted.number)["items"]
    with pytest.raises(Unavailable):
        read(d.staff, "get_ticket", *ORDINARY, number=restricted.number)
    with pytest.raises(PermissionDenied):
        read(d.portal, "search_tickets")
    with pytest.raises(PermissionDenied):
        read(d.portal, "get_client", client_id=d.client.pk)
    d.access.ends_at = timezone.now() - timedelta(days=1)
    d.access.save()
    for name, args in [
        ("portal_get_ticket", {"number": own.number}),
        ("portal_search_tickets", {}),
        ("portal_service_menu", {}),
    ]:
        with pytest.raises(Unavailable):
            read(d.portal, name, **args)


def test_staff_scope_is_live_for_tickets_and_directory(desk):
    d = desk
    ticket = d.ticket(1)
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    assert not read(d.staff, "search_clients")["items"]
    assert not read(d.staff, "search_tickets")["items"]
    with pytest.raises(Unavailable):
        read(d.staff, "get_client", client_id=d.client.pk)
    with pytest.raises(Unavailable):
        read(d.staff, "get_ticket", number=ticket.number)
    TeamMembership.objects.create(user=d.staff, team=d.team)
    assert read(d.staff, "get_ticket", number=ticket.number)["number"] == ticket.number
    assert [r["name"] for r in read(d.staff, "search_clients")["items"]] == [d.client.name]
    d.staff.groups.clear()
    with pytest.raises(PermissionDenied):
        read(d.staff, "get_ticket", number=ticket.number)


def test_directory_contact_details_and_text_are_independent(desk):
    d = desk
    page = read(d.staff, "search_clients", query="office", limit=1)
    assert page["items"][0]["name"] == d.other.name and page["next_offset"] == 1
    result = read(d.staff, "search_clients", query="ex01")
    client = result["items"][0]
    assert client["name"] == d.client.name
    args = {"client_id": client["client_id"]}
    facts = read(d.staff, "get_client", **args)
    assert facts == {
        **client,
        "sites": [{"name": d.site.name, "code": "", "active": True, "url": client["url"]}],
    }
    contacts = read(d.staff, "get_client", "contacts", **args)
    assert contacts["contacts"][0]["name"] == d.contact.name
    assert contacts["sites"][0]["phone"] == d.site.phone
    assert contacts["email"] == d.client.email and "notes" not in contacts
    text = read(d.staff, "get_client", "text", **args)
    assert text["sites"][0]["instructions"] == d.site.instructions
    assert text["notes"] == d.client.notes and "contacts" not in text and "phone" not in text
    assert read(d.staff, "get_client", sites_offset=1, **args)["sites"] == []


def test_conversation_and_complaint_follow_page_visibility(desk):
    d = desk
    ticket = d.ticket(
        1,
        contact=d.contact,
        reported_by="Caller",
        is_complaint=True,
        resolution_summary="Delivered",
        client_reference="Reference",
    )
    ComplaintReview.objects.create(request=ticket, rationale="Decision", findings="Review details")
    ticket.entries.create(kind="reply", author=d.staff, body="Please confirm")
    ticket.entries.create(kind="reply", author=d.portal, body="Confirmed")
    ticket.entries.create(kind="note", author=d.staff, body="For staff")
    ticket.entries.create(
        kind="event", author=d.staff, event_action="created", event_data={"hidden": "Event"}
    )
    ticket.entries.create(
        kind="reply",
        author=d.staff,
        body="Withdrawn",
        withdrawn_at=timezone.now(),
        withdrawn_by=d.staff,
        withdrawal_reason="Correction",
    )
    facts = read(d.staff, "get_ticket", number=ticket.number)
    assert (
        not {"subject", "entries", "resolution", "contact", "complaint", "client_reference"}
        & facts.keys()
    )
    contact = read(d.staff, "get_ticket", "contacts", number=ticket.number)
    assert contact["contact"]["name"] == d.contact.name and contact["reported_by"] == "Caller"
    assert "entries" not in contact
    staff = read(d.staff, "get_ticket", "text", number=ticket.number)
    assert staff["complaint"]["findings"] == "Review details" and staff["resolution"] == "Delivered"
    assert [r["body"] for r in staff["entries"]] == [
        "Please confirm",
        "Confirmed",
        "For staff",
        "Withdrawn",
    ]
    assert staff["entries"][-1]["withdrawn"]
    portal = read(d.portal, "portal_get_ticket", *ORDINARY, number=ticket.number)
    assert [r["body"] for r in portal["entries"]] == ["Please confirm", "Confirmed"]
    assert portal["entries"][1]["from"] == "client"
    assert portal["category"] == d.category.client_label
    assert portal["url"] == ORIGIN + reverse("portal:request-detail", args=[ticket.number])
    assert (
        not {
            "contact",
            "reported_by",
            "resolution",
            "complaint",
            "priority",
            "team",
            "clock",
            "assignee",
        }
        & portal.keys()
    )
    RequestEntry.objects.bulk_create(
        [
            RequestEntry(request=ticket, author=d.staff, kind="note", body=f"Note {i}")
            for i in range(47)
        ]
    )
    page = read(d.staff, "get_ticket", "text", number=ticket.number)
    assert len(page["entries"]) == page["entries_next_offset"] == 50
    end = read(d.staff, "get_ticket", "text", number=ticket.number, entries_offset=50)
    assert len(end["entries"]) == 1 and end["entries"][0]["body"] == "Note 46"
    assert "entries_next_offset" not in end


def test_patient_exclusions_and_form_audience_at_capture_and_now(desk):
    d = desk
    d.staff.user_permissions.add(
        Permission.objects.get(
            codename="view_patient_information", content_type__app_label="accounts"
        )
    )
    ticket = d.ticket(1)
    template = RequestTemplate.objects.create(name="Packing", key="packing", category=d.category)
    filled = FilledForm.objects.create(
        template=template,
        request=ticket,
        template_key=template.key,
        template_name=template.name,
        template_client_label="Packing",
        created_by=d.staff,
    )
    for pos, (label, recorded, current, old_patient, new_patient) in enumerate(
        [
            ("Visible", "client", "shown", False, False),
            ("Staff now", "client", "staff", False, False),
            ("Staff then", "staff", "shown", False, False),
            ("Patient now", "client", "client", False, True),
            ("Patient then", "shown", "client", True, False),
        ]
    ):
        common = dict(label=label, key=f"field-{pos}", kind="short_text", position=pos)
        field = TemplateField.objects.create(
            **common, template=template, audience=current, holds_patient_information=new_patient
        )
        FieldValue.objects.create(
            **common,
            filled_form=filled,
            field=field,
            value=f"{label} answer",
            entered_by=d.staff,
            audience=recorded,
            holds_patient_information=old_patient,
        )
    for user, name, labels in [
        (d.staff, "get_ticket", ["Visible", "Staff now", "Staff then"]),
        (d.portal, "portal_get_ticket", ["Visible"]),
    ]:
        row = read(user, name, *ORDINARY, "patient", number=ticket.number)
        assert [r["label"] for r in row["answers"]] == labels
        assert row["answers"][0]["answer"] == "Visible answer"
        assert "Patient" not in str(row)
        assert "answers" not in read(user, name, number=ticket.number)


def test_external_links_never_include_person_records_or_masks(desk):
    d = desk
    ticket = d.ticket(1)
    system = ExternalSystem.objects.create(
        key="orders", name="Orders", base_url="https://source.example"
    )
    for key, person, shared in [
        ("secret", True, False),
        ("order", False, True),
        ("hidden", False, False),
        ("removed", False, True),
    ]:
        link = ExternalRecordLink.objects.create(
            system=system,
            record_type="patient" if person else "order",
            is_person=person,
            display_label=f"Label {key}",
            identifier=f"Key {key}",
            created_by=d.staff,
            url="" if person else f"https://source.example/{key}",
        )
        extra = {}
        if key == "removed":
            extra = dict(removed_at=timezone.now(), removed_by=d.staff, removal_reason="Duplicate")
        LinkAttachment.objects.create(
            link=link,
            request=ticket,
            added_by=d.staff,
            is_person=person,
            shown_to_client=shared,
            **extra,
        )
        if key == "order":
            LinkAttachment.objects.create(link=link, client=d.client, added_by=d.staff)
    assert "links" not in read(d.staff, "get_ticket", "text", number=ticket.number)
    staff = read(d.staff, "get_ticket", *ORDINARY, "patient", number=ticket.number)
    assert [r["identifier"] for r in staff["links"]] == ["Key order", "Key hidden"]
    assert "secret" not in str(staff)
    assert staff["links"][0]["external_url"] == "https://source.example/order"
    org = read(d.staff, "get_client", "links", client_id=d.client.pk)
    assert org["links"] == staff["links"][:1]
    portal = read(d.portal, "portal_get_ticket", "links", number=ticket.number)
    assert portal["links"] == [
        {"system": "Orders", "label": "Label order", "type": "Order", "url": portal["url"]}
    ]
    system.base_url = "https://changed.example"
    system.save()
    links = read(d.staff, "get_ticket", "links", number=ticket.number)["links"]
    assert all("external_url" not in row for row in links)


def test_menu_as_featured_for_this_organization_and_general_form(desk):
    d = desk
    for name in ("restricted", "other", "featured", "unlisted"):
        template = RequestTemplate.objects.create(
            name=name,
            key=name,
            category=d.restricted if name == "restricted" else d.category,
            featured=name != "unlisted",
            client_label=f"Portal {name}",
            description="Menu copy",
        )
        template.clients.add(d.other if name == "other" else d.client)
    menu = read(d.portal, "portal_service_menu", limit=1)
    assert menu == {
        "items": [
            {
                "service": "Portal featured",
                "url": ORIGIN + reverse("portal_forms:raise", args=["featured"]),
            }
        ],
        "next_offset": 1,
    }
    end = read(d.portal, "portal_service_menu", offset=1)
    assert end["items"][0]["service"] == "Something else" and end["next_offset"] is None
    assert not read(d.portal, "portal_service_menu", offset=2)["items"]
    assert read(d.portal, "portal_service_menu", "text")["items"][0]["description"] == "Menu copy"


def test_portal_menu_uses_current_organization_type_and_never_lists_other_offers(desk):
    def menu():
        return read(desk.portal, "portal_service_menu", "text")["items"]

    general = menu()
    for key, category in [("dispatch", desk.category), ("private", desk.restricted)]:
        RequestTemplate.objects.create(
            name=f"Internal {key}",
            key=key,
            category=category,
            featured=True,
            client_label=f"Portal {key}",
            description=f"Instructions for {key}",
            organization_types=[OrganizationType.EMPLOYER],
        )

    # Reuse the account with its original organization object throughout.
    assert desk.portal.client.organization_type == ""
    assert menu() == general
    Client.objects.filter(pk=desk.client.pk).update(organization_type=OrganizationType.EMPLOYER)
    assert menu() == [
        {
            "service": "Portal dispatch",
            "description": "Instructions for dispatch",
            "url": ORIGIN + reverse("portal_forms:raise", args=["dispatch"]),
        },
        *general,
    ]
    Client.objects.filter(pk=desk.client.pk).update(organization_type=OrganizationType.CONSULTING)
    assert menu() == general


def test_discard_detail_when_category_changes_during_read(desk, monkeypatch):
    from assistants import ticket_tools

    ticket = desk.ticket(1)
    conversation = ticket_tools._conversation

    def recategorize(*args):
        conversation(*args)
        RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)

    monkeypatch.setattr(ticket_tools, "_conversation", recategorize)
    with pytest.raises(Unavailable):
        read(desk.staff, "get_ticket", "text", number=ticket.number)


def test_team_scope_keeps_staff_search_and_lookup_separate_from_portal(desk):
    from teams.models import TeamPolicy

    desk.staff.groups.set([Group.objects.get_or_create(name="technical")[0]])
    own = desk.ticket(1)
    other = desk.ticket(2, team=Team.objects.create(name="Dispatch", slug="dispatch"))
    TeamMembership.objects.create(team=desk.team, user=desk.staff)
    TeamPolicy.objects.create(is_enabled=True)
    page = read(desk.staff, "search_tickets", limit=1)
    assert page["next_offset"] is None
    assert [row["number"] for row in page["items"]] == [own.number]
    with pytest.raises(Unavailable):
        read(desk.staff, "get_ticket", number=other.number)
    assert read(desk.portal, "portal_get_ticket", number=other.number)["number"] == other.number
