"""Quality status changes use the permanent origin and current CAPA links."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.db import OperationalError, connections, transaction

from accounts.models import User
from core.models import LabModule
from core.modules import ModuleOff
from inbound.models import Scope
from inbound.services import lock_system, revoke_token
from inbound.tests import test_quality as inbound
from jobs.locks import is_lock_unavailable
from nonconformance import capa_services, services
from nonconformance.models import Capa, CapaStatus, Nonconformance, Status
from nonconformance.tests import test_capa_services as work
from nonconformance.tests import test_capa_verification as verification
from webhooks import dispatch, quality
from webhooks.models import Delivery, Event, Subscription

pytestmark = pytest.mark.django_db


def staff(name, role):
    actor = User.objects.create_user(name, f"{name}@example.invalid")
    actor.groups.add(Group.objects.get_or_create(name=role)[0])
    return actor


@pytest.fixture
def ctx(settings, monkeypatch):
    sent = []
    monkeypatch.setattr(dispatch, "deliver", sent.append)
    settings.PUBLIC_URL = inbound.ORIGIN
    module = LabModule.objects.create(key="nonconformance", is_enabled=True)
    admin = staff("review-admin", "admin")
    systems = {}
    destinations = {}
    for key in ("first", "second"):
        systems[key] = inbound.connect(admin, key)
        url = f"https://{key}.example/updates"
        destinations[key] = {"system": key, "url": url}
        Subscription.objects.create(
            connection=systems[key],
            destination=key,
            url=url,
            events=[Event.NC, Event.CAPA],
            changed_by=admin,
        )
    settings.WEBHOOK_DESTINATIONS = json.dumps(destinations)
    return SimpleNamespace(
        admin=admin,
        module=module,
        sent=sent,
        lead=staff("reviewer", "supervisor"),
        lead2=staff("closer", "supervisor"),
        agent=staff("owner", "client_services"),
        tech=staff("worker", "technical"),
        **systems,
    )


def opened(ctx, connection, key="source"):
    api = inbound.issue(ctx.admin, connection, scopes=[Scope.NC_OPEN])
    response = inbound.post(api, key=key)
    assert response.status_code == 201
    return Nonconformance.objects.get(number=response.json()["number"])


def move(ctx, nc, status=Status.INVESTIGATING):
    return services.change_status(
        actor=ctx.lead, nc=nc, expected_revision=nc.revision, status=status, reason="Review."
    )


def open_capa(ctx, nc):
    return capa_services.open_from_nonconformance(
        actor=ctx.admin,
        nc=nc,
        expected_revision=nc.revision,
        owner=ctx.agent,
        title="Printing delays",
        problem="Repeated reports of a printer fault.",
        reason="Coordinate the repairs.",
    )


@pytest.fixture
def linked(ctx):
    ctx.capa = open_capa(ctx, opened(ctx, ctx.first))
    return ctx


def test_origin_survives_reference_removal_and_another_systems_reference(ctx):
    nc = opened(ctx, ctx.first)
    revoke_token(actor=ctx.admin, token_id=ctx.first.tokens.get().pk, reason="Intake complete.")
    inbound.unlink(ctx.admin, nc.external_origin.reference)
    nc.refresh_from_db()
    services.link_record(
        actor=ctx.admin,
        nc=nc,
        expected_revision=nc.revision,
        system=ctx.second.system,
        role="involved",
        reason="A separate report.",
        **inbound.EXTRA,
    )
    nc.refresh_from_db()
    assert not Delivery.objects.exists()
    moved = move(ctx, nc)
    delivery = Delivery.objects.get()
    assert delivery.subscription.connection == ctx.first
    assert delivery.event == Event.NC and delivery.nonconformance_id == nc.pk
    assert (delivery.number, delivery.revision, delivery.status_code) == (
        nc.number,
        moved.revision,
        Status.INVESTIGATING,
    )
    assert dispatch.deliver_due()["sent"] == 1
    assert ctx.sent == [delivery]


def test_staff_record_with_a_reference_confers_no_access(ctx):
    nc = work.make_nc(ctx)
    services.link_record(
        actor=ctx.admin,
        nc=nc,
        expected_revision=nc.revision,
        system=ctx.first.system,
        role="involved",
        reason="A separate report.",
        **inbound.EXTRA,
    )
    nc = move(ctx, work.fresh(nc))
    ctx.capa = open_capa(ctx, nc)
    work.status(ctx, CapaStatus.INVESTIGATING)
    assert not Delivery.objects.exists()


def test_nonconformance_closing_and_reopening_only_report_status_changes(ctx):
    nc = opened(ctx, ctx.first)
    nc = services.set_owner(
        actor=ctx.admin, nc=nc, expected_revision=nc.revision, owner=ctx.agent, reason="Review."
    )
    moved = move(ctx, nc, Status.VERIFICATION)
    nc = services.record_impact(
        actor=ctx.agent,
        nc=moved,
        expected_revision=moved.revision,
        impact="none",
        impact_assessment="None.",
        reason="Reviewed.",
    )
    nc = services.record_effectiveness(
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        result="no_action_needed",
        note="Done.",
    )
    work.no_capa(ctx, nc)
    closed = work.close_nc(ctx, nc)
    reopened = services.reopen(
        actor=ctx.lead, nc=closed, expected_revision=closed.revision, reason="Check again."
    )
    assert list(Delivery.objects.order_by("pk").values_list("revision", "status_code")) == [
        (moved.revision, Status.VERIFICATION),
        (closed.revision, Status.CLOSED),
        (reopened.revision, Status.INVESTIGATING),
    ]


def test_plan_decisions_closure_and_reopening(linked):
    c = linked
    assert not Delivery.objects.exists()
    work.to_plan_approval(c)
    capa_services.return_plan(
        actor=c.agent, capa=c.capa, expected_revision=work.rev(c), reason="Revise."
    )
    work.submit(c)
    capa_services.reject_plan(
        actor=c.lead, capa=c.capa, expected_revision=work.rev(c), reason="Adjust."
    )
    work.submit(c)
    work.approve(c)
    work.finish(c)
    work.verify(c)
    work.status(c, CapaStatus.EFFECTIVENESS_CHECK)
    work.check(c)
    work.close(c)
    reopened = work.reopen(c)
    deliveries = Delivery.objects.order_by("pk")
    assert list(deliveries.values_list("status_code", flat=True)) == [
        CapaStatus.PLAN_APPROVAL,
        CapaStatus.INVESTIGATING,
        CapaStatus.PLAN_APPROVAL,
        CapaStatus.INVESTIGATING,
        CapaStatus.PLAN_APPROVAL,
        CapaStatus.IMPLEMENTING,
        CapaStatus.EFFECTIVENESS_CHECK,
        CapaStatus.CLOSED,
        CapaStatus.IMPLEMENTING,
    ]
    assert deliveries.last().revision == reopened.revision
    assert not deliveries.exclude(
        subscription__connection=c.first, event=Event.CAPA, capa=c.capa, number=c.capa.number
    ).exists()


@pytest.mark.parametrize("failure", ["check", "verification"])
def test_return_to_implementing_after_failure(linked, failure):
    if failure == "check":
        work.to_effectiveness(linked)
        work.check(linked, result="not_effective")
    else:
        verification._checked_before_verification(linked)
        work.verify(linked, actor=linked.lead, result="not_verified", note="Incomplete.")
    assert list(Delivery.objects.order_by("pk").values_list("status_code", flat=True)) == [
        CapaStatus.PLAN_APPROVAL,
        CapaStatus.IMPLEMENTING,
        CapaStatus.EFFECTIVENESS_CHECK,
        CapaStatus.IMPLEMENTING,
    ]


def test_one_notice_per_receiver_and_only_for_current_links(linked):
    first = linked.capa.nonconformance_links.get()
    other = work.link_nc(linked, opened(linked, linked.first, "another"))
    work.link_nc(linked, opened(linked, linked.second))
    work.status(linked, CapaStatus.INVESTIGATING)
    assert Delivery.objects.count() == 2
    pending = Delivery.objects.get(subscription__connection=linked.first)
    lock_system(linked.first.system_id, shared=True)
    for link in (first, other):
        assert quality.permitted(pending)
        capa_services.unlink_nonconformance(
            actor=linked.admin,
            capa=linked.capa,
            expected_revision=work.rev(linked),
            link=link,
            reason="Separate review.",
        )
    assert not quality.permitted(pending)
    work.status(linked, CapaStatus.OPEN)
    counts = dispatch.deliver_due()
    assert counts["not_sent"] == 1
    assert counts["sent"] == 2
    assert {item.subscription.connection_id for item in linked.sent} == {linked.second.pk}
    assert {item.status_code for item in linked.sent} == {CapaStatus.INVESTIGATING, CapaStatus.OPEN}


def test_module_switch_blocks_pending_and_new_changes(linked):
    nc = move(linked, opened(linked, linked.second))
    work.status(linked, CapaStatus.INVESTIGATING)
    linked.module.is_enabled = False
    linked.module.save()
    with pytest.raises(ModuleOff):
        move(linked, nc, Status.OPEN)
    with pytest.raises(ModuleOff):
        work.status(linked, CapaStatus.OPEN)
    assert dispatch.deliver_due()["not_sent"] == 2
    assert not linked.sent


def test_rolled_back_status_changes_leave_no_notices(linked):
    nc = opened(linked, linked.second)
    with transaction.atomic():
        move(linked, nc)
        work.status(linked, CapaStatus.INVESTIGATING)
        assert Delivery.objects.count() == 2
        transaction.set_rollback(True)
    assert work.fresh(nc).status == Status.OPEN
    assert work.cur(linked).status == CapaStatus.OPEN
    assert not Delivery.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_delivery_holds_module_and_capa_against_concurrent_unlink(linked):
    work.status(linked, CapaStatus.INVESTIGATING)
    delivery = Delivery.objects.get()

    def try_change():
        try:
            for model, pk in [(LabModule, linked.module.pk), (Capa, linked.capa.pk)]:
                with pytest.raises(OperationalError) as error, transaction.atomic():
                    model.objects.select_for_update(nowait=True).get(pk=pk)
                assert is_lock_unavailable(error.value)
        finally:
            connections.close_all()

    with transaction.atomic():
        lock_system(linked.first.system_id, shared=True)
        assert quality.permitted(delivery)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(try_change).result(timeout=10)
