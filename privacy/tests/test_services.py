"""Ordinary ticket access, administrative policy and private append-only history."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.utils import timezone

from accounts.models import User
from core import modules
from core.models import AuditEvent
from core.seeding import SeedContext
from desk.models import Channel, EntryKind, RequestEntry, ServiceRequest
from links.seed import seed_setup as seed_links
from privacy import seed, selectors, services
from privacy.models import (
    CheckMethod,
    Disclosure,
    Incident,
    PrivacyRequest,
    RequestKind,
    RequestPeriod,
    Verification,
)
from privacy.permissions import CAPABILITY, request_kind
from region_access import services as regions
from taxonomy.models import RequestCategory
from teams.models import TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db


def _person(name, role, *, patient=False):
    user = User.objects.create(username=name, email=f"{name}@example.invalid")
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    if patient:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label="accounts", codename=CAPABILITY)
        )
    return user


@pytest.fixture
def case():
    admin = _person("setup", "admin")
    actor = _person("worker", "supervisor", patient=True)
    modules.set_enabled(
        actor=admin, key="privacy", enabled=True, expected_revision=0, reason="Example lab."
    )
    group = RequestCategory.objects.create(
        key="privacy-requests", name="Privacy requests", preset="privacy", is_restricted=True
    )
    category = RequestCategory.objects.create(
        key="privacy-access",
        name="Access",
        preset="privacy",
        parent=group,
        is_restricted=True,
    )
    ticket = ServiceRequest.objects.create(
        category=category,
        channel=Channel.PHONE,
        subject="Example",
        team=ensure_default_team(),
        created_by=actor,
    )
    return SimpleNamespace(
        admin=admin,
        actor=actor,
        ticket=ticket,
        today=timezone.localdate(),
        registration=dict(
            actor=actor,
            ticket_id=ticket.pk,
            expected_revision=ticket.revision,
            received_on=timezone.localdate(),
            period_revision=1,
        ),
        period=dict(
            actor=admin, kind="access", days=11, expected_revision=0, reason="Private setup"
        ),
    )


@pytest.fixture
def check(case):
    identity = services.add_method(actor=case.admin, kind="identity", name="Private callback")
    authority = services.add_method(actor=case.admin, kind="authority", name="Written authority")
    return dict(
        actor=case.actor,
        ticket_id=case.ticket.pk,
        expected_revision=case.ticket.revision,
        identity_id=identity.pk,
        authority_id=authority.pk,
    )


def _change(case, revision):
    return dict(actor=case.actor, ticket_id=case.ticket.pk, expected_revision=revision)


def _register(case):
    services.set_period(**case.period)
    return services.register_request(**case.registration)


def test_administration_grants_no_private_access_and_setup_is_not_for_workers(case, check):
    _register(case)
    assert selectors.periods(case.admin).get().days == 11
    assert selectors.methods(case.admin, include_inactive=True).count() == 2
    with pytest.raises(PermissionDenied):
        selectors.methods(case.actor, include_inactive=True)
    with pytest.raises(PermissionDenied):
        services.set_period(**(case.period | {"actor": case.actor}))
    for user in (case.admin, AnonymousUser(), _person("no-role", None, patient=True)):
        with pytest.raises(PermissionDenied):
            selectors.requests(user)
        with pytest.raises(PermissionDenied):
            services.record_verification(**(check | {"actor": user}))
    case.actor.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        services.decide_request(**_change(case, 1), decision="Refused")
    with pytest.raises(PermissionDenied):
        selectors.history(case.actor, case.ticket.pk)


def test_off_hides_records_and_refuses_saves_then_restores_history(case, check):
    registered = _register(case)
    modules.set_enabled(
        actor=case.admin, key="privacy", enabled=False, expected_revision=1, reason="Pause"
    )
    with pytest.raises(modules.ModuleOff):
        selectors.requests(case.actor)
    with pytest.raises(modules.ModuleOff):
        selectors.methods(case.admin)
    with pytest.raises(modules.ModuleOff):
        services.record_verification(**check)
    with pytest.raises(modules.ModuleOff):
        services.set_period(**case.period)
    modules.set_enabled(
        actor=case.admin, key="privacy", enabled=True, expected_revision=2, reason="Resume"
    )
    assert selectors.requests(case.actor).get() == registered


def test_team_and_region_limits_cover_private_history_and_changes(case, check, regional_network):
    _register(case)
    agent = _person("service", "technical", patient=True)
    assert not selectors.requests(agent).exists()
    with pytest.raises(ServiceRequest.DoesNotExist):
        services.record_verification(**(check | {"actor": agent}))
    TeamMembership.objects.create(team=case.ticket.team, user=agent)
    assert selectors.history(agent, case.ticket.pk).count() == 1
    for user in (agent, case.actor, case.admin, regional_network.admin):
        regions.add_grant(
            actor=case.admin,
            user_id=user.pk,
            region_id=regional_network.regions["NORTH"].pk,
            reason="Only northern work.",
        )
    regions.set_policy(actor=case.admin, is_enabled=True, expected_revision=1, reason="Ready")
    assert not selectors.requests(case.actor).exists()
    with pytest.raises(ServiceRequest.DoesNotExist):
        services.decide_request(**_change(case, 1), decision="Refused")


def test_request_kind_requires_protected_preset_and_ordinary_tickets_still_take_checks(case, check):
    assert selectors.request_tickets(case.actor).get() == case.ticket
    assert request_kind(case.ticket) == "access"
    plain = RequestCategory.objects.create(
        key="privacy-request",
        name="Privacy request",
        parent=case.ticket.category.parent,
        is_restricted=True,
    )
    case.ticket.category = plain
    case.ticket.save(update_fields=["category"])
    assert not request_kind(case.ticket)
    assert not selectors.request_tickets(case.actor).exists()
    with pytest.raises(ValidationError, match="Privacy requests"):
        services.register_request(**case.registration)
    assert services.record_verification(**check).ticket == case.ticket


def test_response_period_is_explicit_checked_and_fixed_at_registration(case):
    with pytest.raises(ValidationError, match="administrator"):
        services.register_request(**case.registration)
    for invalid in (0, -1, 32768, None, True):
        with pytest.raises(ValidationError):
            services.set_period(**(case.period | {"days": invalid}))
    services.set_period(**case.period)
    with pytest.raises(ValidationError, match="changed"):
        services.set_period(**case.period)
    with pytest.raises(ValidationError, match="period changed"):
        services.register_request(**(case.registration | {"period_revision": 2}))
    with pytest.raises(ValidationError, match="today"):
        services.register_request(
            **(case.registration | {"received_on": case.today + timedelta(days=1)})
        )
    row = services.register_request(**case.registration)
    assert row.due_on == row.original_due_on == case.today + timedelta(days=11)
    services.set_period(**(case.period | {"days": 9, "expected_revision": 1}))
    assert selectors.periods(case.actor).get().days == 9
    assert selectors.requests(case.actor).get().days == 11
    with pytest.raises(ValidationError, match="already"):
        services.register_request(**case.registration)


def test_one_extension_and_ordered_decision_notification_and_correction(case):
    row = _register(case)
    revised = row.due_on + timedelta(days=5)
    with pytest.raises(ValidationError):
        services.notify_request(**_change(case, 1), notified_on=case.today)
    with pytest.raises(ValidationError):
        services.extend_request(**_change(case, 1), extended_to=revised, extension_reason=" ")
    with pytest.raises(ValidationError):
        services.extend_request(**_change(case, 1), extended_to=row.due_on, extension_reason="Why")
    extension = services.extend_request(
        **_change(case, 1), extended_to=revised, extension_reason="Private review"
    )
    assert extension.original_due_on == row.due_on
    assert extension.due_on == revised
    with pytest.raises(ValidationError, match="once"):
        services.extend_request(
            **_change(case, 2), extended_to=revised + timedelta(days=1), extension_reason="Again"
        )
    with pytest.raises(ValidationError, match="changed"):
        services.decide_request(**_change(case, 1), decision="Stale")
    decision = services.decide_request(**_change(case, 2), decision="Private decision")
    assert decision.decided_by == case.actor
    with pytest.raises(ValidationError):
        services.notify_request(**_change(case, 3), notified_on=case.today - timedelta(days=1))
    services.notify_request(**_change(case, 3), notified_on=case.today)
    correction = dict(
        actor=_person("corrector", "supervisor", patient=True),
        ticket_id=case.ticket.pk,
        expected_revision=4,
        received_on=case.today,
        decision="Private correction",
        extended_to=revised,
        extension_reason="Private review",
        notified_on=case.today,
    )
    with pytest.raises(ValidationError):
        services.correct_request(**correction, reason=" ")
    with pytest.raises(ValidationError):
        services.correct_request(**(correction | {"extended_to": None}), reason="Bypass")
    corrected = services.correct_request(**correction, reason="Private reason")
    assert corrected.decided_by == case.actor and corrected.actor == correction["actor"]
    assert corrected.decided_at == decision.decided_at
    assert selectors.requests(case.actor).get() == corrected
    history = selectors.history(case.actor, case.ticket.pk)
    assert list(history.values_list("revision", flat=True)) == [5, 4, 3, 2, 1]
    assert history.get(revision=4).decision == "Private decision"
    assert not case.ticket.entries.exists()
    events = AuditEvent.objects.filter(action__startswith="privacy.")
    assert events.count() == 6
    assert "Private" not in str(list(events.values("before", "after", "reason")))


def _contact(case, ticket):
    return RequestEntry.objects.create(
        request=ticket,
        author=case.actor,
        kind=EntryKind.CONTACT,
        body="Example",
        contact_direction="to_client",
        contact_channel="phone",
        contact_outcome="spoke_with",
    )


def test_method_retirement_keeps_prior_checks_and_old_method_labels(case, check):
    old = services.record_verification(**check)
    with pytest.raises(ValidationError):
        services.add_method(actor=case.admin, kind="identity", name=" private CALLBACK ")
    with pytest.raises(ValidationError):
        services.record_verification(**(check | {"identity_id": check["authority_id"]}))
    toggle = dict(
        actor=case.admin,
        method_id=check["identity_id"],
        is_active=False,
        expected_revision=1,
        reason="Private reason",
    )
    method = services.set_method_active(**toggle)
    assert method.changes.get().reason == toggle["reason"]
    assert not selectors.methods(case.actor, kind="identity").exists()
    with pytest.raises(ValidationError):
        services.set_method_active(**toggle)
    with pytest.raises(ValidationError):
        services.record_verification(**check)
    assert selectors.verifications(case.actor, case.ticket.pk).get() == old
    assert old.identity.name == "Private callback"
    assert not AuditEvent.objects.filter(reason=toggle["reason"]).exists()
    with pytest.raises(DatabaseError), transaction.atomic():
        CheckMethod.objects.filter(pk=method.pk).update(name="Changed")
    services.set_method_active(**(toggle | {"is_active": True, "expected_revision": 2}))
    assert selectors.methods(case.actor, kind="identity").get() == method


def test_only_contacts_on_same_ticket_and_reasoned_check_corrections(case, check):
    other = ServiceRequest.objects.create(
        category=case.ticket.category,
        channel=Channel.PHONE,
        subject="Other",
        team=case.ticket.team,
        created_by=case.actor,
    )
    note = RequestEntry.objects.create(
        request=case.ticket, author=case.actor, kind=EntryKind.NOTE, body="Example"
    )
    for invalid in (note, _contact(case, other)):
        with pytest.raises(ValidationError, match="logged contact"):
            services.record_verification(**check, contact_id=invalid.pk)
    contact = _contact(case, case.ticket)
    assert selectors.contacts(case.actor, case.ticket.pk).get() == contact
    old = services.record_verification(**check, contact_id=contact.pk)
    new = services.add_method(actor=case.admin, kind="identity", name="In person")
    replace = check | {"identity_id": new.pk, "replaces_id": old.pk}
    with pytest.raises(ValidationError):
        services.record_verification(**replace, contact_id=contact.pk)
    with pytest.raises(ValidationError):
        services.record_verification(**replace, reason="Different contact")
    current = services.record_verification(**replace, contact_id=contact.pk, reason="Wrong option")
    assert current.replaces == old
    with pytest.raises(ValidationError):
        services.record_verification(**replace, contact_id=contact.pk, reason="Already corrected")


def test_history_cannot_be_rewritten_or_deleted(case, check):
    _register(case)
    services.record_verification(**check)
    for model in (PrivacyRequest, RequestPeriod, Verification):
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.update(actor=case.admin)
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.all().delete()


def test_audit_failure_rolls_back_registration(case, monkeypatch):
    services.set_period(**case.period)

    def fail(**kwargs):
        raise RuntimeError("No audit")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="No audit"):
        services.register_request(**case.registration)
    assert not PrivacyRequest.objects.exists()


def test_examples_are_only_loaded_in_a_fresh_demo():
    admin = _person("demo_admin", "admin")
    actor = _person("demo_supervisor", "supervisor", patient=True)
    ctx = SeedContext(password="", created={"requests": {"example": True}})
    seed.seed_setup(ctx)
    seed.seed_records(ctx)
    assert not modules.is_enabled("privacy")
    ctx = SeedContext(password="", created=ctx.created, fresh_demo=True)
    seed_links(ctx)
    seed.seed_setup(ctx)
    seed.seed_records(ctx)
    assert selectors.periods(admin).count() == len(RequestKind)
    assert selectors.requests(actor).get(kind="access").notified_on
    assert selectors.requests(actor).get(kind="accounting").extended_to
    assert Verification.objects.count() == 2

    assert Disclosure.objects.get().ticket == ctx.created["privacy"]["accounting"]
    assert Incident.objects.get().ticket == ctx.created["privacy"]["access"]


@pytest.mark.django_db(transaction=True)
def test_simultaneous_extensions_can_only_commit_once(case):
    row = _register(case)
    ready = Barrier(2)

    def extend(days):
        try:
            ready.wait(timeout=30)
            saved = services.extend_request(
                **_change(case, 1),
                extended_to=row.due_on + timedelta(days=days),
                extension_reason="Review archive",
            )
            return saved.revision
        except ValidationError as exc:
            assert exc.messages == [services.STALE]
            return 0
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(extend, [2, 3])) == [0, 2]
    assert PrivacyRequest.objects.count() == 2
    assert AuditEvent.objects.filter(action="privacy.request_extend").count() == 1
