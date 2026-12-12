"""Decision queues and deferred notice delivery check the same portal grant."""

# ruff: noqa: F811 - shared request form fixtures
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from approvals import client_workflow, notices
from approvals.reminders import notice_reminders
from approvals.tests.test_runtime import correct, details, step, waiting
from clients.models import PortalAccess
from desk import notifications
from jobs.models import Notice
from request_forms.models import Audience, TemplateField
from request_forms.tests.conftest import (  # noqa: F401
    admin,
    catalog,
    clinic,
    colleague,
    group,
    logistics,
    make_user,
    other_org,
    outsider,
    pickup,
    pickup_category,
    portal_user,
)
from request_forms.tests.test_values import portal_raise, staff_raise

pytestmark = pytest.mark.django_db


def requests_for(ticket):
    return Notice.objects.filter(topic=notices.TOPIC, object_id=ticket.pk)


def test_only_eligible_clients_receive_a_sign_in_link_and_queue_entry(
    client, pickup, portal_user, colleague, outsider, settings
):
    settings.PUBLIC_URL = "https://example.invalid"
    PortalAccess.objects.filter(user__in=[colleague, portal_user, outsider]).update(
        approve_organization=True
    )
    step(pickup, 1, client_approval=True, reminder_hours=1)
    ticket = portal_raise(portal_user, pickup, {"count": 27}, subject="Private example subject")
    asked = requests_for(ticket).get()
    assert asked.recipient == colleague and asked.events == ["approval_asked"]
    rendered = notices.prepare(asked)
    assert rendered.to == colleague.email and ticket.number in rendered.body
    assert (
        notifications.sign_in_url(reverse("portal:request-detail", args=[ticket.number]))
        in rendered.body
    )
    assert ticket.subject not in rendered.body + rendered.subject
    assert waiting(ticket).slot.instructions not in rendered.body
    for user, total in ((colleague, 1), (portal_user, 0), (outsider, 0)):
        client.force_login(user)
        page = client.get(reverse("portal:home"))
        queue = page.context["queues"]["decisions"]
        assert queue.count == total
        assert (b'id="portal-decisions"' in page.content) == bool(total)
        filtered = client.get(queue.url)
        assert filtered.context["page_obj"].paginator.count == total
        assert (ticket.number.encode() in filtered.content) == bool(total)

    then = waiting(ticket).asked_at + timedelta(hours=1)
    assert notice_reminders(now=then)["notices"] == 1
    reminder = requests_for(ticket).get(events=["approval_reminder"])
    assert notices.prepare(reminder).to == colleague.email
    assert notice_reminders(now=then)["notices"] == 0
    client_workflow.decide(**details(ticket, colleague), outcome="approved", reason="Confirmed")
    assert notices.prepare(asked) is None
    assert notices.prepare(reminder) is None
    client.force_login(colleague)
    assert client.get(queue.url).context["page_obj"].paginator.count == 0


def test_portal_notice_rechecks_expiry_grant_and_current_visibility(pickup, portal_user, colleague):
    grant = PortalAccess.objects.filter(user=colleague)
    grant.update(approve_organization=True)
    amount = pickup.fields.get(key="count")
    step(pickup, 1, client_approval=True, amount_field=amount)
    ticket = portal_raise(portal_user, pickup, {"count": 8})
    notice = requests_for(ticket).get()
    assert notices.prepare(notice).to == colleague.email
    grant.update(ends_at=timezone.now() - timedelta(minutes=1))
    assert notices.prepare(notice) is None
    grant.update(ends_at=None, approve_organization=False)
    assert notices.prepare(notice) is None
    grant.update(approve_organization=True)
    assert notices.prepare(notice).to == colleague.email
    TemplateField.objects.filter(pk=amount.pk).update(audience=Audience.STAFF)
    assert notices.prepare(notice) is None


def test_expired_target_escalates_to_staff_and_never_sends_a_staff_link_to_client(
    pickup, portal_user, colleague, admin
):
    PortalAccess.objects.filter(user=colleague).update(approve_organization=True)
    step(pickup, 1, client_approval=True, target_hours=1)
    ticket = portal_raise(portal_user, pickup, {"count": 1})
    ask = waiting(ticket)
    assert notice_reminders(now=ask.due_at + timedelta(seconds=1))["escalations"] == 1
    escalation = requests_for(ticket).get(events=["approval_overdue"])
    assert escalation.recipient == admin and not escalation.data.get("portal")
    assert notices.prepare(escalation) is None  # The clock has not yet reached the target.
    notice = requests_for(ticket).get(recipient=colleague)
    notice.data.pop("portal")
    assert notices.prepare(notice) is None


def test_first_visible_amount_notifies_once_without_moving_the_deadline(
    pickup, clinic, admin, colleague
):
    PortalAccess.objects.filter(user=colleague).update(approve_organization=True)
    step(
        pickup, 1, client_approval=True, amount_field=pickup.fields.get(key="count"), target_hours=6
    )
    ticket = staff_raise(admin, pickup, {}, client=clinic, details_not_known=True)
    original = waiting(ticket)
    assert not requests_for(ticket).exists()
    correct(ticket, admin, count=4)
    asked = requests_for(ticket).get()
    assert notices.prepare(asked).to == colleague.email
    correct(ticket, admin, count=6)
    assert requests_for(ticket).count() == 1
    correct(ticket, admin, count=None)
    assert notices.prepare(asked) is None
    correct(ticket, admin, count=3)
    assert requests_for(ticket).count() == 2
    assert waiting(ticket) == original and waiting(ticket).due_at == original.due_at
