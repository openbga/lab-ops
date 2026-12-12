"""Synthetic geography, setup, assignment and the separation from stored ticket history."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.setup import setup_lab
from core import demo
from core.models import AuditEvent, Lab
from desk.models import ServiceRequest
from locations import services
from locations.models import (
    INITIAL_LABORATORY_ID,
    PerformingLaboratory,
    Region,
    RegionCountry,
    locations_enabled,
    region_for_country,
)
from taxonomy.models import RequestCategory
from taxonomy.services import load_presets
from teams.models import Team, ensure_default_team
from teams.services import create_team, update_team

pytestmark = pytest.mark.django_db


def staff(username, role):
    user = User.objects.create_user(username, f"{username}@example.invalid")
    user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def admin():
    return staff("location_manager", "admin")


def laboratory(actor, code, *regions):
    return services.save_laboratory(
        actor=actor,
        name=f"{code} laboratory",
        code=code,
        all_regions=not regions,
        regions=regions,
    )


def test_fresh_profile_and_single_laboratory_remain_local(client, django_assert_num_queries):
    assert demo.nonempty_tables() == []
    setup_lab(
        lab_name="Example Reference Laboratory",
        username="owner",
        email="owner@example.invalid",
        password="synthetic-local-example-123!",
    )
    profile = Lab.objects.get()
    lab = PerformingLaboratory.objects.get()
    assert (lab.name, lab.pk) == (profile.name, INITIAL_LABORATORY_ID)
    assert lab.all_regions and not locations_enabled()
    admin = User.objects.get(username="owner")
    team = create_team(actor=admin, name="Service")
    with django_assert_num_queries(0):
        assert team.laboratory_id == Team().laboratory_id == lab.pk
    client.force_login(admin)
    # The Help drawer describes the field even when the team page omits it.
    column = '<th scope="col">Performing laboratory</th>'
    assert column not in client.get(reverse("teams:team-list")).text
    assert 'name="laboratory"' not in client.get(reverse("teams:team-create")).text
    region = services.save_region(actor=admin, name="Islands", countries=["NZ"])
    assert locations_enabled()
    assert region_for_country("NZ") == region
    assert region_for_country("FR") is None
    assert column in client.get(reverse("teams:team-list")).text
    assert 'name="laboratory"' in client.get(reverse("teams:team-create")).text


def test_three_regions_and_a_universal_laboratory(regional_network):
    network = regional_network
    for code, country in (("NORTH", "CA"), ("SOUTH", "AU"), ("CENTRAL", "DE")):
        region = network.regions[code]
        lab = network.laboratories[code]
        assert not lab.all_regions
        assert list(lab.regions.all()) == [region]
        assert region_for_country(country) == region
        assert network.teams[code].laboratory == lab
    assert Region.objects.count() == 3
    universal = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
    assert universal.all_regions and not universal.regions.exists()
    assert PerformingLaboratory.objects.count() == 4
    assert not region_for_country("")


def test_country_must_be_released_first_and_changes_are_attributed(admin):
    first = services.save_region(actor=admin, name="Western", countries=["CA", "US"])
    with pytest.raises(ValidationError, match="Remove Canada from Western first"):
        services.save_region(actor=admin, name="Northern", countries=["CA"])
    with pytest.raises(IntegrityError), transaction.atomic():
        RegionCountry.objects.create(country="CA", region=Region.objects.create(name="New"))
    with pytest.raises(ValidationError, match="Choose countries"):
        services.save_region(actor=admin, name="Unrecognized", countries=["??"])
    values = dict(
        actor=admin, name="Western", countries=["US"], region_id=first.pk, expected_revision=1
    )
    with pytest.raises(ValidationError, match="reason"):
        services.save_region(**values)
    with pytest.raises(ValidationError, match="at least one"):
        services.save_region(**{**values, "countries": ["US", "CA"]}, reason="No change")
    updated = services.save_region(**values, reason="Split service areas")
    assert updated.revision == 2
    with pytest.raises(ValidationError, match="Reload"):
        services.save_region(**values, reason="Late change")
    current = services.save_region(actor=admin, name="Northern", countries=["CA"])
    assert region_for_country("CA") == current
    event = AuditEvent.objects.get(action="region.updated")
    assert event.actor == admin and event.reason == "Split service areas"
    assert event.before["countries"] == ["CA", "US"] and event.after["countries"] == ["US"]


def test_coverage_is_exclusive_and_deactivation_preserves_history(admin):
    region = services.save_region(actor=admin, name="North", countries=["CA"])
    lab = laboratory(admin, "REF", region)
    with pytest.raises(ValidationError, match="short code"):
        services.save_laboratory(
            actor=admin, name="Other", code="ref", regions=[], all_regions=True
        )
    values = dict(
        actor=admin,
        name=lab.name,
        code=lab.code,
        laboratory_id=lab.pk,
        expected_revision=lab.revision,
        reason="Coverage review",
    )
    for all_regions, regions in [(True, [region]), (False, [])]:
        with pytest.raises(ValidationError, match="regions"):
            services.save_laboratory(**values, regions=regions, all_regions=all_regions)
    deactivate = dict(
        actor=admin,
        name=region.name,
        region_id=region.pk,
        is_active=False,
        expected_revision=region.revision,
        reason="Area retired",
    )
    with pytest.raises(ValidationError, match="Remove all countries"):
        services.save_region(**deactivate, countries=["CA"])
    with pytest.raises(ValidationError, match="REF laboratory"):
        services.save_region(**deactivate, countries=[])
    services.save_laboratory(**values, regions=[], all_regions=True)
    assert AuditEvent.objects.get(action="performing_laboratory.updated").before["regions"] == [
        region.pk
    ]
    services.save_region(**deactivate, countries=[])
    assert region_for_country("CA") is None
    with pytest.raises(ValidationError, match="active regions"):
        laboratory(admin, "NO", region)
    for obj in [region, lab]:
        with pytest.raises(DatabaseError, match="Deactivate"), transaction.atomic():
            type(obj).objects.filter(pk=obj.pk).delete()


def test_move_requires_closed_work_and_leaves_historical_placement(admin):
    first = ensure_default_team()
    initial_id = first.laboratory_id
    new = laboratory(admin, "HUB")
    with pytest.raises(ValidationError, match="Choose a performing laboratory"):
        create_team(actor=admin, name="Unplaced")
    category = RequestCategory.objects.create(key="support", name="Support")
    ticket = ServiceRequest.objects.create(
        team=first,
        category=category,
        subject="Synthetic request",
        created_by=admin,
        channel="phone",
    )
    move = dict(
        actor=admin,
        team_id=first.pk,
        laboratory=new,
        expected_revision=first.revision,
        reason="Consolidating coverage",
    )
    with pytest.raises(ValidationError, match="remaining tickets"):
        update_team(**move)
    ticket.status, ticket.resolved_at = "resolved", timezone.now()
    ticket.save()
    with pytest.raises(ValidationError, match="remaining tickets"):
        update_team(**move)
    ticket.status, ticket.closed_at = "closed", timezone.now()
    ticket.save()
    assert update_team(**move).laboratory == new
    event = AuditEvent.objects.get(action="team.updated")
    assert event.before["laboratory"] == initial_id and event.after["laboratory"] == new.pk
    ticket.refresh_from_db()
    assert ticket.laboratory_id == initial_id


def test_active_teams_prevent_retirement_and_presets_use_default_teams_lab(admin):
    team = ensure_default_team()
    lab = team.laboratory
    retire = dict(
        actor=admin,
        name=lab.name,
        code=lab.code,
        laboratory_id=lab.pk,
        expected_revision=lab.revision,
        reason="Closing",
        is_active=False,
        all_regions=True,
        regions=[],
    )
    with pytest.raises(ValidationError, match="active team"):
        services.save_laboratory(**retire)
    hub = laboratory(admin, "HUB")
    update_team(
        actor=admin,
        team_id=team.pk,
        expected_revision=team.revision,
        reason="Start using hub",
        laboratory=hub,
    )
    services.save_laboratory(**retire)
    with pytest.raises(ValidationError, match="active performing laboratory"):
        create_team(actor=admin, name="New", laboratory=lab)
    assert load_presets(actor=admin, keys=[])["teams"] > 0
    assert not Team.objects.exclude(laboratory=hub).exists()


def test_pages_record_changes_and_require_explicit_laboratory(client, admin):
    client.force_login(admin)
    url = reverse("locations:overview")
    assert "No regions yet" in client.get(url).content.decode()
    add = reverse("locations:region-create")
    assert client.post(add, {"name": "Atlantic", "countries": ["FR", "GB"]}).url == url
    region = Region.objects.get()
    edit = reverse("locations:region-edit", args=[region.pk])
    assert client.get(edit).context["form"].initial["countries"] == ["FR", "GB"]
    values = {
        "name": "Shore laboratory",
        "code": "SHR",
        "country": "FR",
        "state": "Brittany",
        "regions": [region.pk],
        "postal_code": "35 000",
        "timezone": "Europe/Paris",
    }
    add_lab = reverse("locations:laboratory-create")
    response = client.post(add_lab, values)
    assert response.status_code == 302, response.context["form"].errors
    lab = PerformingLaboratory.objects.get(code="SHR")
    assert lab.state == "Brittany" and lab.effective_timezone == "Europe/Paris"
    edit_lab = reverse("locations:laboratory-edit", args=[lab.pk])
    changed = {**values, "is_active": "on", "expected_revision": 1, "name": "Shore"}
    assert "reason" in client.post(edit_lab, changed).context["form"].errors
    profile = reverse("lab-profile", args=[lab.pk])
    assert response.url == profile
    assert client.get(edit_lab).context["cancel_url"] == profile
    assert client.post(edit_lab, {**changed, "reason": "Simplify"}).url == profile
    page = client.get(url).content.decode()
    assert "Shore" in page and "Atlantic" in page and "France" in page
    create = reverse("teams:team-create")
    assert "laboratory" in client.post(create, {"name": "Service"}).context["form"].errors
    client.post(create, {"name": "Service", "laboratory": lab.pk})
    team = Team.objects.get(name="Service")
    assert team.laboratory_id == lab.pk
    assert "Shore" in client.get(reverse("teams:team-detail", args=[team.pk])).content.decode()


def test_non_admin_cannot_read_or_write_setup(client):
    supervisor = staff("supervisor", "supervisor")
    client.force_login(supervisor)
    directory = client.get(reverse("locations:overview"))
    assert directory.status_code == 200
    assert "regions" not in directory.context and "modules" not in directory.context
    assert "history" not in directory.context
    assert reverse("lab-profile", args=[1]) in directory.content.decode()
    for name, args in (
        ("certificates", []),
        ("region-create", []),
        ("region-edit", [999]),
        ("laboratory-create", []),
        ("laboratory-edit", [1]),
    ):
        url = reverse("locations:" + name, args=args)
        assert client.get(url).status_code == 403
        if name != "certificates":
            assert client.post(url, {}).status_code == 403
    with pytest.raises(PermissionDenied):
        services.save_region(actor=supervisor, name="North", countries=[])
    with pytest.raises(PermissionDenied):
        laboratory(supervisor, "NO")


@pytest.mark.django_db(transaction=True)
def test_two_admins_claiming_same_country_get_one_audited_result():
    start = Barrier(2)

    def claim(actor):
        try:
            start.wait(timeout=10)
            services.save_region(actor=actor, name=actor.username, countries=["JP"])
            return True
        except ValidationError as exc:
            assert "countries" in exc.message_dict
            return False
        finally:
            connections.close_all()

    actors = [staff(name, "admin") for name in ("Alice", "Bob")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(claim, actors)) == 1
    assert Region.objects.count() == 1
    assert (
        AuditEvent.objects.get(action="region.created").actor.username
        == region_for_country("JP").name
    )
