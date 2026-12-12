"""Client approvals must stay within the current portal read grant."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.approvers import can_approve, eligible_approvers, hold_approvers
from clients.models import ClientSite, PortalAccess
from clients.services import reset_portal_access, set_portal_access, update_client
from core.models import AuditEvent
from desk.models import Channel, ServiceRequest
from desk.portal_scope import portal_requests
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(make_user):
    return make_user("manager", "account_manager")


@pytest.fixture
def portal(make_user, clinic):
    return make_user("reviewer", client=clinic)


@pytest.fixture
def site(clinic):
    return ClientSite.objects.create(client=clinic, name="North office", code="N")


@pytest.fixture
def ticket(clinic, manager, site):
    return ServiceRequest.objects.create(
        number="REQ-000001",
        client=clinic,
        site=site,
        category=RequestCategory.objects.create(name="General", key="general"),
        channel=Channel.EMAIL,
        team=Team.objects.create(name="Examples", slug="examples"),
        created_by=manager,
        subject="Example request",
    )


def grant(manager, portal, **scope):
    return set_portal_access(
        actor=manager,
        user_id=portal.pk,
        expected_client_id=portal.client_id,
        **scope,
    )


def test_explicit_approval_and_actual_read_scope_both_required(
    ticket, portal, manager, site, clinic
):
    other = ClientSite.objects.create(client=clinic, name="Other office")
    access = grant(manager, portal, whole_organization=True)
    assert not can_approve(portal, ticket)
    assert not clinic.allow_self_approval and not access.approve_organization
    assert portal_requests(portal).filter(pk=ticket.pk).exists()
    access = grant(
        manager,
        portal,
        sites=[site, other],
        approval_sites=[site],
        reason="North budget holder",
        expected_revision=1,
    )
    assert hold_approvers(ticket) == [portal]
    assert can_approve(portal, ticket) and not can_approve(manager, ticket)
    ticket.site = other
    assert not can_approve(portal, ticket)
    ticket.site = None
    assert not can_approve(portal, ticket)
    ticket.site = site
    access.sites.remove(site)
    assert not can_approve(portal, ticket)
    assert not access.approval_sites_in_scope()


def test_category_and_self_approval_follow_portal_visibility(
    ticket, portal, manager, clinic, make_user
):
    other = make_user("other", client=clinic)
    for account in (portal, other):
        grant(manager, account, whole_organization=True, approve_organization=True)
    ticket.channel = Channel.PORTAL
    ticket.created_by = portal
    ticket.save()
    assert list(eligible_approvers(ticket)) == [other]
    update_client(
        actor=manager,
        client_id=clinic.pk,
        expected_revision=1,
        reason="Single approver",
        allow_self_approval=True,
    )
    assert set(eligible_approvers(ticket)) == {portal, other}
    RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
    assert hold_approvers(ticket) == [portal]
    assert not portal_requests(other).filter(pk=ticket.pk).exists()
    RequestCategory.objects.filter(pk=ticket.category_id).update(
        preset="privacy", is_restricted=False
    )
    assert not portal_requests(portal).filter(pk=ticket.pk).exists()
    assert not eligible_approvers(ticket).exists()


def test_inactive_ended_foreign_and_unscoped_fail_closed(
    ticket, portal, manager, clinic, water, site
):
    access = grant(manager, portal, whole_organization=True, approve_organization=True)
    ticket.site = None
    assert can_approve(portal, ticket)
    ticket.client = None
    assert not eligible_approvers(ticket).exists()
    ticket.client = water
    assert not can_approve(portal, ticket)
    ticket.client = clinic
    ticket.site = site
    for obj in (site, clinic, portal):
        qs = type(obj).objects.filter(pk=obj.pk)
        qs.update(is_active=False)
        assert not can_approve(portal, ticket)
        qs.update(is_active=True)
        assert can_approve(portal, ticket)
    PortalAccess.objects.filter(pk=access.pk).update(ends_at=timezone.now() - timedelta(days=1))
    assert hold_approvers(ticket) == []


def test_only_managers_can_grant_within_active_read_scope(
    manager, make_user, portal, clinic, water, site
):
    outsider = make_user("outsider", "technical")
    with pytest.raises(PermissionDenied):
        grant(outsider, portal, whole_organization=True, approve_organization=True)
    with pytest.raises(PermissionDenied):
        update_client(
            actor=outsider,
            client_id=clinic.pk,
            expected_revision=1,
            reason="Attempt",
            allow_self_approval=True,
        )
    other = ClientSite.objects.create(client=clinic, name="Other office")
    foreign = ClientSite.objects.create(client=water, name="Different client")
    for scope in [
        {"sites": [site], "approve_organization": True},
        {"sites": [site], "approval_sites": [other]},
        {"whole_organization": True, "approval_sites": [foreign]},
        {"whole_organization": True, "approve_organization": True, "approval_sites": [site]},
    ]:
        with pytest.raises(ValidationError):
            grant(manager, portal, **scope)
    ClientSite.objects.filter(pk=site.pk).update(is_active=False)
    with pytest.raises(ValidationError):
        grant(manager, portal, whole_organization=True, approval_sites=[site])
    assert not PortalAccess.objects.exists()


def test_set_access_replaces_grant_with_reason_and_rejects_old_forms(
    client, manager, clinic, portal, site
):
    edit = reverse("clients:portal-access-edit", args=[clinic.pk, portal.pk])
    client.force_login(manager)
    data = {
        "scope": "sites",
        "sites": [site.pk],
        "approval_sites": [site.pk],
        "expected_revision": 0,
    }
    assert client.post(edit, data).status_code == 302
    page = client.get(edit)
    assert page.context["form"]["approval_sites"].value() == [site.pk]
    assert b"Approve for North office" in page.content
    event = AuditEvent.objects.get(action="portal_access.set")
    assert event.after["approval_sites"] == [site.pk] and event.actor == manager
    data = {"scope": "organization", "approve_organization": "on", "expected_revision": 1}
    assert client.post(edit, data).status_code == 200
    data["reason"] = "Now covers all offices"
    assert client.post(edit, data).status_code == 302
    assert client.post(edit, data).status_code == 200
    access = PortalAccess.objects.get(user=portal)
    assert (
        access.revision == 2 and access.approve_organization and not access.approval_sites.exists()
    )
    event = AuditEvent.objects.get(action="portal_access.set", reason=data["reason"])
    assert event.before["approval_sites"] == [site.pk] and event.after["approve_organization"]
    assert (
        client.post(
            edit, {"scope": "organization", "reason": "Handed over", "expected_revision": 2}
        ).status_code
        == 302
    )
    access.refresh_from_db()
    assert not access.approve_organization and not access.approval_sites.exists()
    assert access.whole_organization


def test_organization_self_approval_requires_reason_and_revision(client, manager, clinic):
    edit = reverse("clients:client-edit", args=[clinic.pk])
    client.force_login(manager)
    assert b"Allow portal approvers to decide tickets they raised" in client.get(edit).content
    data = {
        "name": clinic.name,
        "is_active": "on",
        "allow_self_approval": "on",
        "expected_revision": 1,
    }
    assert client.post(edit, data).status_code == 200
    data["reason"] = "Only one budget holder"
    assert client.post(edit, data).status_code == 302
    assert client.post(edit, data).status_code == 200
    event = AuditEvent.objects.get(action="client.updated")
    assert not event.before["allow_self_approval"] and event.after["allow_self_approval"]
    assert event.actor == manager and event.reason == data["reason"]


@pytest.mark.parametrize("scope", ["organization", "sites"])
def test_reset_and_database_moves_cannot_restore_approval(
    scope, manager, clinic, portal, site, water
):
    choices = (
        {"approve_organization": True} if scope == "organization" else {"approval_sites": [site]}
    )
    access = grant(manager, portal, whole_organization=True, **choices)
    reset_portal_access(actor=manager, user_id=portal.pk, expected_client_id=clinic.pk)
    event = AuditEvent.objects.get(action="portal_access.reset")
    assert event.before["approve_organization"] or event.before["approval_sites"] == [site.pk]
    access.refresh_from_db()
    assert not access.approve_organization and not access.approval_sites.exists()
    grant(
        manager,
        portal,
        whole_organization=True,
        reason="New assignment",
        expected_revision=2,
        **choices,
    )
    for org in (water, clinic):
        User.objects.filter(pk=portal.pk).update(client=org)
        access.refresh_from_db()
        assert not access.approve_organization and not access.approval_sites.exists()


@pytest.mark.django_db(transaction=True)
def test_external_decision_holds_even_the_absence_of_approvers(ticket, manager, portal):
    from desk.tests.test_review_assignment_lock_order_verify3 import Session

    with transaction.atomic():
        assert hold_approvers(ticket) == []
        writer = Session(
            lambda: grant(manager, portal, whole_organization=True, approve_organization=True)
        ).start()
        assert writer.waiting_or_ended() == "waiting", writer.error
        assert not eligible_approvers(ticket).exists()
    assert writer.join() == "done", writer.error
    assert can_approve(portal, ticket)
    with transaction.atomic():
        assert hold_approvers(ticket) == [portal]
        removal = Session(
            lambda: reset_portal_access(
                actor=manager, user_id=portal.pk, expected_client_id=portal.client_id
            )
        ).start()
        assert removal.waiting_or_ended() == "waiting", removal.error
    assert removal.join() == "done", removal.error
    assert not can_approve(portal, ticket)


@pytest.mark.django_db(transaction=True)
def test_decision_refuses_a_contested_grant_but_not_another_sites_account(
    ticket, manager, portal, clinic, site, make_user
):
    from desk.tests.test_review_assignment_lock_order_verify3 import Held

    other = make_user("other", client=clinic)
    other_site = ClientSite.objects.create(client=clinic, name="Other office")
    grant(manager, portal, whole_organization=True, approval_sites=[site])
    grant(manager, other, whole_organization=True, approval_sites=[other_site])
    busy = Held(lambda: User.objects.select_for_update().get(pk=other.pk))
    try:
        with transaction.atomic():
            assert hold_approvers(ticket) == [portal]
    finally:
        busy.release()
    busy = Held(lambda: PortalAccess.objects.select_for_update().get(user=portal))
    try:
        with (
            transaction.atomic(),
            pytest.raises(ValidationError, match="Portal access is changing"),
        ):
            hold_approvers(ticket)
    finally:
        busy.release()
