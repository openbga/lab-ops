"""A portal assistant can use only the ordinary fields its service menu offers."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from assistants.models import Disclosure
from assistants.portal_intake import SERVICE, portal_raise_ticket
from assistants.schema import Context, Unavailable
from clients.models import ClientSite, PortalAccess
from core.models import AuditEvent
from desk.models import AuthorCapacity, Channel, EntryKind, ServiceRequest
from request_forms.models import CatalogItem, FieldKind, FieldValue, TemplateField
from request_forms.services import create_request_with_form

from .conftest import PATIENT_SENTINEL, definition_of

pytestmark = pytest.mark.django_db


def context(user, *classes):
    return Context(user, frozenset((Disclosure.FACTS, *classes)), connection_id=42)


def lookup(user, form, *classes, **offsets):
    actor = context(user, *classes)
    args = {"service_key": form.key, **offsets}
    SERVICE.validator.validate(args)
    result = SERVICE.handler(actor, args)
    data, sent = SERVICE.project(result, actor.classes)
    assert result.record == form and result.data == data
    assert set(sent) <= actor.classes
    return data


def arguments(form, **extra):
    return {
        "service_key": form.key,
        "expected_definition": definition_of(form),
        "answers": {"count": "1"},
        **extra,
    }


@pytest.fixture
def service_form(pickup):
    pickup.fields.filter(key="count").update(whole_number=False, max_value=10)
    for key, kind in (
        ("where", FieldKind.SHORT_TEXT),
        ("notes", FieldKind.LONG_TEXT),
        ("day", FieldKind.DATE),
        ("time", FieldKind.TIME),
        ("collect", FieldKind.YES_NO),
        ("confirm", FieldKind.CONFIRMATION),
        ("days", FieldKind.MULTIPLE_CHOICE),
        ("section", FieldKind.HEADING),
    ):
        pickup.fields.create(
            key=key,
            label=key.title(),
            kind=kind,
            choices=["Monday", "Friday"] if key == "days" else [],
        )
    return pickup


def test_service_questions_and_items_follow_the_definition(portal_user, service_form, catalog):
    service_form.instructions = "Choose the collection time."
    service_form.save()
    service_form.fields.filter(key="count").update(help_text="Number of boxes.")
    service_form.fields.filter(key="time").update(is_active=False)
    row = lookup(portal_user, service_form)
    assert row["expected_definition"] == definition_of(service_form)
    assert not row["portal_required"] and "instructions" not in row
    assert row["label"] == service_form.portal_label
    assert "patient" not in str(row).lower()
    fields = {field["key"]: field for field in row["fields"]}
    assert set(fields) == {
        "count",
        "ready-at",
        "handling",
        "items",
        "where",
        "notes",
        "day",
        "collect",
        "confirm",
        "days",
    }
    assert fields["count"] == {
        "key": "count",
        "kind": "number",
        "label": "Number of coolers",
        "required": True,
        "min_value": "1.0000",
        "max_value": "10.0000",
        "decimal_places": 4,
        "max_digits": 14,
    }
    assert fields["handling"]["choices"] == ["Room temperature", "Frozen"]
    assert fields["days"]["choices"] == ["Monday", "Friday"]
    assert fields["where"]["max_length"] == 200 and fields["notes"]["max_length"] == 4000
    assert [item["name"] for item in row["items"]] == ["Transport bags", "Shipping box"]
    assert row["items"][0] == {
        "field_key": "items",
        "item_id": catalog.items.get(code="TEST-BAG").pk,
        "name": "Transport bags",
        "code": "TEST-BAG",
        "unit": "pack",
        "max_quantity": 9999,
    }
    assert row["items"][1]["max_quantity"] == 5
    text = lookup(portal_user, service_form, Disclosure.TEXT)
    assert text["instructions"] == service_form.instructions
    assert next(q for q in text["fields"] if q["key"] == "count")["help_text"] == "Number of boxes."
    assert "patient" not in str(text).lower()


def test_lookup_pages_each_list_independently(portal_user, pickup, catalog, clinic):
    TemplateField.objects.bulk_create(
        [
            TemplateField(
                template=pickup, key=f"box-{n}", label=f"Box {n}", kind=FieldKind.SHORT_TEXT
            )
            for n in range(51)
        ]
    )
    CatalogItem.objects.bulk_create(
        [CatalogItem(catalog=catalog, name=f"Box {n}") for n in range(51)]
    )
    ClientSite.objects.bulk_create(
        [ClientSite(client=clinic, name=f"Office {n}") for n in range(51)]
    )
    first = lookup(portal_user, pickup)
    assert first["site_required"]
    more = lookup(portal_user, pickup, fields_offset=50, items_offset=50, sites_offset=50)
    assert more["site_required"]
    assert first["expected_definition"] == more["expected_definition"]
    for name, count in (("fields", 5), ("items", 3), ("sites", 1)):
        assert first[f"{name}_next_offset"] == len(first[name]) == 50
        assert len(more[name]) == count and f"{name}_next_offset" not in more
        assert not any(row in first[name] for row in more[name])


def test_exact_answers_open_a_portal_ticket_with_normal_defaults(portal_user, service_form):
    form = lookup(portal_user, service_form)
    item = form["items"][0]["item_id"]
    answers = {
        "count": "9.2345",
        "ready-at": "2026-12-11T14:30",
        "day": "2026-12-11",
        "time": "09:15",
        "collect": False,
        "confirm": True,
        "days": ["Friday", "Monday"],
        "handling": "Frozen",
        "items": {str(item): 9999},
        "where": " Office ",
        "notes": "Box 1",
    }
    ticket, entry = portal_raise_ticket(
        context(portal_user),
        {key: form[key] for key in ("service_key", "expected_definition")} | {"answers": answers},
    )
    assert ticket.client == portal_user.client and ticket.created_by == portal_user
    assert ticket.channel == Channel.PORTAL and ticket.category == service_form.category
    assert ticket.subject == "Request a pickup"
    assert entry.kind == EntryKind.REPLY and entry.request == ticket
    assert entry.author == portal_user and entry.author_capacity == AuthorCapacity.CLIENT
    assert entry.body == "Details are in the form “Request a pickup”."
    stored = dict(
        FieldValue.objects.filter(filled_form__request=ticket).values_list("key", "value")
    )
    assert stored == {
        **answers,
        "ready-at": "2026-12-11 14:30",
        "days": ["Monday", "Friday"],
        "where": "Office",
        "items": [
            {
                "item": item,
                "code": "TEST-BAG",
                "name": "Transport bags",
                "unit": "pack",
                "quantity": 9999,
            }
        ],
    }
    for action in ("request.created", "entry.added", "request_form.filled"):
        event = AuditEvent.objects.get(action=action)
        assert event.actor == portal_user and "9.2345" not in str(event.after)
        if action != "request_form.filled":
            assert event.after["assistant_connection_id"] == 42


def test_invalid_json_and_out_of_range_answers_are_refused(portal_user, service_form, catalog):
    box = str(catalog.items.get(name="Shipping box").pk)
    retired = str(catalog.items.get(is_active=False).pk)
    args = arguments(service_form)
    invalid = {
        "count": [None, True, 1, 1.25, "", "0.9999", "10.0001", "1.00001", "1e999999999", "NaN"],
        "where": [True, 7, " " * 201],
        "notes": [[], "a" * 4001],
        "day": ["2026-02-29", "12/11/2026", 20261211],
        "time": ["24:00", "10:11:12"],
        "ready-at": ["2026-12-11T13:15Z", "2026-11-31T00:00", "2026-11-10T00:00:01"],
        "collect": [1, 0, "no", None],
        "confirm": [1, 0, "yes"],
        "handling": ["", "Unknown", ["Frozen"]],
        "days": ["Friday", ["Monday", "Monday"], ["Thursday"], [False], [{}]],
        "items": [
            [],
            {retired: 1},
            {"0" + box: 1},
            {"1 ": 1},
            *({box: q} for q in (0, -1, 1.0, True, "1", 6, 10000)),
        ],
    }
    for key, values in invalid.items():
        for value in values:
            with pytest.raises(ValidationError) as error:
                portal_raise_ticket(
                    context(portal_user), {**args, "answers": {"count": "2", key: value}}
                )
            assert error.value.code == "invalid_answers"
    assert not ServiceRequest.objects.exists()


def test_hidden_keys_even_blank_and_missing_answers_fail(portal_user, pickup, catalog):
    catalog.is_active = False
    catalog.save()
    pickup.fields.filter(key="handling").update(is_active=False)
    pickup.fields.create(key="section", label="Heading", kind=FieldKind.HEADING)
    args = arguments(pickup)
    for key in ("tracking", "courier", "handling", "patient", "section", "unknown", "items"):
        with pytest.raises(ValidationError) as error:
            portal_raise_ticket(context(portal_user), {**args, "answers": {"count": "2", key: ""}})
        assert error.value.code == "invalid_answers" and key not in str(error.value)
    for answers in ({}, {"count": "1.2"}, {"count": "1", "patient": PATIENT_SENTINEL}):
        with pytest.raises(ValidationError) as error:
            portal_raise_ticket(context(portal_user), {**args, "answers": answers})
        assert error.value.code == "invalid_answers" and PATIENT_SENTINEL not in str(error.value)
    assert not ServiceRequest.objects.exists()


def test_required_marked_field_directs_to_portal_without_answers(portal_user, pickup):
    pickup.fields.filter(key="patient").update(required=True)
    result = lookup(portal_user, pickup, Disclosure.TEXT)
    assert result["portal_required"] and result["url"].endswith("/portal/forms/pickup/")
    assert set(result) == {"url", "service_key", "label", "portal_required"}
    with pytest.raises(ValidationError) as error:
        portal_raise_ticket(context(portal_user), arguments(pickup))
    assert error.value.code == "portal_required"
    assert not ServiceRequest.objects.exists()


def test_menu_and_form_write_check_organization_and_access(
    pickup, clinic, portal_user, outsider, agent
):
    pickup.clients.add(clinic)
    args = arguments(pickup)
    for user in (outsider, agent):
        with pytest.raises(Unavailable):
            lookup(user, pickup)
        with pytest.raises(Unavailable):
            portal_raise_ticket(context(user), args)
    PortalAccess.objects.filter(user=portal_user).delete()
    with pytest.raises(Unavailable):
        lookup(portal_user, pickup)
    with pytest.raises(Unavailable):
        portal_raise_ticket(context(portal_user), args)
    assert not ServiceRequest.objects.exists()


def test_only_active_granted_sites_available(portal_user, pickup, clinic_site, other_org):
    other = ClientSite.objects.create(client=other_org, name="Other office")
    inactive = ClientSite.objects.create(client=portal_user.client, name="Old", is_active=False)
    unlisted = ClientSite.objects.create(client=portal_user.client, name="Second office")
    grant = PortalAccess.objects.get(user=portal_user)
    grant.whole_organization = False
    grant.save()
    grant.sites.add(clinic_site)
    row = lookup(portal_user, pickup)
    assert row["site_required"]
    assert row["sites"] == [{"name": "Main office", "site_id": clinic_site.pk, "code": "MAIN"}]
    args = arguments(pickup, subject="Collect boxes", body="Use the side entrance.")
    for extra in ({}, {"site_id": other.pk}, {"site_id": inactive.pk}, {"site_id": unlisted.pk}):
        with pytest.raises(ValidationError) as error:
            portal_raise_ticket(context(portal_user), {**args, **extra})
        assert error.value.code == "invalid_site"
    ticket, entry = portal_raise_ticket(context(portal_user), {**args, "site_id": clinic_site.pk})
    assert ticket.site == clinic_site and ticket.subject == args["subject"]
    assert entry.body == args["body"] and ServiceRequest.objects.count() == 1


def test_form_service_rechecks_menu_visibility_even_with_a_matching_token(portal_user, pickup):
    token = definition_of(pickup)
    pickup.featured = False
    pickup.save()
    assert token == definition_of(pickup)  # A menu setting is outside the signed definition.
    with pytest.raises(Unavailable):
        lookup(portal_user, pickup)
    with pytest.raises(PermissionDenied):
        create_request_with_form(
            actor=portal_user,
            template=pickup,
            expected_definition=token,
            values={"count": "1"},
            assistant_connection_id=42,
            channel=Channel.PORTAL,
            first_entry_kind=EntryKind.REPLY,
        )
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize(
    "change", [{"is_restricted": True}, {"preset": "privacy"}, {"client_may_raise": False}]
)
def test_protected_and_staff_categories_are_unavailable(portal_user, pickup, change):
    category = pickup.category
    for key, value in change.items():
        setattr(category, key, value)
    category.save()
    with pytest.raises(Unavailable):
        lookup(portal_user, pickup)
    with pytest.raises(Unavailable):
        portal_raise_ticket(context(portal_user), arguments(pickup))
    assert not ServiceRequest.objects.exists()


def test_catalog_change_invalidates_an_otherwise_valid_order(portal_user, pickup, catalog):
    box = catalog.items.get(name="Shipping box")
    args = arguments(pickup, answers={"count": "1", "items": {str(box.pk): 1}})
    box.unit = "pack"
    box.save()
    with pytest.raises(ValidationError) as error:
        portal_raise_ticket(context(portal_user), args)
    assert error.value.code == "form_changed"
    assert not ServiceRequest.objects.exists()
