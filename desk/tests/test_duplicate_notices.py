"""Duplicate closures tell the creator about the closed ticket only."""

import pytest
from django.core import mail

from clients.models import PortalAccess
from core.models import UserPreference
from desk import notifications, services
from desk.following import set_following
from desk.models import Channel, EntryKind
from jobs.models import Notice, NoticeStatus, NotSentReason

pytestmark = pytest.mark.django_db

REASON = "Private reason for the closure."


@pytest.fixture(autouse=True)
def local_email(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://lab-ops.example.invalid"


def ticket(actor, category, clinic, *, contact=None):
    return services.create_request(
        actor=actor,
        client=clinic,
        category=category,
        channel=Channel.PORTAL if actor.client_id else Channel.PHONE,
        contact=contact,
        subject="Private subject",
        first_entry_kind=EntryKind.REPLY if actor.client_id else EntryKind.NOTE,
        first_entry_body="Private conversation",
    )


@pytest.fixture
def continuing(agent, category, clinic):
    return ticket(agent, category, clinic)


def close(actor, source, continuing):
    services.mark_duplicate(
        actor=actor,
        request=source,
        expected_revision=source.revision,
        continuing=continuing,
        continuing_revision=continuing.revision,
        reason=REASON,
    )


def test_portal_creator_gets_only_source_link(
    agent, category, clinic, clinic_portal, continuing, django_capture_on_commit_callbacks
):
    # The creator can read only their own ticket.
    source = ticket(clinic_portal, category, clinic)
    with django_capture_on_commit_callbacks(execute=True):
        close(agent, source, continuing)
        assert mail.outbox == []
        notice = Notice.objects.get()
        assert notice.object_id == source.pk and notice.reference == source.number
        assert notice.events == ["duplicate_closed"]
        assert notice.data == {"portal": True, "entries": {}}

    (message,) = mail.outbox
    assert message.to == [clinic_portal.email]
    assert "closed as a duplicate" in message.body and "which ticket continues" in message.body
    assert f"/accounts/login/?next=%2Fportal%2Frequests%2F{source.number}%2F" in message.body
    assert continuing.number not in message.subject + message.body
    assert "Private" not in message.subject + message.body


def test_creator_who_follows_gets_one_notice_and_contact_gets_none(
    agent,
    make_user,
    category,
    clinic,
    clinic_contact,
    clinic_portal,
    continuing,
    django_capture_on_commit_callbacks,
):
    PortalAccess.objects.create(
        user=clinic_portal, client=clinic, whole_organization=True, contact=clinic_contact
    )
    creator = make_user("creator", "client_services")
    source = ticket(creator, category, clinic, contact=clinic_contact)
    set_following(actor=creator, ticket=source, following=True, expected_version=0)
    with django_capture_on_commit_callbacks(execute=True):
        close(agent, source, continuing)
    assert set(Notice.objects.get().events) == {"duplicate_closed", "follow_status"}
    (message,) = mail.outbox
    assert message.to == [creator.email]
    assert "closed as a duplicate" in message.body
    assert notifications.sign_in_url(f"/requests/{source.pk}/") in message.body
    assert continuing.number not in message.subject + message.body


@pytest.mark.parametrize("change", ["opt_out", "lose_role", "inactive_portal"])
def test_delivery_rechecks_creator(
    change,
    agent,
    make_user,
    clinic_portal,
    category,
    clinic,
    continuing,
    django_capture_on_commit_callbacks,
):
    creator = (
        clinic_portal if change == "inactive_portal" else make_user("creator", "client_services")
    )
    source = ticket(creator, category, clinic)
    with django_capture_on_commit_callbacks(execute=True):
        close(agent, source, continuing)
        if change == "opt_out":
            UserPreference.objects.create(user=creator, key=notifications.OPT_OUT_KEY, value=False)
        elif change == "lose_role":
            creator.groups.clear()
        else:
            creator.is_active = False
            creator.save(update_fields=["is_active"])
    assert mail.outbox == []
    notice = Notice.objects.get()
    assert notice.status == NoticeStatus.NOT_SENT
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES


@pytest.mark.parametrize("machine", [True, False])
def test_no_notice_queued_for_machine_or_opted_out_creator(
    machine, agent, make_user, category, clinic, continuing
):
    creator = make_user("creator", "client_services")
    source = ticket(creator, category, clinic)
    if machine:
        creator.is_active = False
        creator.is_machine = True
        creator.set_unusable_password()
        creator.save(update_fields=["is_machine", "is_active", "password"])
    else:
        UserPreference.objects.create(user=creator, key=notifications.OPT_OUT_KEY, value=False)
    close(agent, source, continuing)
    assert not Notice.objects.exists()


def test_delivery_error_logs_only_source(
    agent, category, clinic, continuing, monkeypatch, caplog, django_capture_on_commit_callbacks
):
    source = ticket(agent, category, clinic)

    def fail(*args, **kwargs):
        raise ConnectionRefusedError(continuing.number)

    monkeypatch.setattr("django.core.mail.EmailMessage.send", fail)
    with django_capture_on_commit_callbacks(execute=True):
        close(agent, source, continuing)
    assert source.number in caplog.text
    assert continuing.number not in caplog.text and REASON not in caplog.text
