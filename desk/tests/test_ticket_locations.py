"""Ticket locations use the directory and routing at intake, then change only explicitly."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections, transaction
from django.http import QueryDict
from django.urls import reverse

from clients.models import Client, ClientSite, PortalAccess
from core.models import AuditEvent
from desk import lists, saved_views, services
from desk.models import ServiceRequest, Status
from locations.models import PerformingLaboratory, Region, RegionCountry, hold_locations
from region_access.models import RegionGrant, RegionPolicy
from request_forms import definition
from request_forms.models import RequestTemplate
from taxonomy.terms import drawn
from teams.models import Team, ensure_default_team

from .test_contract import new_request, selection, set_status
from .test_portal import main, raise_post

pytestmark = pytest.mark.django_db


@pytest.fixture
def places(db):
    """Three synthetic regional laboratories and the starter that serves everyone."""
    assert ensure_default_team().laboratory.all_regions
    teams = {}
    for code, name in (("CA", "North"), ("IE", "West"), ("NZ", "South")):
        region = Region.objects.create(name=name)
        RegionCountry.objects.create(region=region, country=code)
        lab = PerformingLaboratory.objects.create(
            name=f"Example {name}", code=code, all_regions=False, country=code
        )
        lab.regions.add(region)
        teams[code] = Team.objects.create(name=f"Intake {name}", slug=name.lower(), laboratory=lab)
    return teams


@pytest.fixture
def supervisor(make_user):
    return make_user("desk_lead", "supervisor")


def test_one_laboratory_stores_the_country_without_changing_pages(
    client, agent, category, clinic, clinic_portal
):
    Client.objects.filter(pk=clinic.pk).update(country="CA")
    ticket = new_request(clinic_portal, category)
    assert ticket.country == "CA" and ticket.region is None
    assert ticket.laboratory == ticket.team.laboratory
    client.force_login(agent)
    form = client.get(reverse("desk:request-create")).context["form"]
    assert "country" not in form.fields and "assign_to" in form.fields
    listing = client.get(reverse("desk:request-list"), {"view": "all"})
    assert "Performing laboratory" not in main(listing)
    assert "Correct country" not in main(
        client.get(reverse("desk:request-detail", args=[ticket.pk]))
    )
    assert client.get(reverse("desk:request-country", args=[ticket.pk])).status_code == 404
    client.force_login(clinic_portal)
    assert "country" not in client.get(reverse("portal:request-create")).context["form"].fields
    assert "Performing laboratory" not in main(
        client.get(reverse("portal:request-detail", args=[ticket.number]))
    )


def test_current_directory_and_category_take_precedence_over_supplied_copies(
    agent, places, category, clinic, clinic_site
):
    category.default_team = places["CA"]
    category.save()
    Client.objects.filter(pk=clinic.pk).update(country="IE")
    ClientSite.objects.filter(pk=clinic_site.pk).update(country="NZ")
    ticket = new_request(agent, category, client=clinic, site=clinic_site, country="CA")
    assert ticket.country == "NZ" and ticket.region.name == "South"
    assert ticket.laboratory == places["CA"].laboratory
    created = AuditEvent.objects.get(action="request.created", object_id=str(ticket.pk))
    assert created.after["laboratory_id"] == ticket.laboratory_id
    assert created.after["region_id"] == ticket.region_id and created.after["country"] == "NZ"
    ClientSite.objects.filter(pk=clinic_site.pk).update(country="")
    other = new_request(agent, category, client=clinic, site=clinic_site, country="CA")
    assert other.country == "IE" and other.region.name == "West"
    ticket.refresh_from_db()
    assert ticket.country == "NZ" and ticket.region.name == "South"
    with pytest.raises(ValidationError, match="automatically"):
        new_request(agent, category, team=places["IE"])
    with pytest.raises(ValidationError, match="country"):
        new_request(agent, category, country="XX")


def test_staff_intake_and_correction_keep_history_and_assignment(
    client, agent, places, category, supervisor
):
    client.force_login(agent)
    url = reverse("desk:request-create")
    form = client.get(url).context["form"]
    assert "country" in form.fields and "assign_to" not in form.fields
    data = {
        "subject": "New delivery",
        "body": "Confirm destination",
        "category": category.pk,
        "category_terms": drawn([category]),
        "channel": "phone",
        "first_entry_kind": "note",
        "country": "CA",
        "laboratory": places["IE"].laboratory_id,
    }
    assert client.post(url, {**data, "assign_to": f"{places['IE'].pk}:"}).status_code == 200
    assert not ServiceRequest.objects.exists()
    assert client.post(url, data).status_code == 302
    ticket = ServiceRequest.objects.get()
    assert ticket.country == "CA" and ticket.region.name == "North"
    assert ticket.laboratory == ensure_default_team().laboratory
    url = reverse("desk:request-country", args=[ticket.pk])
    response = client.get(url)
    assert response.context["form"]["country"].value() == "CA"
    RegionCountry.objects.filter(country="CA").update(region=Region.objects.get(name="West"))
    ticket.refresh_from_db()
    assert ticket.region.name == "North"
    payload = {"country": "NZ", "expected_revision": ticket.revision}
    refused = client.post(url, payload)
    assert refused.context["form"]["country"].value() == "NZ"
    assert "reason" in refused.context["form"].errors
    for value in ("CA", "XX"):
        with pytest.raises(ValidationError):
            services.correct_country(
                actor=agent, request=ticket, country=value, expected_revision=1, reason="Correction"
            )
    assert client.post(url, {**payload, "reason": "Confirmed destination"}).status_code == 302
    ticket.refresh_from_db()
    assert ticket.country == "NZ" and ticket.region.name == "South" and ticket.revision == 2
    assert ticket.laboratory == ensure_default_team().laboratory
    assert "Country corrected" in main(client.get(reverse("desk:request-detail", args=[ticket.pk])))
    with pytest.raises(ValidationError, match="changed"):
        services.correct_country(
            actor=agent, request=ticket, country="CA", expected_revision=1, reason="Old page"
        )
    corrected = services.correct_country(
        actor=agent, request=ticket, country="CA", expected_revision=2, reason="Address checked"
    )
    assert corrected.region.name == "West"
    corrected = services.correct_country(
        actor=agent, request=corrected, country="", expected_revision=3, reason="No country known"
    )
    assert corrected.country == "" and corrected.region is None
    assert ticket.entries.filter(event_action="country_corrected", author=agent).count() == 3
    client.force_login(supervisor)
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert "Confirmed destination" in history and "Canada" in history and "New Zealand" in history
    assert "North" in history and "South" in history
    set_status(corrected, Status.CLOSED)
    with pytest.raises(ValidationError, match="closed"):
        services.correct_country(
            actor=agent, request=corrected, country="IE", expected_revision=4, reason="Too late"
        )


def test_portal_forms_use_the_same_placement_and_never_show_manual_moves(
    client, clinic_portal, category, places, clinic_site, supervisor
):
    client.force_login(clinic_portal)
    assert "country" in client.get(reverse("portal:request-create")).context["form"].fields
    response = raise_post(
        client, category=category.pk, country="IE", subject="Pickup", description="Which office?"
    )
    assert response.status_code == 302
    ticket = ServiceRequest.objects.get()
    assert ticket.country == "IE" and ticket.region.name == "West"
    PortalAccess.objects.create(
        user=clinic_portal, client=clinic_portal.client, whole_organization=True
    )
    ClientSite.objects.filter(pk=clinic_site.pk).update(country="NZ")
    template = RequestTemplate.objects.create(name="Courier", key="courier", category=category)
    url = reverse("portal_forms:raise", args=[template.key])
    assert main(client.get(url)).count('name="country"') == 1
    response = client.post(
        url,
        {"site": clinic_site.pk, "country": "IE", "form_definition": definition.token(template)},
    )
    assert response.status_code == 302
    second = ServiceRequest.objects.exclude(pk=ticket.pk).get()
    assert second.country == "NZ" and second.region.name == "South"
    services.assign(
        actor=supervisor,
        request=ticket,
        team=places["IE"],
        expected_revision=1,
        reason="Internal transfer details",
    )
    page = main(client.get(reverse("portal:request-detail", args=[ticket.number])))
    assert "Performing laboratory" in page and "Example West" in page
    assert "Internal transfer details" not in page and "Correct country" not in page
    with pytest.raises(PermissionDenied):
        services.correct_country(
            actor=clinic_portal, request=ticket, expected_revision=2, country="NZ", reason="Portal"
        )


def test_transfer_requires_supervisor_or_source_lead_and_keeps_names(
    client, agent, join, category, supervisor, places
):
    ticket = new_request(agent, category)
    old = ticket.laboratory.name
    target = places["IE"]
    join(agent, target, lead=True)
    client.force_login(agent)
    assign_url = reverse("desk:request-assign", args=[ticket.pk])
    assert "Example West" not in main(client.get(assign_url))
    values = dict(actor=agent, request=ticket, team=target, expected_revision=1)
    with pytest.raises(PermissionDenied):
        services.assign(**values, reason="Lead of the destination team only")
    join(agent, ticket.team, lead=True)
    assert "Example West" in main(client.get(assign_url))
    with pytest.raises(ValidationError, match="reason"):
        services.assign(**values, reason="   ")
    assert not ticket.entries.filter(event_action="laboratory_transferred").exists()
    moved = services.assign(**values, reason="Equipment available")
    assert moved.laboratory == target.laboratory and moved.team == target
    event = ticket.entries.get(event_action="laboratory_transferred")
    assert event.author == agent and event.event_data["laboratory_id"] == target.laboratory_id
    assert event.event_data["old_laboratory_id"] == ticket.laboratory_id
    page = main(client.get(reverse("desk:request-detail", args=[ticket.pk])))
    assert f"Performing laboratory changed from {old} to Example West" in page
    PerformingLaboratory.objects.filter(pk=target.laboratory_id).update(name="West renamed")
    client.force_login(supervisor)
    history = main(client.get(reverse("desk:request-history", args=[ticket.pk])))
    assert old in history and "Example West" in history and "Equipment available" in history


def test_same_laboratory_assignment_needs_no_transfer_and_preserves_history(
    agent, places, category, quality
):
    ticket = new_request(agent, category)
    assigned = services.assign(actor=agent, request=ticket, team=quality, expected_revision=1)
    assert assigned.team == quality and assigned.laboratory == ticket.laboratory
    assert not ticket.entries.filter(event_action="laboratory_transferred").exists()


def test_initial_routing_records_no_transfer_and_a_failed_move_rolls_back(
    agent, places, category, supervisor, monkeypatch
):
    ticket = new_request(agent, category, country="IE")
    target = places["IE"]
    services.transfer_laboratory(
        request=ticket, actor=supervisor, team=target, reason="", initial=True
    )
    assert ticket.laboratory == target.laboratory
    assert not ticket.entries.filter(event_action="laboratory_transferred").exists()
    ticket.refresh_from_db()
    first = ticket.laboratory
    original = services.record_event

    def refuse(**kwargs):
        if kwargs["action"] == "request.laboratory_transferred":
            raise RuntimeError("Audit unavailable")
        return original(**kwargs)

    monkeypatch.setattr(services, "record_event", refuse)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        services.assign(
            actor=supervisor, request=ticket, team=target, expected_revision=1, reason="Transfer"
        )
    ticket.refresh_from_db()
    assert ticket.laboratory == first and ticket.revision == 1
    assert not ticket.entries.filter(event_action="laboratory_transferred").exists()


def test_bulk_moves_are_all_or_nothing_and_recheck_the_team(
    agent, join, supervisor, places, category, client
):
    first = new_request(agent, category)
    join(agent, first.team, lead=True)
    category.default_team = places["CA"]
    category.save()
    second = new_request(agent, category)
    selected = selection([first, second])
    target = places["IE"]
    with pytest.raises(PermissionDenied):
        services.bulk_assign(actor=agent, selected=selected, team=target, reason="Coverage")
    assert not AuditEvent.objects.filter(action="request.laboratory_transferred").exists()
    assert not ServiceRequest.objects.filter(team=target).exists()
    Team.objects.filter(pk=target.pk).update(laboratory=places["NZ"].laboratory)
    client.force_login(supervisor)
    address = reverse("desk:request-list") + "?view=all"
    data = {
        "action": "assign",
        "assign_to": f"{target.pk}:",
        "requests": [f"{pk}:{rev}" for pk, rev in selected.items()],
    }
    assert client.post(address, data).status_code == 200
    assert client.post(address, {**data, "reason": "Holiday coverage"}).status_code == 302
    assert (
        ServiceRequest.objects.filter(team=target, laboratory=places["NZ"].laboratory).count() == 2
    )
    assert (
        AuditEvent.objects.filter(
            action="request.laboratory_transferred", reason="Holiday coverage"
        ).count()
        == 2
    )


def test_filters_grouping_and_saved_views_follow_the_ticket(
    agent, client, category, places, supervisor, privacy_category
):
    tickets = {}
    for code in ("CA", "IE", "NZ"):
        category.default_team = places[code]
        category.save()
        tickets[code] = new_request(agent, category, country=code)
    no_region = new_request(agent, category, country="US")
    hidden = new_request(supervisor, privacy_category, country="IE")
    assert no_region.region is None
    client.force_login(agent)
    for group in ("laboratory", "region"):
        query = QueryDict(f"view=all&group_by={group}&sort=-number")
        response = client.get(reverse("desk:request-list"), query)
        shown = list(response.context["page_obj"])
        assert hidden not in shown
        assert shown == list(lists.ordered_requests(agent, query))
        assert shown == (
            [tickets["CA"], no_region, tickets["NZ"], tickets["IE"]]
            if group == "laboratory"
            else [tickets["CA"], tickets["NZ"], tickets["IE"], no_region]
        )
        assert "Example West" in main(response)
    assert list(lists.view_queryset(agent, {"view": "all", "region": "none"})) == [no_region]
    assert not lists.view_queryset(agent, {"view": "all", "group_by": "unknown"}).exists()
    choices = {
        "view": "all",
        "region": str(tickets["IE"].region_id),
        "laboratory": str(tickets["IE"].laboratory_id),
        "group_by": "laboratory",
    }
    saved = saved_views.create_view(
        actor=supervisor, name="West", shared_with="everyone", params=choices
    )
    assert saved.filters == choices
    data = client.get(reverse("desk:request-list")).context["saved_views"]
    url = next(item["url"] for item in data if item["label"] == "West")
    assert list(client.get(url).context["page_obj"]) == [tickets["IE"]]


def test_scoped_intake_refuses_foreign_directory_records(
    agent, client, places, clinic, clinic_site, clinic_contact, category, supervisor
):
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(
        user=agent, granted_by=supervisor, region=Region.objects.get(name="South")
    )
    Client.objects.filter(pk=clinic.pk).update(country="CA")
    client.force_login(agent)
    for name, value in (
        ("client", clinic.pk),
        ("site", clinic_site.pk),
        ("contact", clinic_contact.pk),
    ):
        response = client.post(reverse("desk:request-create"), {name: value})
        assert name in response.context["form"].errors
        assert clinic.name not in main(response)
    found = client.get(reverse("desk:request-find"), {"q": clinic.account_number})
    assert not found.context["organizations"] and clinic.name not in main(found)
    for lookup in ("desk-sites", "desk-contacts"):
        response = client.get(reverse("lookup", args=[lookup]), {"q": clinic.account_number})
        assert response.status_code == 200
        assert clinic.name not in response.content.decode()
    with pytest.raises(ValidationError):
        new_request(agent, category, client=clinic)
    with pytest.raises(ValidationError):
        saved_views.create_view(
            actor=agent, name="Outside", shared_with="private", params={"client": str(clinic.pk)}
        )


@pytest.mark.django_db(transaction=True)
def test_correction_reads_the_region_after_a_concurrent_setup_change(
    agent, category, places, monkeypatch
):
    ticket = new_request(agent, category, country="NZ")
    starting = Event()

    def lock():
        starting.set()
        hold_locations()

    monkeypatch.setattr(services, "hold_locations", lock)

    def correct():
        try:
            return services.correct_country(
                actor=agent, request=ticket, expected_revision=1, country="CA", reason="Confirmed"
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            hold_locations(exclusive=True)
            RegionCountry.objects.filter(country="CA").update(
                region=Region.objects.get(name="West")
            )
            result = executor.submit(correct)
            assert starting.wait(timeout=10)
            assert not result.done()
        assert result.result(timeout=10).region.name == "West"
