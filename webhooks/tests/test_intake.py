"""A synthetic assistant opening a ticket through the API and a scheduler delivery."""

import json

import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from assistants.models import DeskAction
from assistants.tests.test_action_tools import call, connect
from assistants.tests.test_action_tools import enabled as enabled
from assistants.tests.test_authorization import choice as choice
from assistants.tests.test_intake_tools import log_args, portal_args
from assistants.tests.test_intake_tools import service as service
from assistants.tests.test_ticket_tools import desk as desk
from inbound import services
from jobs import runner
from jobs.models import JobOutcome
from links.models import ExternalSystem
from webhooks.models import Delivery, Event, State
from webhooks.services import configure

from .test_destinations import RECEIVER, URL, keys, posted
from .test_destinations import channel as channel

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("action", [DeskAction.LOG, DeskAction.RAISE])
def test_one_opening_one_delivery(settings, channel, desk, enabled, service, choice, action):
    settings.WEBHOOK_DESTINATIONS = json.dumps({"dispatch": RECEIVER})
    settings.WEBHOOK_SIGNING_KEYS = keys(bytes(range(32)))
    admin = User.objects.create_user("subscription_admin")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(key="partner", name="Office dispatch")
    connection = services.connect(actor=admin, system_id=system.pk)
    services.set_policy(
        actor=admin,
        connection_id=connection.pk,
        expected_revision=connection.revision,
        clients=[desk.client],
        sites=[desk.site],
        categories=[desk.category],
        reason="Notify this office about tickets for its site.",
    )
    configure(
        actor=admin,
        connection_id=connection.pk,
        destination="dispatch",
        expected_url=URL,
        events=[Event.OPENED],
        expected_revision=0,
        reason="Keep the office informed.",
    )
    portal = action == DeskAction.RAISE
    client = connect(choice, enabled, desk.portal if portal else desk.staff, action)
    args = (portal_args if portal else log_args)(client, desk)
    args["site_id"] = desk.site.pk
    opened = call(client, action, args)["result"]
    assert not opened["isError"]
    assert call(client, action, args)["result"] == opened
    channel.net.getaddrinfo.assert_not_called()

    (result,) = runner.run(only=["send_webhooks"])
    assert result.outcome == JobOutcome.SUCCEEDED
    assert result.counts["sent"] == 1
    (again,) = runner.run(only=["send_webhooks"])
    assert again.counts["sent"] == 0
    delivery = Delivery.objects.get()
    assert delivery.state == State.SENT and delivery.history.count() == 1
    data = opened["structuredContent"]
    assert delivery.revision == data["revision"] == delivery.ticket.revision
    _, headers, body = posted(channel)
    assert headers["Webhook-Id"] == str(delivery.event_id)
    assert json.loads(body) == {"type": "ticket.opened", "data": {"number": data["number"]}}
