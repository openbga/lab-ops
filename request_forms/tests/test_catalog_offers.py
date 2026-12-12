"""Office supply offers in the service menu, at capture and on earlier tickets."""

import pytest
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction

from clients.models import OrganizationType
from core.models import AuditEvent
from desk.models import EntryKind, ServiceRequest
from request_forms import definition, selectors, services
from request_forms.forms import CorrectionForm
from request_forms.models import Audience, Catalog, FieldKind, FieldValue, RequestTemplate
from taxonomy.models import RequestCategory

from .test_capture_consistency import other_connection
from .test_values import current, portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def order_form(category, key, name, catalog):
    form = RequestTemplate.objects.create(category=category, key=key, name=name, featured=True)
    form.fields.create(
        key="items", label="Office items", kind=FieldKind.ITEMS, catalog=catalog, required=True
    )
    form.fields.create(key="note", label="Desk", kind=FieldKind.SHORT_TEXT)
    return form


@pytest.fixture
def paper(group, logistics):
    category = RequestCategory.objects.create(
        key="office",
        name="Office supplies",
        parent=group,
        default_team=logistics,
        client_may_raise=True,
    )
    catalog = Catalog.objects.create(key="paper", name="Stationery")
    item = catalog.items.create(name="Copy paper", code="A4", unit="ream", max_quantity=8)
    return order_form(category, "paper", "Paper", catalog), item


def test_each_form_requires_its_catalog_and_its_own_offer(
    paper, clinic, other_org, portal_user, outsider, django_assert_num_queries
):
    form, item = paper
    category = form.category
    other = Catalog.objects.create(key="labels", name="Labels")
    labels = order_form(category, "labels", "Labels", other)
    item.catalog.clients.add(clinic)
    other.clients.add(other_org)
    # An organization can qualify by type or by name but still needs every active catalog.
    clinic.organization_type = OrganizationType.EMPLOYER
    clinic.save(update_fields=["organization_type"])
    form.organization_types = [OrganizationType.EMPLOYER]
    form.save(update_fields=["organization_types"])
    form.clients.add(other_org)
    defn = definition.read(form)
    assert defn.offered_to_some and services.offered_in(defn, clinic)
    for unknown in (None, 0, selectors.ANY_ORGANIZATION, other_org):
        assert not services.offered_in(defn, unknown)
    assert not selectors.staff_templates(category).exists()
    assert not selectors.staff_templates(category, 0).exists()
    with django_assert_num_queries(1):
        assert list(selectors.portal_menu(portal_user)) == [form]
    with django_assert_num_queries(1):
        assert list(selectors.staff_templates(category, other_org)) == [labels]
    assert list(selectors.portal_templates(outsider)) == [labels]

    # Optional staff fields also gate the whole form. Inactive fields and retired catalogs do not.
    extra = form.fields.create(
        key="labels", label="Labels", audience=Audience.STAFF, kind=FieldKind.ITEMS, catalog=other
    )
    assert not selectors.portal_templates(portal_user).exists()
    assert not services.offered_in_portal(definition.read(form), portal_user)
    other.clients.add(clinic)
    assert list(selectors.staff_templates(category, clinic)).count(form) == 1
    other.clients.remove(clinic)
    extra.is_active = False
    extra.save(update_fields=["is_active"])
    assert list(selectors.portal_menu(portal_user)) == [form]
    extra.is_active = True
    extra.save(update_fields=["is_active"])
    other.is_active = False
    other.save(update_fields=["is_active"])
    assert services.offered_in_portal(definition.read(form), portal_user)
    assert services.offered_to(form, clinic)
    clinic.organization_type = ""
    clinic.save(update_fields=["organization_type"])
    assert not services.offered_in(definition.read(form), clinic)
    assert not services.offered_to(form, clinic)


def test_capture_refuses_wrong_organization_before_quantity_validation(
    paper, agent, clinic, other_org, outsider
):
    form, item = paper
    item.catalog.clients.add(clinic)
    values = {"items": {item.pk: 9}}
    for client in (None, other_org):
        with pytest.raises(ValidationError) as refused:
            staff_raise(agent, form, values, client=client)
        assert refused.value.code == "not_offered" and item.name not in str(refused.value)
        with pytest.raises(ValidationError, match="offered only"):
            staff_raise(agent, form, {}, details_not_known=True, client=client)
    with pytest.raises(services.OfferWithdrawn):
        portal_raise(outsider, form, values)
    assert not ServiceRequest.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()
    ticket = staff_raise(agent, form, {"items": {item.pk: 2}}, client=clinic)
    assert current(ticket)["items"].value[0]["quantity"] == 2


def test_membership_is_signed_even_if_revision_and_eligibility_stay_the_same(
    paper, agent, clinic, other_org
):
    form, item = paper
    item.catalog.clients.add(clinic)
    old = definition.read(form)
    item.catalog.clients.add(other_org)
    assert not services.offered_in(old, other_org)
    assert services.offered_in(definition.read(form), other_org)
    with pytest.raises(ValidationError) as refused:
        services.create_request_with_form(
            actor=agent,
            template=form,
            expected_definition=old.token,
            client=clinic,
            first_entry_kind=EntryKind.NOTE,
            channel="phone",
            values={"items": {item.pk: 1}},
        )
    assert services.is_form_changed(refused.value)
    assert not ServiceRequest.objects.exists()
    item.catalog.clients.remove(other_org)
    assert definition.unchanged(form, old.token)


def correct(ticket, agent, **values):
    rows = current(ticket)
    return services.correct_values(
        request=ticket,
        actor=agent,
        expected_definition=definition.read_for_correction(ticket.filled_form).token,
        values=values,
        expected={key: row.pk for key, row in rows.items()},
        reason="Correct the office request",
    )


@pytest.mark.parametrize("move_field", [False, True])
def test_only_recorded_lines_and_labels_survive_a_withdrawn_offer(
    paper, agent, portal_user, other_org, move_field
):
    form, item = paper
    ticket = portal_raise(portal_user, form, {"items": {item.pk: 3}})
    old = current(ticket)["items"]
    if move_field:
        replacement = Catalog.objects.create(key="new", name="New supplies")
        replacement.items.create(name="Pencils")
        form.fields.filter(key="items").update(catalog=replacement)
    stale = definition.read_for_correction(ticket.filled_form)
    item.catalog.clients.add(other_org)
    assert selectors.catalog_access_changed(stale, ticket.client_id)
    assert not selectors.catalog_access_changed(
        definition.read_for_correction(ticket.filled_form), ticket.client_id
    )
    with pytest.raises(ValidationError) as refused:
        services.correct_values(
            actor=agent,
            request=ticket,
            expected_definition=stale.token,
            values={"note": "Desk 7"},
            expected={},
            reason="Specify desk",
        )
    assert services.is_form_changed(refused.value)
    item.catalog.items.filter(pk=item.pk).update(
        name="Private stationery", search_words="Restricted labels", max_quantity=1
    )
    new = item.catalog.items.create(name="Private envelopes")
    widget = str(CorrectionForm(ticket.filled_form, user=agent)["field-items"])
    assert "Copy paper" in widget and "No longer offered" in widget
    assert "Private" not in widget and "Restricted labels" not in widget
    assert ("Pencils" in widget) == move_field
    forged = CorrectionForm(
        ticket.filled_form,
        {
            "form_definition": definition.read_for_correction(ticket.filled_form).token,
            "seen_items": str(old.pk),
            f"field-items_{new.pk}": "1",
            "field-note": "Desk 7",
        },
        user=agent,
    )
    assert not forged.is_valid() and "field-items" in forged.errors
    assert correct(ticket, agent, note="Desk 7") == ["note"]
    assert current(ticket)["items"].pk == old.pk
    for items in ({new.pk: 1}, {item.pk: 4}, {item.pk: 2, str(item.pk): 2}):
        with pytest.raises(ValidationError) as exc:
            correct(ticket, agent, items=items)
        assert "Private" not in str(exc.value)
    assert correct(ticket, agent, items={item.pk: 2}) == ["items"]
    changed = current(ticket)["items"]
    assert changed.value == [{**old.value[0], "quantity": 2}]
    assert changed.replaces_id == old.pk
    assert FieldValue.objects.get(pk=old.pk).value == old.value
    with pytest.raises(ValidationError):
        correct(ticket, agent, items={item.pk: 3})
    assert correct(ticket, agent, items={}) == ["items"]
    with pytest.raises(ValidationError):
        correct(ticket, agent, items={item.pk: 1})
    if not move_field:
        assert not selectors.staff_values(ticket, agent).missing
        assert selectors.repeat_values(form, portal_user, ticket.number) is None


def test_withdrawn_items_do_not_reveal_hidden_answers(paper, capable, portal_user, other_org):
    form, item = paper
    ticket = portal_raise(portal_user, form, {"items": {item.pk: 3}})
    form.fields.filter(key="items").update(holds_patient_information=True)
    item.catalog.clients.add(other_org)
    widget = str(CorrectionForm(ticket.filled_form, user=capable)["field-items"])
    assert item.name not in widget and f"field-items_{item.pk}" not in widget
    with pytest.raises(ValidationError) as exc:
        correct(ticket, capable, items={item.pk: 4})
    assert item.name not in str(exc.value) and "at most" not in str(exc.value)


@pytest.mark.django_db(transaction=True)
def test_assignment_waits_for_intake_and_correction(
    paper, clinic, portal_user, agent, admin, other_org
):
    form, item = paper
    item.catalog.clients.add(clinic)

    def withdraw():
        return other_connection(
            lambda: services.update_catalog(
                actor=admin,
                catalog_id=item.catalog_id,
                clients=[other_org],
                expected_revision=item.catalog.revision,
                reason="Change the office offer",
            )
        )

    # Read page tokens outside the transactions to test the writes' own locks.
    token = definition.token(form)
    with transaction.atomic():
        ticket = services.create_request_with_form(
            actor=portal_user,
            template=form,
            expected_definition=token,
            values={"items": {item.pk: 1}},
            first_entry_kind=EntryKind.REPLY,
            channel="portal",
        )
        with pytest.raises(OperationalError) as blocked:
            withdraw()
        assert blocked.value.__cause__.sqlstate == "55P03"
    token = definition.read_for_correction(ticket.filled_form).token
    with transaction.atomic():
        services.correct_values(
            actor=agent,
            request=ticket,
            expected_definition=token,
            values={"items": {item.pk: 2}},
            expected={"items": current(ticket)["items"].pk},
            reason="Correct the quantity",
        )
        with pytest.raises(OperationalError) as blocked:
            withdraw()
        assert blocked.value.__cause__.sqlstate == "55P03"
    withdraw()
    assert not services.offered_to(form, clinic)
    assert current(ticket)["items"].value[0]["quantity"] == 2
