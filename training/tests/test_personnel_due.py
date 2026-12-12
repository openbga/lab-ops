"""Credential expiry follows the person, current assignment and module switch."""

from datetime import timedelta

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from due.models import ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from due.tests.test_people import due
from jobs import outbox
from jobs.models import Notice
from teams.models import TeamMembership
from training.personnel.models import CredentialKind
from training.personnel.services import add_credential, set_supervisor, withdraw_credential

pytestmark = pytest.mark.usefixtures("module_on")
KEY = "personnel-credential"


@pytest.fixture
def certificate(admin, tech, lead):
    set_supervisor(
        actor=admin, person=tech, expected_revision=0, supervisor=lead, reason="Dispatch coverage."
    )
    return add_credential(
        actor=lead,
        person=tech,
        kind=CredentialKind.CERTIFICATION,
        name="Dispatch scheduling",
        issuer="Example Service Centre",
        identifier="EX-656",
        issued_on=timezone.localdate() - timedelta(days=30),
        valid_until=timezone.localdate(),
    )


def test_current_assignment_and_team_do_not_widen_personal_scope(
    certificate, admin, lead, tech, make_user, team
):
    other = make_user("another", "supervisor")
    end = certificate.valid_until
    own = due(tech, KEY, day=end)
    assert len(own) == 1
    assert own[0]["number"] == certificate.number
    assert own[0]["url"] == reverse("training:personnel:detail", args=[tech.pk, certificate.pk])
    assert own[0]["deadline"] == end and not own[0]["late"]
    assert due(lead, KEY, day=end) == due(lead, KEY, day=end, supervising=True) == own
    assert due(admin, KEY, day=end) == []
    assert due(admin, KEY, day=end, supervising=True) == own
    assert due(other, KEY, supervising=True) == []
    assert due(lead, KEY, team=team) == []
    TeamMembership.objects.create(team=team, user=tech)
    TeamMembership.objects.create(team=team, user=other, is_lead=True)
    assert due(lead, KEY, day=end, team=team) == due(admin, KEY, day=end, team=team) == own
    assert due(other, KEY, team=team) == []
    set_supervisor(
        actor=admin, person=tech, expected_revision=1, supervisor=other, reason="New supervisor."
    )
    assert due(lead, KEY) == due(lead, KEY, supervising=True) == due(lead, KEY, team=team) == []
    assert due(other, KEY, day=end, team=team) == own
    assert due(other, KEY, day=end + timedelta(days=1), overdue=True)[0]["late"]


def test_only_dated_current_credentials_for_active_staff(certificate, tech, lead, module_on):
    add_credential(
        actor=lead,
        person=tech,
        kind=CredentialKind.DEGREE,
        name="Administration",
        issuer="Example College",
        issued_on=certificate.issued_on,
    )
    assert len(due(tech, KEY)) == 1
    module_on.is_enabled = False
    module_on.save()
    assert not due(tech, KEY)
    module_on.is_enabled = True
    module_on.save()
    tech.is_active = False
    tech.save()
    assert not due(lead, KEY)
    tech.is_active = True
    tech.save()
    assert len(due(lead, KEY)) == 1
    withdraw_credential(
        actor=lead,
        credential=certificate,
        expected_revision=certificate.revision,
        reason="Replaced with a different qualification.",
    )
    assert not due(lead, KEY)
    assert not due(tech, KEY)


def test_notice_rechecks_named_supervisor_and_contains_no_private_details(
    certificate, admin, tech, lead, settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    ReminderPolicy.objects.create(ahead_days=2, repeat_days=3)
    notice_reminders()
    notices = Notice.objects.filter(topic=TOPIC)
    assert set(notices.values_list("recipient_id", flat=True)) == {tech.pk, lead.pk}
    set_supervisor(
        actor=admin, person=tech, expected_revision=1, supervisor=None, reason="Transfer."
    )
    assert outbox.attempt(notices.get(recipient=lead).pk) == "not_sent"
    assert outbox.attempt(notices.get(recipient=tech).pk) == "sent"
    (sent,) = mail.outbox
    assert sent.to == [tech.email]
    for value in (certificate.name, certificate.issuer, certificate.identifier, certificate.number):
        assert value not in sent.body + sent.subject
