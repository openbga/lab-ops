"""The change list and its saved filters follow the current ticket email permissions."""

import pytest
from django.contrib.auth.models import Permission

from audit_review.models import Source
from audit_review.sources import ReviewScope, records_for
from region_access.models import RegionGrant, RegionPolicy
from ticket_mail import intake, policy, review
from ticket_mail.models import Review
from ticket_mail.provider import ParsedMail
from ticket_mail.tests.test_provider import key_pair

from .conftest import review_permission
from .test_workspace import REASON_TEXT, SNAPSHOT_TEXT, event, url

pytestmark = pytest.mark.django_db

HELD = {"ticket_mail.received", "ticket_mail.read", "ticket_mail.released", "ticket_mail.dismissed"}
CONFIGURED = "ticket_mail.configured"


@pytest.fixture
def patient():
    return Permission.objects.get(
        content_type__app_label="accounts", codename="view_patient_information"
    )


@pytest.fixture
def administrator(make_user):
    user = make_user("administrator", "admin")
    user.user_permissions.add(review_permission())
    return user


@pytest.fixture
def mailbox(settings, administrator, category, reviewer, patient):
    settings.TICKET_MAIL_ADDRESS = "desk@inbound.example.invalid"
    settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()[1]
    category.client_may_raise = True
    category.save(update_fields=["client_may_raise"])
    mailbox = policy.save(
        actor=administrator,
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason=REASON_TEXT,
    )
    reviewer.user_permissions.add(patient)
    receipt = intake.receive(
        ParsedMail(
            sender="sender@example.invalid",
            recipient=settings.TICKET_MAIL_ADDRESS,
            subject="Synthetic held subject",
            body="Synthetic held body",
            message_id="<held@example.invalid>",
        ),
        raw_digest="d" * 64,
    )
    held = review.read(actor=reviewer, pk=receipt.heldmessage.pk)
    review.decide(actor=reviewer, pk=held.pk, release=False, reason=REASON_TEXT)
    event(reviewer, Review(pk=999), action="ticket_mail.released")
    return mailbox


def actions(reader):
    scope = ReviewScope(reader) if reader else None
    return set(records_for(Source.CHANGES, scope).values_list("action", flat=True))


def test_mail_and_configuration_need_separate_grants_and_unrestricted_regions(
    mailbox, administrator, reviewer, patient, agent, clinic
):
    # The mailbox's own receipt events must not grant visibility to other machine events.
    event(mailbox.actor, clinic, action="client.updated")
    event(agent, clinic, action="client.created")
    agent.user_permissions.add(patient, review_permission())
    assert actions(None) == actions(agent) == {"client.created"}
    assert actions(administrator) == {"client.created", CONFIGURED}
    assert actions(reviewer) == {"client.created", *HELD}
    administrator.user_permissions.add(patient)
    assert actions(administrator) == {"client.created", CONFIGURED, *HELD}
    RegionPolicy.objects.create(is_enabled=True)
    assert not actions(administrator)
    assert not actions(reviewer)
    RegionGrant.objects.create(user=administrator, granted_by=administrator)
    assert actions(administrator) == {"client.created", CONFIGURED, *HELD}


def test_old_exports_and_filters_follow_revocation(client, mailbox, reviewer, patient):
    client.force_login(reviewer)
    page = client.get(url("changes"))
    export = page.context["export_url"]
    assert page.context["total"] == len(HELD)
    assert client.get(url("people")).context["summary"].totals["changes"] == len(HELD)
    for content in (page.content.decode(), client.get(export).content.decode()):
        assert "Ticket mail received" in content
        for private in ("sender@example.invalid", "Synthetic held", SNAPSHOT_TEXT, REASON_TEXT):
            assert private not in content
    client.get(url("changes", action="ticket_mail.read"))
    assert b"Ticket mail read" in client.get(url("uses")).content
    assert not records_for(Source.USES, None).filter(filters__action="ticket_mail.read").exists()
    reviewer.user_permissions.remove(patient)
    assert b"Ticket mail read" not in client.get(url("uses")).content
    assert b"Ticket mail" not in client.get(export).content
    choices = client.get(url("changes")).context["filter_form"].fields["action"].choices
    assert not HELD.intersection(dict(choices))
    assert client.get(url("people")).context["summary"].totals["changes"] == 0


def test_disabled_mail_hides_message_history_but_keeps_configuration(
    mailbox, administrator, reviewer, patient
):
    administrator.user_permissions.add(patient)
    policy.save(
        actor=administrator,
        enabled=False,
        category=None,
        text_categories=[],
        expected_revision=mailbox.revision,
        reason="Pause intake",
    )
    assert not actions(reviewer)
    assert actions(administrator) == {CONFIGURED}
    assert not actions(None)
