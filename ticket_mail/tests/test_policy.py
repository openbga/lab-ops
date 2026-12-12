"""The laboratory's ticket email switch, permissions and attributed settings history."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from core import demo
from core.audit import record_event
from core.models import AuditEvent, Lab
from region_access.models import RegionGrant, RegionPolicy
from request_forms.models import RequestTemplate
from taxonomy.models import RequestCategory
from ticket_mail import policy
from ticket_mail.models import Mailbox
from ticket_mail.tests.test_intake import _race
from ticket_mail.tests.test_provider import key_pair

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user, settings):
    settings.TICKET_MAIL_ADDRESS = "desk@intake.example.invalid"
    settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()[1]
    return make_user("mail-admin", "admin")


def save(admin, category, revision=0, *, enabled=True, text=()):
    return policy.save(
        actor=admin,
        enabled=enabled,
        category=category,
        text_categories=text,
        expected_revision=revision,
        reason="  Synthetic settings change.  ",
    )


def test_enable_and_change_record_current_choices_and_keep_one_machine(admin, category):
    assert policy.active() is None and not Mailbox.objects.exists()
    first = save(admin, category)
    machine = policy.active().actor
    assert machine.is_machine and not machine.is_active and not machine.has_usable_password()
    second = save(admin, category, first.revision, text=[category])
    assert second.actor == machine
    events = AuditEvent.objects.filter(action="ticket_mail.configured", actor=admin)
    changed = events.get(after__revision=2)
    assert changed.before == events.get(after__revision=1).after
    assert changed.after == {
        "enabled": True,
        "inbound_route": "webhook",
        "revision": 2,
        "category_id": category.pk,
        "text_categories": [category.pk],
    }
    assert changed.reason == "Synthetic settings change."


def test_audit_failure_rolls_back_machine_and_settings(admin, category, monkeypatch):
    def fail(**kwargs):
        record_event(**kwargs)
        raise RuntimeError("Audit failure")

    monkeypatch.setattr(policy, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit failure"):
        save(admin, category, text=[category])
    assert not Mailbox.objects.exists()
    assert not User.objects.filter(is_machine=True).exists()
    assert not AuditEvent.objects.filter(action="ticket_mail.configured").exists()


def test_save_rechecks_role_and_every_region_grant(admin, category, make_user):
    supervisor = make_user("mail-review", "supervisor")
    with pytest.raises(PermissionDenied):
        save(supervisor, category)
    RegionPolicy.objects.create(is_enabled=True)
    with pytest.raises(PermissionDenied):
        save(admin, category)
    RegionGrant.objects.create(user=admin, granted_by=supervisor)
    save(admin, category)
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        save(admin, category, 1, enabled=False)
    assert policy.active().revision == 1


@pytest.mark.parametrize(
    "change", [{"is_active": False}, {"is_restricted": True}, {"preset": "privacy"}]
)
def test_ineligible_group_blocks_changes_but_not_shutdown(admin, category, group, change):
    save(admin, category, text=[category])
    RequestCategory.objects.filter(pk=group.pk).update(**change)
    assert not policy.eligible_categories().filter(pk=category.pk).exists()
    with pytest.raises(ValidationError, match="category"):
        save(admin, category, 1)
    disabled = save(admin, category, 1, enabled=False, text=[category])
    assert disabled.category is None and not disabled.text_categories.exists()
    assert policy.active() is None


def test_new_form_blocks_intake_but_preserves_reply_selection_on_disable(admin, category):
    save(admin, category, text=[category])
    RequestTemplate.objects.create(category=category, key="pickup", name="Pickup")
    with pytest.raises(ValidationError, match="category"):
        save(admin, category, 1)
    disabled = save(admin, category, 1, enabled=False, text=[category])
    assert disabled.category is None and list(disabled.text_categories.all()) == [category]


def test_disabled_settings_reject_new_ineligible_choices(admin, category, group):
    save(admin, category)
    with pytest.raises(ValidationError, match="text_categories"):
        save(admin, category, 1, enabled=False, text=[group])
    assert policy.active().revision == 1


@pytest.mark.parametrize("polling", [False, True])
def test_demo_cannot_activate_even_with_a_valid_route(admin, category, settings, polling):
    if polling:
        _configure_polling(settings)
        settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    lab = Lab.objects.create(name="Synthetic demonstration")
    record_event(
        actor=admin, action=demo.SEAL_ACTION, obj=lab, after={"seal": demo.seal_for(lab, admin)}
    )
    assert not policy.available()
    with pytest.raises(ValidationError, match="enabled"):
        save(admin, category)


def test_changed_machine_stops_operation_and_allows_shutdown(admin, category):
    first = save(admin, category)
    User.objects.filter(pk=first.actor_id).update(is_machine=False)
    assert policy.active() is None and policy.hold() is None
    with pytest.raises(ValidationError, match="automated account"):
        save(admin, category, 1)
    assert not save(admin, category, 1, enabled=False).enabled


@pytest.mark.django_db(transaction=True)
def test_concurrent_first_saves_create_one_machine_and_one_event(admin, category):
    def attempt():
        try:
            return save(admin, category).revision
        except ValidationError as error:
            assert error.code == "stale"
            return 0

    assert sorted(_race(attempt)) == [0, 1]
    assert User.objects.filter(is_machine=True).get() == policy.active().actor
    assert AuditEvent.objects.filter(action="ticket_mail.configured").count() == 1


def _configure_polling(settings):
    settings.TICKET_MAIL_POP3_HOST = "mail.example.invalid"
    settings.TICKET_MAIL_POP3_PORT = 995
    settings.TICKET_MAIL_POP3_USERNAME = "example-inbox"
    settings.TICKET_MAIL_POP3_PASSWORD = "synthetic-passphrase"
    settings.TICKET_MAIL_POP3_CA_FILE = ""


def test_routes_are_exclusive_even_if_one_is_incomplete(admin, settings, category):
    assert policy.inbound_route() == "webhook"
    settings.TICKET_MAIL_POP3_USERNAME = "partial"
    assert not policy.available()
    _configure_polling(settings)
    assert not policy.inbound_route()
    with pytest.raises(ValidationError, match="enabled"):
        save(admin, category)
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    assert policy.inbound_route() == "pop3"
    settings.TICKET_MAIL_ADDRESS = "desk+other@intake.example.invalid"
    assert not policy.available()


def test_route_change_requires_review_and_does_not_enable_both_inputs(
    admin, settings, category, client
):
    first = save(admin, category)
    webhook = settings.SENDGRID_PARSE_PUBLIC_KEY
    _configure_polling(settings)
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    assert policy.available() and policy.route_changed(first) and policy.active() is None
    approved = save(admin, category, first.revision)
    assert policy.active() == approved
    assert client.post("/api/v1/mail/receive/", secure=True).status_code == 404
    event = AuditEvent.objects.get(action="ticket_mail.configured", after__revision=2)
    assert event.before["inbound_route"] == "webhook" and event.after["inbound_route"] == "pop3"
    assert approved.polling_mailbox not in str(event.after)
    stamp = policy.route_stamp()
    settings.TICKET_MAIL_POP3_PASSWORD = "new-synthetic-passphrase"
    settings.TICKET_MAIL_POP3_CA_FILE = "/synthetic/private-ca.pem"
    assert policy.active() == approved and policy.route_stamp() == stamp
    settings.TICKET_MAIL_POP3_HOST = settings.TICKET_MAIL_POP3_USERNAME = ""
    settings.TICKET_MAIL_POP3_PASSWORD = settings.TICKET_MAIL_POP3_CA_FILE = ""
    settings.SENDGRID_PARSE_PUBLIC_KEY = webhook
    assert policy.route_changed(approved) and policy.active() is None
    assert not save(admin, category, approved.revision).polling_mailbox


@pytest.mark.parametrize(
    ("setting", "new"),
    [
        ("TICKET_MAIL_ADDRESS", "another@intake.example.invalid"),
        ("TICKET_MAIL_POP3_HOST", "backup.example.invalid"),
        ("TICKET_MAIL_POP3_USERNAME", "another-inbox"),
        ("TICKET_MAIL_POP3_PORT", 5995),
    ],
)
def test_new_polling_target_pauses_intake(admin, settings, category, setting, new):
    _configure_polling(settings)
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    approved = save(admin, category)
    previous = policy.route_stamp()
    setattr(settings, setting, new)
    assert policy.available() and policy.route_stamp() != previous
    assert policy.route_changed(approved) and policy.active() is None and policy.hold() is None
    assert not save(admin, category, approved.revision, enabled=False).polling_mailbox
