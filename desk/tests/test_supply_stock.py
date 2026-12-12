"""Stock at the laboratory follows a team's authorized orders and counts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier, Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse

from core.models import AuditEvent
from desk import services, supply_stock
from desk.supply_stock import record_count, stock_history, stock_today, stock_token
from locations.models import PerformingLaboratory
from region_access.models import RegionPolicy
from request_forms.models import Catalog, CatalogItem, FieldKind, RequestTemplate
from request_forms.services import update_catalog, update_item
from request_forms.stock_models import SupplyStockCount
from request_forms.tests.test_values import portal_raise
from teams import services as team_services
from teams.models import Team, ensure_default_team

from .test_assignment_lock_order import _until_waiting_or_ended
from .test_contract import new_request
from .test_fulfilment_pages import action, detail, portal, submission
from .test_portal import main

pytestmark = pytest.mark.django_db


@pytest.fixture
def team():
    return ensure_default_team()


@pytest.fixture
def boxes():
    return Catalog.objects.create(key="office", name="Office supplies").items.create(
        name="Storage boxes", unit="box"
    )


@pytest.fixture
def order(boxes, clinic_portal, category):
    template = RequestTemplate.objects.create(
        key="office", name="Office order", category=category, offered_in_portal=True
    )
    template.fields.create(
        key="items", label="Office supplies", kind=FieldKind.ITEMS, catalog=boxes.catalog
    )
    return portal_raise(clinic_portal, template, {"items": {boxes.pk: 10}})


@pytest.fixture
def lead(agent, team, join):
    join(agent, team, lead=True)
    return agent


def item_url(team, item):
    return reverse("teams:supply-stock-item", args=[team.pk, item.pk])


def list_url(team):
    return reverse("teams:supply-stock", args=[team.pk])


def count_data(actor, team, item, **changes):
    latest = stock_history(laboratory_id=team.laboratory_id, item_id=item.pk).first()
    return {
        "actor": actor,
        "team_id": team.pk,
        "item_id": item.pk,
        "counted_on": stock_today(team.laboratory),
        "quantity": Decimal("3"),
        "minimum": Decimal("4"),
        "token": stock_token(team, item, latest),
        **changes,
    }


def form_data(client, team, item, **changes):
    page = client.get(item_url(team, item))
    assert page.status_code == 200
    return {**page.context["form"].initial, "quantity": "3", "minimum": "4", **changes}


def test_preorder_count_visible_only_to_members_alongside_order(
    client, lead, team, boxes, category, clinic_portal, make_user, join
):
    client.force_login(lead)
    assert "Supply stock" in main(client.get(reverse("teams:team-detail", args=[team.pk])))
    assert boxes.name in main(client.get(list_url(team)))
    counted = client.post(item_url(team, boxes), form_data(client, team, boxes), follow=True)
    assert counted.status_code == 200
    assert "Low stock" in main(counted) and "3 box" in main(counted)
    assert "Count history" in main(counted)
    count = SupplyStockCount.objects.get()
    assert count.actor == lead and count.laboratory_id == team.laboratory_id
    assert AuditEvent.objects.get(action="supply_stock.counted").object_id == str(count.pk)

    template = RequestTemplate.objects.create(
        key="office-new", name="New office order", category=category, offered_in_portal=True
    )
    template.fields.create(
        key="items", label="Office supplies", kind=FieldKind.ITEMS, catalog=boxes.catalog
    )
    ticket = portal_raise(clinic_portal, template, {"items": {boxes.pk: 10}})
    assert "Low stock" in main(client.get(detail(ticket)))
    assert item_url(team, boxes) in main(client.get(detail(ticket)))

    member = make_user("stock_reader", "client_services")
    join(member, team)
    client.force_login(member)
    for headers in ({}, {"X-VR-Ticket-Pane": "1"}):
        page = main(client.get(detail(ticket), headers=headers))
        assert "Low stock" in page and "3 box" in page
        assert "Manage stock" not in page
    assert client.get(list_url(team)).status_code == 404
    assert client.post(item_url(team, boxes), {}).status_code == 404

    outsider = make_user("other_supervisor", "supervisor")
    client.force_login(outsider)
    page = main(client.get(detail(ticket)))
    assert "Order quantities" in page
    assert "Low stock" not in page and "Not counted" not in page
    assert client.get(item_url(team, boxes)).status_code == 404

    client.force_login(clinic_portal)
    page = main(client.get(portal(ticket)))
    assert "Order quantities" in page
    assert "Low stock" not in page and "3 box" not in page and "Manage stock" not in page
    assert client.get(item_url(team, boxes)).status_code == 403
    assert client.post(item_url(team, boxes), {}).status_code == 403


def test_three_equality_six_correction_and_audit(client, lead, team, boxes, order):
    client.force_login(lead)
    original = record_count(**count_data(lead, team, boxes))
    equal = record_count(**count_data(lead, team, boxes, quantity=Decimal("4")))
    assert original.low and equal.low
    correction = form_data(client, team, boxes, quantity="4.0001", correct="on", reason="")
    invalid = client.post(item_url(team, boxes), correction)
    assert "Enter a reason for the correction" in main(invalid)
    assert invalid.context["form"]["quantity"].value() == "4.0001"
    saved = client.post(
        item_url(team, boxes), {**correction, "reason": "One box was on the cart."}, follow=True
    )
    assert "One box was on the cart." in main(saved)
    corrected = SupplyStockCount.objects.get(corrects=equal)
    assert corrected.quantity == Decimal("4.0001") and not corrected.low
    event = AuditEvent.objects.get(action="supply_stock.corrected")
    assert event.actor == lead and event.reason == corrected.reason
    assert event.before["previous_count_id"] == equal.pk

    clean = record_count(**count_data(lead, team, boxes, quantity=Decimal("6")))
    assert not clean.low and "Low stock" not in main(client.get(detail(order)))
    assert "6 box" in main(client.get(detail(order)))
    assert [
        row.quantity for row in stock_history(laboratory_id=team.laboratory_id, item_id=boxes.pk)
    ] == [Decimal("6"), Decimal("4.0001"), Decimal("4"), Decimal("3")]
    no_minimum = record_count(**count_data(lead, team, boxes, quantity=Decimal("0"), minimum=None))
    assert not no_minimum.low
    # Fulfilment advances order quantities without deducting stock.
    assert client.post(action(order), submission(client, order, supply=2)).status_code == 302
    assert SupplyStockCount.objects.count() == 5
    assert no_minimum.quantity == 0


def test_transfer_switches_the_stock_laboratory(client, lead, team, boxes, order, make_user, join):
    record_count(**count_data(lead, team, boxes))
    lab = PerformingLaboratory.objects.create(name="Example East Lab", code="EAST")
    east = Team.objects.create(slug="east-team", name="East team", laboratory=lab)
    east_lead = make_user("east_lead", "client_services")
    join(east_lead, east, lead=True)
    services.assign(
        actor=lead,
        request=order,
        expected_revision=order.revision,
        team=east,
        reason="East dispatch",
    )
    client.force_login(east_lead)
    page = main(client.get(detail(order)))
    assert "Not counted" in page and "Low stock" not in page
    assert item_url(east, boxes) in page
    assert client.get(item_url(team, boxes)).status_code == 404
    record_count(**count_data(east_lead, east, boxes, quantity=Decimal("6")))
    assert "6 box" in main(client.get(detail(order)))
    client.force_login(lead)
    page = main(client.get(detail(order)))
    assert "Order quantities" in page and "6 box" not in page and "Low stock" not in page


def test_pinned_count_does_not_cross_a_catalog_unit_change(
    client, lead, team, boxes, order, make_user
):
    admin = make_user("stock_setup_admin", "admin")
    record_count(**count_data(lead, team, boxes))
    stale = count_data(lead, team, boxes)
    edited = update_item(
        actor=admin,
        item_id=boxes.pk,
        expected_revision=boxes.revision,
        reason="Order by case.",
        unit="case",
    )
    with pytest.raises(ValidationError, match="setup changed"):
        record_count(**stale)
    client.force_login(lead)
    assert "Not counted" in main(client.get(detail(order)))
    edit = main(client.get(item_url(team, edited)))
    assert "Earlier counts keep their original units" in edit and "3 box" in edit
    fresh = record_count(**count_data(lead, team, edited, quantity=Decimal("5"), minimum=None))
    assert fresh.unit == "case" and "Not counted" in main(client.get(detail(order)))
    fresh_order = portal_raise(
        order.created_by, order.filled_form.template, {"items": {boxes.pk: 2}}
    )
    assert "5 case" in main(client.get(detail(fresh_order)))


def test_withdrawn_offer_and_lost_lead_rechecked(client, lead, team, boxes, water, make_user):
    admin = make_user("stock_admin", "admin")
    client.force_login(lead)
    stale = form_data(client, team, boxes)
    direct = count_data(lead, team, boxes)
    catalog = boxes.catalog
    update_catalog(
        actor=admin,
        catalog_id=catalog.pk,
        expected_revision=catalog.revision,
        clients=[water.pk],
        reason="For the water organization.",
    )
    RegionPolicy.objects.create(is_enabled=True)
    assert boxes.name not in main(client.get(list_url(team)))
    assert client.post(item_url(team, boxes), stale).status_code == 404
    with pytest.raises(CatalogItem.DoesNotExist):
        record_count(**direct)
    team_services.set_lead(
        actor=admin, membership=lead.team_memberships.get(team=team), is_lead=False
    )
    with pytest.raises(PermissionDenied):
        record_count(**direct)
    assert not SupplyStockCount.objects.exists()


def test_team_move_and_count_staleness_keep_input(client, lead, team, boxes, make_user):
    admin = make_user("locations_admin", "admin")
    client.force_login(lead)
    old = form_data(client, team, boxes, quantity="6")
    assert client.post(item_url(team, boxes), form_data(client, team, boxes)).status_code == 302
    stale = client.post(item_url(team, boxes), old)
    assert stale.context["stale"] and stale.context["form"]["quantity"].value() == "6"
    assert b"reload the count form" in stale.content
    old = form_data(client, team, boxes)
    lab = PerformingLaboratory.objects.create(name="Example West Lab", code="WEST")
    team_services.update_team(
        actor=admin,
        team_id=team.pk,
        laboratory=lab,
        expected_revision=team.revision,
        reason="Moved the team.",
    )
    stale = client.post(item_url(team, boxes), old)
    assert stale.context["stale"] and stale.context["current"] is None
    assert SupplyStockCount.objects.get().laboratory_id != lab.pk


def test_bad_precision_dates_and_failed_audit_leave_no_count(lead, team, boxes, monkeypatch):
    for invalid, field in [
        ({"quantity": Decimal("0.00001")}, "quantity"),
        ({"minimum": Decimal("-1")}, "minimum"),
        ({"quantity": 1.5}, "quantity"),
        ({"counted_on": stock_today(team.laboratory) + timedelta(days=1)}, "counted_on"),
    ]:
        with pytest.raises(ValidationError) as error:
            record_count(**count_data(lead, team, boxes, **invalid))
        assert field in error.value.message_dict

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(supply_stock, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        record_count(**count_data(lead, team, boxes))
    assert not SupplyStockCount.objects.exists()


def test_stock_count_history_is_protected_by_postgresql(lead, team, boxes):
    count = record_count(**count_data(lead, team, boxes))
    with pytest.raises(DatabaseError, match="Historical records cannot be"), transaction.atomic():
        SupplyStockCount.objects.update(quantity=2)
    with pytest.raises(DatabaseError, match="Historical records cannot be"), transaction.atomic():
        SupplyStockCount.objects.all().delete()
    with pytest.raises(IrreversibleError, match="count history"), transaction.atomic():
        MigrationExecutor(connection).migrate([("request_forms", "0008_catalog_clients")])
    assert SupplyStockCount.objects.get() == count


@pytest.mark.django_db(transaction=True)
def test_two_first_counts_serialize_even_from_different_teams(lead, team, boxes, make_user, join):
    second_team = Team.objects.create(slug="other", name="Other team", laboratory=team.laboratory)
    second_lead = make_user("other_lead", "technical")
    join(second_lead, second_team, lead=True)
    both = (
        count_data(lead, team, boxes, quantity=Decimal("3")),
        count_data(second_lead, second_team, boxes, quantity=Decimal("6")),
    )
    gate = Barrier(2)

    def save(data):
        try:
            gate.wait(timeout=10)
            record_count(**data)
            return "saved"
        except ValidationError as exc:
            return exc.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, both)) == ["saved", "stale"]
    assert SupplyStockCount.objects.count() == 1
    assert AuditEvent.objects.filter(action="supply_stock.counted").count() == 1


def test_audit_readers_need_the_same_location_and_lead_scope(lead, team, boxes, make_user, join):
    from audit_review.models import Source
    from audit_review.sources import ReviewScope, records_for

    count = record_count(**count_data(lead, team, boxes))
    event = AuditEvent.objects.get(action="supply_stock.counted", object_id=str(count.pk))
    other = make_user("second_reviewer", "supervisor")
    lab = PerformingLaboratory.objects.create(name="Example Annex", code="ANNEX")
    remote = Team.objects.create(slug="annex", name="Annex", laboratory=lab)
    join(other, remote, lead=True)
    assert not records_for(Source.CHANGES, None).filter(pk=event.pk).exists()
    assert not records_for(Source.CHANGES, ReviewScope(other)).filter(pk=event.pk).exists()
    join(other, team, lead=True)
    assert records_for(Source.CHANGES, ReviewScope(other)).filter(pk=event.pk).exists()


@pytest.mark.parametrize("ending", ["deactivation", "role", "demotion", "removal"])
def test_held_audit_queries_drop_stock_and_keep_public_rows(
    lead, team, boxes, make_user, join, ending
):
    from audit_review.models import Source, UseKind, WorkspaceUse
    from audit_review.sources import ReviewScope, records_for

    admin = make_user("stock_audit_admin", "admin")
    reviewer = make_user("stock_audit_reviewer", "supervisor")
    membership = join(reviewer, team, lead=True)
    count = record_count(**count_data(lead, team, boxes))
    stock = AuditEvent.objects.get(action="supply_stock.counted", object_id=str(count.pk))
    public = AuditEvent.objects.create(
        actor=admin,
        object_type="accounts.user",
        object_id=str(admin.pk),
        action="record_history.exported",
    )
    stock_use, public_use = (
        WorkspaceUse.objects.create(
            account=reviewer,
            kind=UseKind.VIEWED,
            source=Source.CHANGES,
            filters={"action": event.action},
            rows=1,
        )
        for event in (stock, public)
    )

    scope = ReviewScope(reviewer)
    changes = records_for(Source.CHANGES, scope).filter(pk__in=(stock.pk, public.pk))
    uses = records_for(Source.USES, scope).filter(pk__in=(stock_use.pk, public_use.pk))
    assert set(changes.values_list("pk", flat=True)) == {stock.pk, public.pk}
    assert set(uses.values_list("pk", flat=True)) == {stock_use.pk, public_use.pk}

    if ending == "deactivation":
        reviewer.is_active = False
        reviewer.save(update_fields=["is_active"])
        fresh_scope = ReviewScope(reviewer)
        assert (
            records_for(Source.CHANGES, fresh_scope).filter(pk__in=(stock.pk, public.pk)).get()
            == public
        )
    elif ending == "role":
        reviewer.groups.clear()
    elif ending == "demotion":
        team_services.set_lead(actor=admin, membership=membership, is_lead=False)
    else:
        team_services.remove_member(actor=admin, membership=membership, reason="Reassigned")

    assert changes.get() == public
    assert uses.get() == public_use


def test_held_audit_queries_recheck_catalog_access_after_loss_of_supervisor_role(
    lead, team, boxes, clinic, category, accessioning, make_user, join
):
    from audit_review.models import Source, UseKind, WorkspaceUse
    from audit_review.sources import ReviewScope, records_for
    from region_access.clients import staff_clients

    admin = make_user("directory_admin", "admin")
    reviewer = make_user("directory_reviewer", "supervisor", "technical")
    join(reviewer, team, lead=True)
    boxes.catalog.clients.add(clinic)
    ordinary_item = Catalog.objects.create(key="common", name="Common catalog").items.create(
        name="Envelopes"
    )
    named = record_count(**count_data(lead, team, boxes))
    ordinary = record_count(**count_data(lead, team, ordinary_item))

    category.is_restricted = True
    category.client_may_raise = False
    category.default_team = accessioning
    category.save(update_fields=["is_restricted", "client_may_raise", "default_team"])
    new_request(admin, category, client=clinic)
    RegionPolicy.objects.create(is_enabled=True)
    assert staff_clients(reviewer).filter(pk=clinic.pk).exists()

    use = WorkspaceUse.objects.create(
        account=reviewer,
        kind=UseKind.VIEWED,
        source=Source.CHANGES,
        filters={"action": "supply_stock.counted"},
        rows=2,
    )
    scope = ReviewScope(reviewer)
    changes = records_for(Source.CHANGES, scope).filter(action="supply_stock.counted")
    uses = records_for(Source.USES, scope).filter(pk=use.pk)
    assert set(changes.values_list("object_id", flat=True)) == {str(named.pk), str(ordinary.pk)}
    assert uses.exists()

    reviewer.groups.remove(reviewer.groups.get(name="supervisor"))
    assert supply_stock.lead_memberships(reviewer).filter(team=team).exists()
    assert not staff_clients(reviewer).filter(pk=clinic.pk).exists()
    assert changes.get().object_id == str(ordinary.pk)
    assert not uses.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("ending", ["demotion", "removal"])
def test_concurrent_loss_of_leadership_blocks_and_refuses_count(
    lead, team, boxes, make_user, ending
):
    admin = make_user("lead_admin", "admin")
    membership = lead.team_memberships.get(team=team)
    data = count_data(lead, team, boxes)
    other = {"connected": Event()}
    ended = Event()

    def count():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '12s'")
                cursor.execute("SELECT pg_backend_pid()")
                other["pid"] = cursor.fetchone()[0]
            other["connected"].set()
            with pytest.raises(PermissionDenied):
                record_count(**data)
        finally:
            ended.set()
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if ending == "demotion":
                team_services.set_lead(actor=admin, membership=membership, is_lead=False)
            else:
                team_services.remove_member(actor=admin, membership=membership, reason="Reassigned")
            attempted = pool.submit(count)
            assert _until_waiting_or_ended(other, ended) == "waiting"
        attempted.result(timeout=12)
    assert not SupplyStockCount.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="supply_stock.").exists()


def test_audit_use_filters_and_totals_do_not_expose_stock_across_laboratories(
    lead, team, boxes, make_user, join
):
    from audit_review.models import Source, UseKind, WorkspaceUse
    from audit_review.sources import ReviewScope, describe, records_for

    record_count(**count_data(lead, team, boxes))
    reviewer = make_user("stock_reviewer", "supervisor")
    join(reviewer, team, lead=True)
    outsider = make_user("outside_reviewer", "supervisor")
    default = {"account": reviewer, "kind": UseKind.VIEWED, "rows": 8}
    filtered = WorkspaceUse.objects.create(
        **default, source=Source.CHANGES, filters={"action": "supply_stock.counted"}
    )
    broad = WorkspaceUse.objects.create(**default, source=Source.CHANGES)
    uses = WorkspaceUse.objects.create(**default, source=Source.USES)
    unrelated = WorkspaceUse.objects.create(
        **default, source=Source.CHANGES, filters={"action": "request.assigned"}
    )

    assert not records_for(Source.USES, None).filter(pk=filtered.pk).exists()
    outsider_scope = ReviewScope(outsider)
    outsider_rows = records_for(Source.USES, outsider_scope)
    assert not outsider_rows.filter(pk=filtered.pk).exists()
    assert records_for(Source.USES, ReviewScope(reviewer)).filter(pk=filtered.pk).exists()

    for entry in (broad, uses, unrelated):
        record = outsider_rows.get(pk=entry.pk)
        [row] = describe(Source.USES, [record], outsider_scope)
        assert row.cells[2].text == ("8" if entry == unrelated else "Not shown")

    annex = PerformingLaboratory.objects.create(name="Example Annex", code="ANNEX")
    remote = Team.objects.create(slug="annex", name="Annex", laboratory=annex)
    annex_lead = make_user("annex_lead", "technical")
    join(annex_lead, remote, lead=True)
    record_count(**count_data(annex_lead, remote, boxes))
    assert not records_for(Source.USES, ReviewScope(reviewer)).filter(pk=filtered.pk).exists()


def test_correction_can_amend_date_without_overtaking_the_preceding_observation(lead, team, boxes):
    today = stock_today(team.laboratory)
    previous_day = today - timedelta(days=3)
    record_count(**count_data(lead, team, boxes, counted_on=previous_day))
    newest = record_count(**count_data(lead, team, boxes, counted_on=today))
    with pytest.raises(ValidationError, match="last count's date"):
        record_count(**count_data(lead, team, boxes, counted_on=previous_day))

    def correct(day):
        return record_count(
            **count_data(
                lead, team, boxes, counted_on=day, correct=True, reason="Checked count logs."
            )
        )

    with pytest.raises(ValidationError, match="preceding count"):
        correct(previous_day - timedelta(days=1))
    with pytest.raises(ValidationError, match="today or earlier"):
        correct(today + timedelta(days=1))
    corrected = correct(today - timedelta(days=2))
    assert corrected.corrects == newest and corrected.counted_on == today - timedelta(days=2)
    assert correct(previous_day).corrects == corrected
    newest.refresh_from_db()
    assert newest.counted_on == today


def test_older_count_requires_an_explicit_date_for_a_correction(client, lead, team, boxes):
    today = stock_today(team.laboratory)
    yesterday = today - timedelta(days=1)
    previous = record_count(**count_data(lead, team, boxes, counted_on=yesterday))
    client.force_login(lead)
    data = form_data(client, team, boxes, correct="on", reason="Checked the count log.")
    assert data["counted_on"] is None
    refused = client.post(item_url(team, boxes), {**data, "counted_on": ""})
    assert "counted_on" in refused.context["form"].errors
    assert SupplyStockCount.objects.count() == 1
    assert client.post(item_url(team, boxes), {**data, "counted_on": today}).status_code == 302
    corrected = SupplyStockCount.objects.get(corrects=previous)
    assert corrected.counted_on == today
    assert corrected.quantity == previous.quantity and corrected.minimum == previous.minimum
