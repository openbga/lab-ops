"""The directory and its writes follow current countries, active sites and readable tickets."""

from datetime import timedelta

import pytest
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients import services
from clients.models import Client, ClientSite, PortalAccess
from clients.timeline import timeline_page
from core.models import AuditEvent
from dataimport import importing
from desk.models import ServiceRequest
from links.models import ExternalSystem
from links.services import add_link, remove_link
from locations.models import Region, RegionCountry
from region_access.clients import client_readers, staff_clients
from region_access.models import RegionGrant, RegionPolicy
from request_forms import services as form_services
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(make_user):
    user = make_user("north", "admin")
    north = Region.objects.create(name="North")
    RegionCountry.objects.create(region=north, country="CA")
    RegionGrant.objects.create(region=north, user=user, granted_by=user)
    RegionPolicy.objects.create(is_enabled=True)
    return user


@pytest.fixture
def category():
    parent = RequestCategory.objects.create(key="service", name="Service")
    return RequestCategory.objects.create(
        key="pickup", name="Pickup", parent=parent, client_may_raise=True
    )


def test_current_country_and_active_sites_share_the_same_directory(manager, clinic, water):
    visible = staff_clients(manager)
    assert not visible.exists()
    water.country = "CA"
    water.save()
    site = ClientSite.objects.create(client=clinic, country="CA", name="Annex")
    assert set(visible.all()) == {clinic, water}
    services.update_site(
        actor=manager, site_id=site.pk, expected_revision=1, reason="Retired", is_active=False
    )
    assert set(visible.all()) == {water}
    with pytest.raises(ObjectDoesNotExist):
        services.update_site(
            actor=manager, site_id=site.pk, expected_revision=2, reason="Reuse", is_active=True
        )
    Region.objects.update(is_active=False)
    assert not visible.exists()
    Region.objects.update(is_active=True)
    RegionGrant.objects.update(ends_at=timezone.now() - timedelta(days=1))
    assert not visible.exists()
    RegionPolicy.objects.update(is_enabled=False)
    assert set(visible.all()) == {clinic, water}


def test_ticket_access_including_restricted_categories_and_owner_choices(
    client, manager, clinic, category, make_user
):
    worker = make_user("worker", "technical")
    team = Team.objects.create(name="Intake", slug="intake")
    other = Team.objects.create(name="Preparation", slug="preparation")
    TeamMembership.objects.create(team=other, user=worker)
    ticket = ServiceRequest.objects.create(
        team=team,
        client=clinic,
        category=category,
        subject="Test",
        channel="phone",
        created_by=manager,
    )
    assert staff_clients(worker).get() == clinic
    assert not staff_clients(manager).exists()  # No matching region, even as administrator.
    ticket.region = Region.objects.get(name="North")
    ticket.save()
    assert staff_clients(manager).get() == clinic
    client.force_login(manager)
    address = reverse("lookup", args=["role-holders"])
    query = {"owner_for": clinic.pk, "q": "worker"}
    assert client.get(address, query).json()["results"][0]["value"] == str(worker.pk)
    category.is_restricted = True
    category.save()
    assert not staff_clients(worker).exists()
    assert client.get(address, query).json()["results"] == []
    with pytest.raises(ValidationError, match="who can read"):
        services.update_client(
            actor=manager,
            client_id=clinic.pk,
            expected_revision=1,
            reason="New",
            account_owner=worker,
        )
    membership = TeamMembership.objects.create(team=team, user=worker)
    assert staff_clients(worker).get() == clinic
    services.update_client(
        actor=manager, client_id=clinic.pk, expected_revision=1, reason="New", account_owner=worker
    )
    membership.delete()
    assert not staff_clients(worker).exists()
    ticket.region = None
    ticket.save()
    assert not staff_clients(manager).exists()


def test_scoped_list_hidden_parent_and_missing_region_filter(
    client, manager, clinic, water, make_user
):
    clinic.country = "CA"
    clinic.parent = water
    clinic.save()
    hidden = Client.objects.create(name="Outside member", parent=clinic, country="FR")
    other = Client.objects.create(name="Multinational")
    ClientSite.objects.create(client=other, country="CA", name="Annex")
    client.force_login(manager)
    listing = reverse("clients:client-list")
    assert set(client.get(listing).context["page_obj"]) == {clinic, other}
    assert not client.get(listing, {"region": "none"}).context["page_obj"]
    response = client.get(reverse("clients:client-detail", args=[clinic.pk]))
    assert water.name.encode() in response.content and hidden.name.encode() not in response.content
    parent_url = reverse("clients:client-detail", args=[water.pk])
    assert f'href="{parent_url}"'.encode() not in response.content
    assert client.get(parent_url).status_code == 404
    for name in ("clients", "active-clients"):
        results = client.get(reverse("lookup", args=[name])).json()["results"]
        assert {row["value"] for row in results} == {str(clinic.pk), str(other.pk)}
    assert (
        client.get(reverse("lookup", args=["role-holders"]), {"owner_for": water.pk}).status_code
        == 404
    )
    every = make_user("all", "technical")
    RegionGrant.objects.create(user=every, granted_by=manager)
    client.force_login(every)
    response = client.get(reverse("clients:client-detail", args=[clinic.pk]))
    assert f'href="{parent_url}"'.encode() in response.content
    refused = client.post(reverse("clients:client-detail", args=[clinic.pk]), {"name": "Refused"})
    assert refused.status_code == 405
    assert refused["Allow"] == "GET, HEAD"
    assert hidden.name.encode() in response.content
    assert set(client.get(listing, {"region": "none"}).context["page_obj"]) == {water, hidden}


def test_every_directory_route_refuses_organization_outside_access(
    client, manager, clinic, pat, make_user
):
    site = ClientSite.objects.create(client=clinic, name="Sample collection")
    portal = make_user("portal", client=clinic)
    client.force_login(manager)
    for route, extra in [
        ("clients:client-detail", []),
        ("clients:client-timeline", []),
        ("clients:client-edit", []),
        ("clients:contact-create", []),
        ("clients:contact-edit", [pat.pk]),
        ("clients:site-create", []),
        ("clients:site-edit", [site.pk]),
        ("clients:portal-access-edit", [portal.pk]),
        ("link_records:client-link-add", []),
    ]:
        address = reverse(route, args=[clinic.pk, *extra])
        assert client.get(address).status_code == 404, route
        assert (
            client.post(address, {"name": "Refused"}, HTTP_HX_REQUEST="true").status_code == 404
        ), route
    with pytest.raises(Client.DoesNotExist):
        timeline_page(manager, clinic)
    with pytest.raises(Client.DoesNotExist):
        services.set_portal_access(
            actor=manager, user_id=portal.pk, expected_client_id=clinic.pk, whole_organization=True
        )
    with pytest.raises(Client.DoesNotExist):
        services.add_contact(actor=manager, client_id=clinic.pk, name="Refused", phone="555-0102")
    with pytest.raises(Client.DoesNotExist):
        services.create_site(actor=manager, client_id=clinic.pk, name="Acquisition", country="CA")
    with pytest.raises(ObjectDoesNotExist):
        services.update_contact(
            actor=manager, contact_id=pat.pk, expected_revision=1, name="Refused", reason="Change"
        )
    with pytest.raises(Client.DoesNotExist):
        services.update_client(
            actor=manager, client_id=clinic.pk, expected_revision=1, country="CA", reason="Change"
        )
    assert not PortalAccess.objects.exists()
    assert not AuditEvent.objects.filter(actor=manager).exists()


def test_duplicate_code_error_does_not_identify_an_inactive_client_outside_access(
    client, manager, water
):
    water.is_active = False
    water.save()
    client.force_login(manager)
    refused = client.post(
        reverse("clients:client-create"),
        {"name": "Example North", "country": "CA", "account_number": "ExWater"},
    )
    assert refused.status_code == 200
    assert "account_number" in refused.context["form"].errors
    assert water.name.encode() not in refused.content
    assert water.account_number.encode() not in refused.content


def test_new_organization_owner_and_parent_follow_the_proposed_address(
    client, manager, make_user, water
):
    client.force_login(manager)
    url = reverse("clients:client-create")
    for code in ("", "US"):
        refused = client.post(url, {"name": "Refused", "country": code})
        assert "country" in refused.context["form"].errors
    outsider = make_user("outside", "technical")
    for target in ({"parent": water.pk}, {"account_owner": outsider.pk}):
        refused = client.post(url, {"name": "Refused", "country": "CA", **target})
        assert target.keys() <= refused.context["form"].errors.keys()
    assert not Client.objects.filter(name="Refused").exists()
    with pytest.raises(ValidationError, match="you can open"):
        services.create_client(actor=manager, name="Refused", country="CA", parent=water)
    assert (
        client.post(
            url, {"name": "Added", "country": "CA", "account_owner": manager.pk}
        ).status_code
        == 302
    )
    added = Client.objects.get(name="Added")
    assert added.account_owner == manager
    assert not User.objects.filter(client_readers(added.pk, "US"), pk=manager.pk).exists()
    change = client.post(
        reverse("clients:client-edit", args=[added.pk]),
        {
            "name": added.name,
            "country": "US",
            "is_active": "on",
            "expected_revision": 1,
            "reason": "Moved",
            "account_owner": manager.pk,
        },
    )
    assert change.url == reverse("clients:client-list")
    assert client.get(reverse("clients:client-detail", args=[added.pk])).status_code == 404


def test_external_link_uses_only_readable_organizations(client, manager, clinic, water):
    clinic.country = water.country = "CA"
    clinic.save()
    water.save()
    system = ExternalSystem.objects.create(name="Records", key="records")
    options = {"actor": manager, "system": system, "record_type": "other", "identifier": "SHARED"}
    first, _ = add_link(**options, client_id=clinic.pk)
    second, _ = add_link(**options, client_id=water.pk)
    water.country = "US"
    water.save()
    client.force_login(manager)
    page = client.get(reverse("link_records:link-detail", args=[first.link_id]))
    assert clinic.name.encode() in page.content and water.name.encode() not in page.content
    assert (
        client.get(reverse("link_records:attachment-remove", args=[second.pk])).status_code == 404
    )
    with pytest.raises(Client.DoesNotExist):
        remove_link(actor=manager, attachment_id=second.pk, reason="No longer applicable")
    with pytest.raises(Client.DoesNotExist):
        add_link(**options, client_id=water.pk)


def test_form_setup_cannot_show_or_replace_a_partial_organization_list(
    client, manager, category, clinic, water
):
    clinic.country = "CA"
    clinic.save()
    args = {"actor": manager, "name": "Pickup", "key": "pickup", "category": category}
    with pytest.raises(ValidationError):
        form_services.create_template(**args, clients=[water])
    template = form_services.create_template(**args, clients=[clinic])
    template.clients.add(water)
    client.force_login(manager)
    page = client.get(reverse("request_forms:template-detail", args=[template.pk]))
    assert clinic.name.encode() in page.content and water.name.encode() not in page.content
    page = client.get(reverse("request_forms:template-edit", args=[template.pk]))
    assert page.context["form"].fields["clients"].disabled
    assert water.name.encode() not in page.content
    with pytest.raises(ValidationError):
        form_services.update_template(
            actor=manager, template_id=template.pk, expected_revision=1, reason="Update", clients=[]
        )
    assert set(template.clients.all()) == {clinic, water}
    with pytest.raises(ValidationError):
        form_services.clone_template(
            actor=manager, template_id=template.pk, key="another", name="Another pickup"
        )
    page = client.post(
        reverse("request_forms:template-edit", args=[template.pk]),
        {
            "name": "New pickup name",
            "category": category.pk,
            "expected_revision": 1,
            "reason": "Rename",
            "is_active": "on",
            "icon": template.icon,
        },
    )
    assert page.status_code == 302, page.context["form"].errors
    template.refresh_from_db()
    assert template.name == "New pickup name" and set(template.clients.all()) == {clinic, water}


@pytest.mark.parametrize(
    ("kind", "content"),
    [
        (importing.ORGANIZATIONS, "account_code,country,name\nEXCLIN,CA,Change\n"),
        (importing.ORGANIZATIONS, "account_code,name\nEXCLIN,Change\n"),
        (importing.SITES, "account_code,site_code,country,name\nEXCLIN,MAIN,CA,New\n"),
        (importing.CONTACTS, "account_code,email,name\nEXCLIN,front@example.invalid,New\n"),
        (
            importing.EXTERNAL_IDS,
            "account_code,system,record_type,identifier_scheme,identifier,role\nEXCLIN,lis,other,key,123,primary\n",
        ),
    ],
)
def test_import_refuses_each_outside_row_before_showing_stored_values(
    kind, content, manager, clinic
):
    args = {"actor": manager, "data": content.encode(), "filename": "test.csv"}
    preview = importing.preview_file(kind, **args)
    row = preview.rows[0]
    assert row.errors == [importing.OUTSIDE_DIRECTORY] and not row.changes and row.existing is None
    with pytest.raises(ValidationError):
        importing.commit_file(kind, state_token=preview.state_token, reason="Update", **args)
    assert not AuditEvent.objects.filter(actor=manager).exists()


def test_import_rechecks_scope_at_commit_and_never_applies_valid_neighbours(manager, clinic):
    site = ClientSite.objects.create(client=clinic, country="CA", name="Main")
    data = b"account_code,country,name\nNEW,CA,New organization\nEXCLIN,CA,Changed\n"
    args = {"actor": manager, "data": data, "filename": "test.csv"}
    preview = importing.preview_file(importing.ORGANIZATIONS, **args)
    assert preview.ok
    site.is_active = False
    site.save()
    with pytest.raises(ValidationError):
        importing.commit_file(
            importing.ORGANIZATIONS, state_token=preview.state_token, reason="Update", **args
        )
    assert not Client.objects.filter(account_number="NEW").exists()
    assert not AuditEvent.objects.filter(actor=manager).exists()
    assert not importing.preview_file(
        importing.ORGANIZATIONS,
        actor=manager,
        filename="test.csv",
        data=b"account_code,name\nNEW,New organization\n",
    ).ok


@pytest.mark.django_db(transaction=True)
def test_contact_edit_waiting_for_the_last_active_site_rechecks_access(manager, clinic, pat):
    from desk.tests.test_review_assignment_lock_order_verify3 import Held, Session, _blocked_by

    site = ClientSite.objects.create(client=clinic, country="CA", name="Annex")
    move = Held(
        lambda: services.update_site(
            actor=manager, site_id=site.pk, expected_revision=1, reason="Retired", is_active=False
        )
    )
    change = Session(
        lambda: services.update_contact(
            actor=manager, contact_id=pat.pk, expected_revision=1, reason="Update", phone="555-0109"
        )
    ).start()
    try:
        assert change.waiting_or_ended() == "waiting", change.error
        assert _blocked_by(change.pid, move.session.pid)
    finally:
        move.release()
        change.join()
    assert isinstance(change.error, Client.DoesNotExist)
    pat.refresh_from_db()
    assert pat.revision == 1
    assert not AuditEvent.objects.filter(action="client_contact.updated").exists()


def test_import_rejects_hidden_parents_and_owners_without_access(manager, make_user, water):
    outsider = make_user("unassigned", "technical")
    for target, value in [
        ("parent_account_code", water.account_number),
        ("account_owner", outsider.username),
    ]:
        content = f"account_code,name,country,{target}\nNEW,New organization,CA,{value}\n"
        preview = importing.preview_file(
            importing.ORGANIZATIONS, actor=manager, filename="example.csv", data=content.encode()
        )
        assert preview.counts["error"] == 1
    assert not Client.objects.filter(account_number="NEW").exists()
    assert not AuditEvent.objects.filter(actor=manager).exists()


def test_error_preview_never_shows_private_parent_or_matching_account_codes(manager, clinic, water):
    clinic.parent = water
    clinic.country = "CA"
    clinic.save()
    content = f"account_code,name,parent_account_code\nEXCLIN,Changed,\nNEW,{water.name},\n"
    preview = importing.preview_file(
        importing.ORGANIZATIONS, actor=manager, filename="example.csv", data=content.encode()
    )
    assert water.account_number not in str(preview.rows[0].changes)
    assert preview.rows[1].errors and water.account_number not in str(preview.rows[1].errors)
