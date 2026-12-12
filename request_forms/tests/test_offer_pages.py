"""Set up ticket form offers without opening the client directory to more staff."""

import pytest
from django.urls import reverse

from clients.models import Client, OrganizationType
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy
from request_forms.models import RequestTemplate

pytestmark = pytest.mark.django_db


def edit_data(template, **changes):
    return {
        "name": template.name,
        "category": template.category_id,
        "icon": template.icon,
        "expected_revision": template.revision,
        "is_active": "on",
        "reason": "Review who uses this form",
        **changes,
    }


def test_admin_sets_and_clears_both_offer_lists(client, admin, pickup_category, other_org):
    client.force_login(admin)
    create_url = reverse("request_forms:template-create")
    page = client.get(create_url)
    groups = {
        legend: [field.name for field, _ in fields]
        for legend, fields in page.context["form"].grouped()
    }
    assert groups["Offered to"] == ["organization_types", "clients"]
    assert "offered_in_portal" in groups["Client portal"]
    assert "Leave both lists empty" in page.content.decode()

    response = client.post(
        create_url,
        {
            "name": "Shipping supplies",
            "category": pickup_category.pk,
            "icon": "archive",
            "organization_types": [OrganizationType.PRACTICE, OrganizationType.CONSULTING],
            "clients": [other_org.pk],
        },
    )
    assert response.status_code == 302, response.context["form"].errors
    template = RequestTemplate.objects.get(key="shipping-supplies")
    assert template.organization_types == [OrganizationType.CONSULTING, OrganizationType.PRACTICE]
    assert list(template.clients.all()) == [other_org]
    assert not template.offered_in_portal  # The audience applies to staff-only forms too.

    detail_url = reverse("request_forms:template-detail", args=[template.pk])
    detail = client.get(detail_url).content.decode()
    assert "Offered to" in detail
    assert OrganizationType.PRACTICE.label in detail
    assert OrganizationType.CONSULTING.label in detail
    assert other_org.name in detail
    assert "Every client organization" not in detail

    edit_url = reverse("request_forms:template-edit", args=[template.pk])
    edit = client.get(edit_url).context["form"]
    assert edit["organization_types"].value() == template.organization_types
    assert edit["clients"].value() == [other_org.pk]

    # Native multiselects are omitted when their last value is removed.
    assert client.post(edit_url, edit_data(template)).status_code == 302
    template.refresh_from_db()
    assert template.organization_types == []
    assert not template.clients.exists()
    assert (
        "Every client organization and tickets without an organization"
        in client.get(detail_url).content.decode()
    )


def test_invalid_organization_type_keeps_valid_input(client, admin, pickup_category, other_org):
    client.force_login(admin)
    response = client.post(
        reverse("request_forms:template-create"),
        {
            "name": "Synthetic offer",
            "category": pickup_category.pk,
            "icon": "archive",
            "organization_types": [OrganizationType.UTILITY, "made-up"],
            "clients": [other_org.pk],
        },
    )
    assert response.status_code == 200
    assert response.context["form"].has_error("organization_types", "invalid_choice")
    page = response.content.decode()
    assert "Synthetic offer" in page and other_org.name in page
    assert '<option value="utility" selected' in page
    assert 'aria-describedby="id_organization_types_helptext id_organization_types_error"' in page
    assert not RequestTemplate.objects.filter(key="synthetic-offer").exists()


def test_copy_keeps_organization_types_and_named_organizations(client, admin, pickup, other_org):
    pickup.organization_types = [OrganizationType.UTILITY]
    pickup.save(update_fields=["organization_types"])
    pickup.clients.add(other_org)
    client.force_login(admin)
    url = reverse("request_forms:template-copy", args=[pickup.pk])

    assert "organization types and named organizations" in client.get(url).content.decode()
    response = client.post(url, {"name": "Afternoon pickup"})
    assert response.status_code == 302, response.context["form"].errors
    copy = RequestTemplate.objects.get(key="afternoon-pickup")
    assert copy.organization_types == pickup.organization_types
    assert list(copy.clients.all()) == [other_org]
    assert copy.offered_in_portal
    assert not copy.featured


def test_scoped_admin_can_edit_types_without_replacing_named_list(
    client, admin, pickup, clinic, other_org
):
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    RegionGrant.objects.create(region=region, user=admin, granted_by=admin)
    RegionPolicy.objects.create(is_enabled=True)
    clinic.country = "CA"
    clinic.save(update_fields=["country"])
    matching = Client.objects.create(
        name="Unlisted test utility", country="CA", organization_type=OrganizationType.UTILITY
    )
    pickup.clients.add(clinic, other_org)
    pickup.organization_types = [OrganizationType.UTILITY]
    pickup.save(update_fields=["organization_types"])
    client.force_login(admin)

    edit_url = reverse("request_forms:template-edit", args=[pickup.pk])
    detail_url = reverse("request_forms:template-detail", args=[pickup.pk])
    detail = client.get(detail_url).content.decode()
    edit = client.get(edit_url)
    for body in (detail, edit.content.decode()):
        assert clinic.name in body
        assert OrganizationType.UTILITY.label in body
        assert other_org.name not in body and matching.name not in body
    assert "Some named organizations are outside your access." in detail
    assert "Some organizations are outside your access." in edit.content.decode()
    assert edit.context["form"].fields["clients"].disabled
    assert not edit.context["form"].fields["organization_types"].disabled

    new_types = [OrganizationType.PRACTICE]
    base = edit_data(pickup, organization_types=new_types, offered_in_portal="on", featured="on")
    refused = client.post(edit_url, {**base, "clients": [clinic.pk]})
    assert refused.status_code == 200
    assert refused.context["form"].has_error("clients")
    assert other_org.name not in refused.content.decode()

    assert client.post(edit_url, base).status_code == 302
    pickup.refresh_from_db()
    assert pickup.organization_types == new_types
    assert set(pickup.clients.all()) == {clinic, other_org}

    copy_url = reverse("request_forms:template-copy", args=[pickup.pk])
    copy = client.post(copy_url, {"name": "Scoped copy"})
    assert copy.status_code == 200
    page = copy.content.decode()
    assert "To copy this form, you need access to every named organization." in page
    assert other_org.name not in page
    assert not RequestTemplate.objects.filter(key="scoped-copy").exists()
