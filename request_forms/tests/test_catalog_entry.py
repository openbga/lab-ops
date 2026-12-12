"""A catalog's organization offer follows the ticket across intake and session recovery."""

import pytest
from django.urls import reverse
from django.utils.html import escape

from accounts.models import KeptDraft
from assistants.portal_intake import portal_get_service, portal_raise_ticket
from assistants.schema import Context, Unavailable
from assistants.ticket_tools import _service_menu
from clients.models import ClientContact
from desk.models import ServiceRequest
from desk.tests.test_kept_typing import browser_for, end_open, marker, send
from region_access.models import RegionPolicy
from request_forms import intake as staff
from request_forms.models import Catalog, FieldKind, FilledForm, RequestTemplate
from taxonomy.models import RequestCategory

from .test_capture_consistency import Inputs
from .test_definition_changes import drawn_token, intake
from .test_values import portal_raise

pytestmark = pytest.mark.django_db


def order_form(category, organization, key, label):
    catalog = Catalog.objects.create(key=key, name=f"{label} catalog")
    catalog.clients.add(organization)
    item = catalog.items.create(name=label, unit="box")
    form = RequestTemplate.objects.create(
        key=key, name=f"Order {label}", category=category, featured=True
    )
    form.fields.create(
        key="items", label="Order quantities", kind=FieldKind.ITEMS, required=True, catalog=catalog
    )
    return form, item


@pytest.fixture
def order(group, clinic):
    category = RequestCategory.objects.create(
        parent=group, key="office", name="Office supplies", client_may_raise=True
    )
    return order_form(category, clinic, "paper", "Writing paper")


def quantity(item):
    return f"field-items_{item.pk}"


def section(browser, form, **params):
    return browser.get(reverse("desk:category-guidance"), {"category": form.category_id, **params})


@pytest.mark.parametrize("source", ["client", "site", "contact"])
def test_staff_picker_and_submission_follow_an_authorized_selection(
    agent, clinic, clinic_site, other_org, order, source
):
    form, item = order
    other, other_item = order_form(form.category, other_org, "folders", "File folders")
    contact = ClientContact.objects.create(
        client=clinic, name="Example administrator", email="office@example.invalid"
    )
    choice = {source: {"client": clinic, "site": clinic_site, "contact": contact}[source].pk}
    browser = browser_for(agent)
    empty = section(browser, form)
    assert "Ticket form" not in empty.text
    page = section(browser, form, **choice)
    assert f"{form.name} (selected organizations only)" in page.text
    assert quantity(item) in page.text and other_item.name not in page.text
    assert 'hx-preserve="true"' in page.text
    changed = section(browser, form, client=other_org.pk, request_form=form.pk)
    assert "previous ticket form is unavailable" in changed.text
    assert item.name not in changed.text and other.name in changed.text
    assert "form_definition" not in Inputs(changed).values
    fields = {"request_form": form.pk, "form_definition": drawn_token(page), quantity(item): "4"}
    refused = intake(browser, form.category, **choice, **fields, subject="")
    assert Inputs(refused).values[quantity(item)] == "4"
    assert other_item.name not in refused.text
    assert intake(browser, form.category, **choice, **fields).status_code == 302
    assert FilledForm.objects.get().request.client == clinic


@pytest.mark.parametrize("inactive", [False, True])
def test_staff_cannot_open_or_redisplay_a_catalog_outside_the_directory(
    agent, clinic, clinic_site, order, inactive
):
    form, item = order
    browser = browser_for(agent)
    token = drawn_token(section(browser, form, client=clinic.pk))
    if inactive:
        clinic.is_active = False
        clinic.save(update_fields=["is_active"])
    else:
        RegionPolicy.objects.create(is_enabled=True)
    for choice in ({"client": clinic.pk}, {"site": clinic_site.pk}, {}):
        page = section(browser, form, request_form=form.pk, **choice)
        assert item.name not in page.text and quantity(item) not in page.text
        refused = intake(
            browser,
            form.category,
            request_form=form.pk,
            form_definition=token,
            **choice,
            **{quantity(item): "123"},
        )
        assert refused.status_code == 200 and escape(staff.NOT_OFFERED) in refused.text
        assert item.name not in refused.text and token not in refused.text
    assert not ServiceRequest.objects.exists()


def test_catalog_withdrawn_while_another_field_is_invalid(
    agent, clinic, other_org, order, monkeypatch
):
    form, item = order
    browser = browser_for(agent)
    token = drawn_token(section(browser, form, client=clinic.pk))
    validate = staff.Intake.is_valid

    def withdraw(intake):
        result = validate(intake)
        item.catalog.clients.set([other_org])
        return result

    monkeypatch.setattr(staff.Intake, "is_valid", withdraw)
    page = intake(
        browser,
        form.category,
        request_form=form.pk,
        client=clinic.pk,
        subject="",
        form_definition=token,
        **{quantity(item): "4"},
    )
    assert page.status_code == 200 and escape(staff.NOT_OFFERED) in page.text
    assert token not in page.text and item.name not in page.text
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize("withdraw", ["before-keep", "before-return", "never"])
def test_kept_site_choice_rechecks_catalog_before_saving_or_restoring(
    agent, clinic_site, other_org, order, withdraw
):
    form, item = order
    browser = browser_for(agent)
    token, names, _ = marker(section(browser, form, site=clinic_site.pk))
    assert quantity(item) in names
    end_open(agent)
    if withdraw == "before-keep":
        item.catalog.clients.set([other_org])
    values = {
        "category": str(form.category_id),
        "request_form": str(form.pk),
        "site": str(clinic_site.pk),
        "subject": "Office restock",
        quantity(item): "17",
    }
    assert send(browser, token, values) == 1
    assert (quantity(item) in KeptDraft.objects.get().values) == (withdraw != "before-keep")
    if withdraw == "before-return":
        item.catalog.clients.set([other_org])
    browser.force_login(agent)
    page = browser.get(reverse("desk:request-create"))
    assert "Office restock" in page.text
    if withdraw == "never":
        assert Inputs(page).values[quantity(item)] == "17"
    else:
        assert item.name not in page.text and quantity(item) not in page.text


def test_portal_repeat_and_assistant_lose_access_when_the_catalog_changes(
    portal_user, other_org, order
):
    form, item = order
    ticket = portal_raise(portal_user, form, {"items": {item.pk: 4}})
    browser = browser_for(portal_user)
    url = reverse("portal_forms:raise", args=[form.key])
    again = {"again": ticket.number}
    page = browser.get(url, again)
    assert Inputs(page).values[quantity(item)] == "4"
    context = Context(portal_user, frozenset(), connection_id=1)
    args = {"service_key": form.key}
    service = portal_get_service(context, args).data
    assert [row["name"] for row in service["items"]] == [item.name]
    item.catalog.clients.set([other_org])
    assert url not in browser.get(reverse("portal_forms:choose")).text
    assert browser.get(url).status_code == browser.get(url, again).status_code == 404
    response = browser.post(url, {"form_definition": drawn_token(page), quantity(item): "8"})
    assert response.status_code == 302 and response.url == reverse("portal_forms:choose")
    menu = _service_menu(context, {"offset": 0, "limit": 20})
    assert all(row["service"] != form.name for row in menu.data)
    with pytest.raises(Unavailable):
        portal_get_service(context, args)
    with pytest.raises(Unavailable):
        portal_raise_ticket(
            context,
            {
                **args,
                "expected_definition": service["expected_definition"],
                "answers": {"items": {str(item.pk): 8}},
            },
        )
    assert ServiceRequest.objects.count() == 1


@pytest.mark.parametrize("role", ["portal", "staff", "correction"])
def test_failed_submission_never_redraws_an_old_catalog_after_the_field_moves(
    agent, clinic, portal_user, other_org, order, role, monkeypatch
):
    from request_forms.forms import CorrectionForm, PortalRaiseForm

    form, item = order
    spare = item.catalog.items.create(name="Unordered stationery")
    replacement = Catalog.objects.create(key="new", name="New office catalog")
    browser = browser_for(portal_user if role == "portal" else agent)
    if role == "correction":
        ticket = portal_raise(portal_user, form, {"items": {item.pk: 4}})
        url = reverse("request_details:edit", args=[ticket.number])
        page = browser.get(url)
        cls = CorrectionForm
    elif role == "portal":
        url = reverse("portal_forms:raise", args=[form.key])
        page = browser.get(url)
        cls = PortalRaiseForm
    else:
        page = section(browser, form, client=clinic.pk)
        cls = staff.Intake

    assert spare.name in page.text
    data = Inputs(page).values
    validate = cls.is_valid

    def move_and_withdraw(instance):
        result = validate(instance)
        item.catalog.clients.set([other_org])
        form.fields.update(catalog=replacement)
        return result

    monkeypatch.setattr(cls, "is_valid", move_and_withdraw)
    data[quantity(item)] = "not a number"
    if role == "staff":
        response = intake(browser, form.category, client=clinic.pk, request_form=form.pk, **data)
    else:
        response = browser.post(url, data)
    assert spare.name not in response.text and quantity(spare) not in response.text
    if role == "correction":
        assert response.status_code == 200
        assert item.name in response.text and Inputs(response).values[quantity(item)] == "4"
        assert ticket.filled_form.values.count() == 1
    elif role == "staff":
        assert response.status_code == 200 and escape(staff.NOT_OFFERED) in response.text
    else:
        assert response.status_code == 302 and response.url == reverse("portal_forms:choose")
