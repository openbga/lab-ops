"""Address edits keep each address independent and leave an attributable history."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from clients import services
from clients.forms import ClientForm, SiteForm
from clients.models import Client, ClientSite
from core import lab_profile
from core.countries import COUNTRIES, country_code
from core.models import AuditEvent, Lab
from locations.forms import LaboratoryForm

pytestmark = pytest.mark.django_db


def test_list_contains_assigned_codes_and_round_trips_all_offered_names():
    assert len(dict(COUNTRIES)) == len(COUNTRIES) == 249
    for code, name in COUNTRIES:
        assert len(code) == 2 and code.isascii() and code.isupper()
        assert country_code(code.lower()) == country_code(f" {name.upper()} ") == code
    assert country_code("NA") == "NA"  # Namibia
    assert country_code("  ") == ""
    assert country_code("ZZ") is None


@pytest.mark.parametrize(
    "form_class,base",
    [
        (ClientForm, {"name": "North"}),
        (SiteForm, {"name": "North", "kind": "office"}),
        (LaboratoryForm, {"name": "West", "code": "WST", "all_regions": "on"}),
    ],
)
def test_address_forms_apply_rules_for_the_submitted_country(form_class, base):
    address = {"state": "Québec", "postal_code": "Example text 01"}
    for country in ("", "US"):
        form = form_class(base | address | {"country": country})
        assert set(form.errors) == {"state", "postal_code"}
        assert form.fields["postal_code"].label == "ZIP code"
    assert "country" in form_class(base | {"country": "ZZ"}).errors
    form = form_class(base | address | {"country": "CA"})
    assert form.is_valid(), form.errors
    assert form.fields["state"].label == "State, province or region"
    assert form.fields["postal_code"].label == "Postal code"
    assert form.instance.address_lines == ["Québec Example text 01", "Canada"]
    fallback = form_class(base | {"country": "CA", "state": "NY", "state_region": "Québec"})
    assert fallback.is_valid() and fallback.cleaned_data["state"] == "Québec"


def test_profile_and_directory_save_independent_addresses_and_show_them_in_scope(
    client, make_user, clinic
):
    lab = Lab.objects.create(name="Example Laboratory")
    admin = make_user("admin", "admin")
    assert lab.country == clinic.country == ""
    assert clinic.address_lines == ["Exampleville, NY"]
    lab_profile.save_identity(actor=admin, values={"country": "GB", "state": "Wales"})
    clinic = services.update_client(
        actor=admin,
        client_id=clinic.pk,
        expected_revision=clinic.revision,
        country="CA",
        state="Ontario",
        reason="Updated address",
    )
    site = services.create_site(
        actor=admin, client_id=clinic.pk, name="South", country="BR", state="São Paulo"
    )
    for action, country in (
        ("lab.profile_changed", "GB"),
        ("client.updated", "CA"),
        ("site.created", "BR"),
    ):
        event = AuditEvent.objects.get(action=action)
        assert event.actor == admin and event.after["country"] == country
        assert not event.before or event.before["country"] == ""
    with pytest.raises(ValidationError, match="US state"):
        services.update_site(
            actor=admin,
            site_id=site.pk,
            expected_revision=site.revision,
            country="",
            reason="Incomplete",
        )
    assert ClientSite.objects.get(pk=site.pk).country == "BR"
    assert not AuditEvent.objects.filter(action="site.updated").exists()
    client.force_login(admin)
    detail = client.get(reverse("clients:client-detail", args=[clinic.pk])).content.decode()
    assert "Canada" in detail and "São Paulo, Brazil" in detail
    assert "United Kingdom" in client.get(reverse("lab-profile", args=[1])).content.decode()
    client.force_login(make_user("viewer", client=clinic))
    portal = client.get(reverse("portal:home")).content.decode()
    assert "Canada" in portal and "United Kingdom" in portal


def test_directory_country_is_explicit_and_state_means_a_us_state(client, make_user, clinic):
    us = Client.objects.create(name="Example US", country="US", state="NY")
    other = Client.objects.create(name="Example other", country="GB", state="NY")
    ClientSite.objects.create(client=clinic, name="Example site", country="GB")
    client.force_login(make_user("reader", "technical"))
    url = reverse("clients:client-list")

    def matches(**filters):
        return set(client.get(url, filters).context["page_obj"])

    assert matches(country="GB") == {other}
    assert matches(country="US") == {us}
    assert matches(state="NY") == {clinic, us}
    assert matches(country="ZZ") == set()
