"""The staff and portal intake paths follow the current organization type."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils.html import escape

from clients.models import Client, ClientContact, OrganizationType
from desk.models import ServiceRequest
from region_access.models import RegionPolicy
from request_forms import portal_views, selectors, services
from request_forms.models import FilledForm, RequestTemplate

from .conftest import PATIENT_SENTINEL
from .test_definition_changes import drawn_token, intake
from .test_values import portal_raise, staff_raise

pytestmark = pytest.mark.django_db


@pytest.fixture
def practice_form(pickup, clinic):
    clinic.organization_type = OrganizationType.PRACTICE
    clinic.save(update_fields=["organization_type"])
    pickup.organization_types = [OrganizationType.PRACTICE]
    pickup.save(update_fields=["organization_types"])
    return pickup


def test_live_offers_use_one_query_and_list_each_form_once(
    practice_form, clinic, other_org, portal_user, outsider, django_assert_num_queries
):
    category = practice_form.category
    universal = RequestTemplate.objects.create(key="general", name="General", category=category)
    mixed = RequestTemplate.objects.create(
        key="mixed",
        name="Mixed",
        category=category,
        organization_types=[OrganizationType.PRACTICE, OrganizationType.UTILITY],
        position=20,
    )
    mixed.clients.add(other_org)
    # A practice qualifies by type, while its named neighbour has no type.
    expected = [universal, practice_form, mixed]
    with django_assert_num_queries(1):
        assert list(selectors.portal_templates(portal_user)) == expected
    with django_assert_num_queries(1):
        assert list(selectors.staff_templates(category, clinic)) == expected
    assert list(selectors.portal_templates(outsider)) == [universal, mixed]
    assert list(selectors.staff_templates(category, other_org.pk)) == [universal, mixed]
    assert list(selectors.portal_menu(portal_user)) == [practice_form]
    assert list(selectors.staff_templates(category, 0)) == [universal]
    assert [t.offered_to_some for t in selectors.staff_templates(category)] == [False, True, True]

    mixed.clients.add(clinic)
    assert list(selectors.portal_templates(portal_user)) == expected
    assert list(selectors.staff_templates(category, clinic)) == expected
    # A cached organization and even querysets built before the change follow the live type.
    portal = selectors.portal_templates(portal_user)
    staff = selectors.staff_templates(category, clinic)
    Client.objects.filter(pk=clinic.pk).update(organization_type="")
    assert list(portal) == list(staff) == [universal, mixed]
    assert not selectors.portal_menu(portal_user).exists()
    mixed.clients.remove(clinic)
    assert list(selectors.portal_templates(portal_user)) == [universal]
    Client.objects.filter(pk=clinic.pk).update(organization_type=OrganizationType.UTILITY)
    assert list(selectors.portal_templates(portal_user)) == [universal, mixed]


def test_type_only_picker_and_staff_submission(client, agent, practice_form, clinic, other_org):
    client.force_login(agent)
    url = reverse("desk:category-guidance")
    query = {"category": practice_form.category_id}
    for selection in ({}, {"client": clinic.pk}):
        page = client.get(url, {**query, **selection})
        assert b"Pickup (selected organizations only)" in page.content
        assert b"Number of coolers" in page.content
    token = drawn_token(page)
    for pk in (other_org.pk, 0):
        assert b"Ticket form" not in client.get(url, {**query, "client": pk}).content
    Client.objects.filter(pk=clinic.pk).update(organization_type=OrganizationType.UTILITY)
    for selection in ({}, {"client": clinic.pk}):
        refusal = intake(
            client,
            practice_form.category,
            request_form=practice_form.pk,
            form_definition=token,
            **selection,
            **{"field-count": "2", "field-courier": "Test route"},
        )
        assert refusal.status_code == 200
        assert escape(services.NOT_OFFERED) in refusal.content.decode()
        assert b"Test route" not in refusal.content and b"Number of coolers" not in refusal.content
    assert not ServiceRequest.objects.exists()


@pytest.mark.parametrize("source", ["site", "contact"])
def test_staff_offer_uses_inherited_organization(
    source, client, agent, practice_form, clinic, clinic_site
):
    record = (
        clinic_site
        if source == "site"
        else ClientContact.objects.create(
            client=clinic, name="Example caller", email="caller@example.invalid"
        )
    )
    client.force_login(agent)
    data = {source: record.pk, "field-count": "2", "request_form": practice_form.pk}
    assert intake(client, practice_form.category, **data).status_code == 302
    assert FilledForm.objects.get().request.client == clinic
    Client.objects.filter(pk=clinic.pk).update(organization_type="")
    refusal = intake(client, practice_form.category, **data)
    assert escape(services.NOT_OFFERED) in refusal.content.decode()
    assert ServiceRequest.objects.count() == 1


def test_capture_checks_live_type_and_requires_an_organization(
    practice_form, clinic, portal_user, agent, other_org
):
    Client.objects.filter(pk=clinic.pk).update(organization_type=OrganizationType.EMPLOYER)
    for organization in (None, clinic):
        with pytest.raises(ValidationError, match="offered only to selected organizations"):
            staff_raise(agent, practice_form, {"count": 3}, client=organization)
    with pytest.raises(PermissionDenied):
        portal_raise(portal_user, practice_form, {"count": 3})
    Client.objects.filter(pk=clinic.pk).update(organization_type=OrganizationType.PRACTICE)
    with pytest.raises(PermissionDenied):
        portal_raise(portal_user, practice_form, {"count": 3}, client=other_org)
    assert not ServiceRequest.objects.exists()


def test_request_again_follows_live_type_and_existing_ticket_keeps_its_answers(
    client, portal_user, practice_form, clinic
):
    record = portal_raise(portal_user, practice_form, {"count": 4})
    client.force_login(portal_user)
    detail = reverse("portal:request-detail", args=[record.number])
    url = reverse("portal_forms:raise", args=[practice_form.key])
    again = {"again": record.number}
    again_link = f'href="{url}?again={record.number}"'.encode()
    assert again_link in client.get(detail).content
    token = drawn_token(client.get(url, again))
    Client.objects.filter(pk=clinic.pk).update(organization_type="")
    assert selectors.repeat_values(practice_form, portal_user, record.number) is None
    assert client.get(url, again).status_code == 404
    assert url.encode() not in client.get(reverse("portal_forms:choose")).content
    refused = client.post(url, {"form_definition": token, "field-count": "5"})
    assert refused.status_code == 302 and refused.url == reverse("portal_forms:choose")
    assert ServiceRequest.objects.count() == 1
    page = client.get(detail)
    assert b"Number of coolers" in page.content and again_link not in page.content


@pytest.mark.parametrize("count", ["2", ""])
def test_portal_withdrawal_during_validation_does_not_redisplay_answers(
    count, client, portal_user, practice_form, clinic, monkeypatch
):
    client.force_login(portal_user)
    url = reverse("portal_forms:raise", args=[practice_form.key])
    token = drawn_token(client.get(url))
    validate = portal_views.PortalRaiseForm.is_valid

    def reclassify(form):
        valid = validate(form)
        Client.objects.filter(pk=clinic.pk).update(organization_type="")
        return valid

    monkeypatch.setattr(portal_views.PortalRaiseForm, "is_valid", reclassify)
    response = client.post(
        url,
        {"form_definition": token, "field-count": count, "field-patient": PATIENT_SENTINEL},
        follow=True,
    )
    assert response.redirect_chain == [(reverse("portal_forms:choose"), 302)]
    assert portal_views.NO_LONGER_OFFERED.encode() in response.content
    assert (
        PATIENT_SENTINEL.encode() not in response.content and token.encode() not in response.content
    )
    assert not ServiceRequest.objects.exists()


def test_type_match_does_not_expand_the_staff_directory(client, agent, practice_form, clinic):
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(agent)
    query = {"category": practice_form.category_id, "client": clinic.pk}
    page = client.get(reverse("desk:category-guidance"), query)
    assert page.status_code == 200 and b"Ticket form" not in page.content
    with pytest.raises(ValidationError, match="Choose an available organization"):
        staff_raise(agent, practice_form, {"count": 3}, client=clinic)


def test_plain_ticket_without_picker_rechecks_offers_before_submission(
    client, agent, practice_form, other_org
):
    client.force_login(agent)
    category = practice_form.category
    query = {"category": category.pk, "client": other_org.pk}
    page = client.get(reverse("desk:category-guidance"), query)
    assert b'name="request_form"' not in page.content
    retry = intake(client, category, client=other_org.pk, subject="")
    assert retry.status_code == 200 and b'name="request_form"' not in retry.content
    assert intake(client, category, client=other_org.pk).status_code == 302
    Client.objects.filter(pk=other_org.pk).update(organization_type=OrganizationType.PRACTICE)
    retry = intake(client, category, client=other_org.pk)
    assert b"Choose a ticket form, or No form." in retry.content
    assert intake(client, category, client=other_org.pk, request_form="").status_code == 302
    assert ServiceRequest.objects.count() == 2 and not FilledForm.objects.exists()


def test_missing_picker_cannot_drop_a_form_after_reclassification(
    client, agent, practice_form, clinic
):
    client.force_login(agent)
    category = practice_form.category
    page = client.get(
        reverse("desk:category-guidance"), {"category": category.pk, "client": clinic.pk}
    )
    Client.objects.filter(pk=clinic.pk).update(organization_type="")
    for data in ({"form_definition": drawn_token(page)}, {"field-count": "2"}):
        response = intake(client, category, client=clinic.pk, **data)
        assert b"Choose a ticket form, or No form." in response.content
    assert not ServiceRequest.objects.exists()
