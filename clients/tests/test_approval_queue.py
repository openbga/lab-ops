"""The portal decision queue must agree with the live authority and amount checks."""

# ruff: noqa: F811 - shared form fixtures
import pytest
from django.utils import timezone

from approvals import workflow
from approvals.tests.test_runtime import details, step
from clients.approvers import awaiting_decision
from clients.models import ClientSite, PortalAccess
from desk.models import Status
from request_forms.models import Audience
from request_forms.tests.conftest import (  # noqa: F401
    agent,
    catalog,
    colleague,
    group,
    logistics,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def test_queue_rechecks_grant_site_raiser_and_visible_amount(
    pickup, clinic, agent, portal_user, colleague, django_assert_num_queries
):
    amount = pickup.fields.get(key="count")
    step(pickup, 1, client_approval=True, amount_field=amount)
    site = ClientSite.objects.create(client=clinic, name="Annex")
    own = portal_raise(portal_user, pickup, {"count": 1}, site=site)
    other = staff_raise(agent, pickup, {"count": 2}, client=clinic, site=site)
    no_site = staff_raise(agent, pickup, {"count": 3}, client=clinic)
    assert not awaiting_decision(agent).exists()
    assert not awaiting_decision(portal_user).exists()
    portal_user.portal_access.approval_sites.add(site)
    assert list(awaiting_decision(portal_user)) == [other]
    clinic.allow_self_approval = True
    clinic.save()
    assert set(awaiting_decision(portal_user)) == {own, other}
    PortalAccess.objects.filter(user=colleague).update(approve_organization=True)
    queue = awaiting_decision(colleague)
    with django_assert_num_queries(1):
        assert set(queue) == {own, other, no_site}
    site.is_active = False
    site.save()
    assert list(awaiting_decision(colleague)) == [no_site]
    amount.audience = Audience.STAFF
    amount.save()
    assert not awaiting_decision(colleague).exists()


def test_queue_omits_staff_wait_and_closed_tickets(pickup, clinic, agent, colleague):
    step(pickup, 1, agent)
    step(pickup, 2, client_approval=True)
    PortalAccess.objects.filter(user=colleague).update(approve_organization=True)
    ticket = staff_raise(agent, pickup, {"count": 1}, client=clinic)
    assert not awaiting_decision(colleague).exists()
    ticket = workflow.decide(**details(ticket, agent), outcome="approved")
    assert list(awaiting_decision(colleague)) == [ticket]
    ticket.status = Status.CLOSED
    ticket.resolved_at = ticket.closed_at = timezone.now()
    ticket.save()
    assert not awaiting_decision(colleague).exists()
