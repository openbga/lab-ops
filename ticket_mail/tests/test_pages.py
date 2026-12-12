"""Authorization, sensitive rendering and stale form behavior on the ticket email pages."""

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client as Browser
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from attachments import scanning
from attachments.inspection import inspect_bytes
from attachments.models import ScanRequest
from core.models import AuditEvent, Lab
from desk.tests.conftest import plain_static_storage  # noqa: F401
from region_access.models import RegionPolicy
from ticket_mail import intake, policy
from ticket_mail.models import Mailbox, Review
from ticket_mail.provider import ParsedMail
from ticket_mail.tests.test_provider import key_pair

pytestmark = pytest.mark.django_db

SENDER = "pat@clinic.example.invalid"
TO = "desk@intake.example.invalid"
SUBJECT = "<b>Synthetic pickup</b>"
BODY = '<a href="https://clinic.example.invalid/">Synthetic link</a>\nPlain line.'
FILE = "private-synthetic-filename.txt"
POP3_HOST = "example-pop3.example.invalid"
POP3_USERNAME = "example-pop3-account"
POP3_PASSWORD = "sample POP3 credential"
POP3_CA_FILE = "/example/pop3/trust-bundle.pem"


@pytest.fixture(autouse=True)
def lab():
    return Lab.objects.create(name="Example Reference Laboratory")


@pytest.fixture
def admin(make_user):
    return make_user("mail-admin", "admin")


@pytest.fixture
def supervisor(make_user):
    account = make_user("mail-supervisor", "supervisor")
    account.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    return account


@pytest.fixture
def configured(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.TICKET_MAIL_ADDRESS = TO
    settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()[1]
    settings.TICKET_MAIL_POP3_HOST = ""
    settings.TICKET_MAIL_POP3_USERNAME = ""
    settings.TICKET_MAIL_POP3_PASSWORD = ""
    settings.TICKET_MAIL_POP3_CA_FILE = ""


@pytest.fixture
def message(admin, clinic_contact, category, configured):
    policy.save(
        actor=admin,
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Synthetic browser test.",
    )
    receipt = intake.receive(
        ParsedMail(
            sender=clinic_contact.email,
            recipient=TO,
            message_id="<synthetic-pages@clinic.example.invalid>",
            subject=SUBJECT,
            body=BODY,
            files=(inspect_bytes(FILE, b"Private synthetic attachment"),),
        ),
        raw_digest="0" * 64,
    )
    assert receipt.heldmessage.can_release
    return receipt.heldmessage


def _url(name, message=None):
    return reverse(f"ticket_mail:{name}", args=[message.pk] if message else [])


def _mail_data(**changes):
    return {
        "reason": "Synthetic settings change.",
        "expected_revision": "0",
        "expected_route": policy.route_stamp(),
        **changes,
    }


def _configure_pop3(settings):
    settings.SENDGRID_PARSE_PUBLIC_KEY = ""
    settings.TICKET_MAIL_POP3_HOST = POP3_HOST
    settings.TICKET_MAIL_POP3_PORT = 995
    settings.TICKET_MAIL_POP3_USERNAME = POP3_USERNAME
    settings.TICKET_MAIL_POP3_PASSWORD = POP3_PASSWORD
    settings.TICKET_MAIL_POP3_CA_FILE = POP3_CA_FILE


def _private(response):
    assert "no-store" in response["Cache-Control"]
    assert "noindex" in response["X-Robots-Tag"]


def _absent(response, *values):
    for value in values:
        assert value.encode() not in response.content


def test_configuration_and_review_require_their_own_roles(
    client, admin, supervisor, make_user, clinic, message
):
    for actor in (
        admin,
        make_user("mail-no-grant", "supervisor"),
        make_user("mail-tech", "technical"),
    ):
        client.force_login(actor)
        for action in ("review", "release", "dismiss"):
            refused = client.get(_url(action, message))
            assert refused.status_code == 403
            _absent(refused, SENDER, SUBJECT, BODY, FILE)
        for action in ("release", "dismiss"):
            assert client.post(_url(action, message), {"reason": "Example."}).status_code == 403
        assert client.post(_url("review", message)).status_code == 405
        assert client.get(_url("held")).status_code == 403
    for actor in (supervisor, make_user("mail-portal", client=clinic)):
        client.force_login(actor)
        assert client.get(_url("settings")).status_code == 403
        assert client.get(_url("edit")).status_code == 403
        assert client.post(_url("edit"), _mail_data()).status_code == 403
    assert not Review.objects.exists()


def test_region_limits_refuse_both_actions_and_reads(client, admin, supervisor, message):
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(admin)
    assert client.get(_url("settings")).status_code == 403
    assert client.post(_url("edit"), _mail_data()).status_code == 403
    client.force_login(supervisor)
    assert client.get(_url("held")).status_code == 403
    assert client.get(_url("review", message)).status_code == 403
    assert client.post(_url("dismiss", message), {"reason": "Example."}).status_code == 403


def test_queue_and_forms_are_private_and_only_detail_reads_external_text(
    client, supervisor, message
):
    client.force_login(supervisor)
    for action in ("held", "release", "dismiss"):
        response = client.get(_url(action, message if action != "held" else None))
        assert response.status_code == 200
        _private(response)
        _absent(response, SENDER, SUBJECT, "Synthetic pickup", "Synthetic link", FILE)
    assert not AuditEvent.objects.filter(action="ticket_mail.read").exists()
    response = client.get(_url("review", message))
    assert response.status_code == 200
    _private(response)
    assert SENDER.encode() in response.content
    assert b"&lt;b&gt;Synthetic pickup&lt;/b&gt;" in response.content
    assert (
        b"&lt;a href=&quot;https://clinic.example.invalid/&quot;&gt;Synthetic link"
        in response.content
    )
    _absent(response, SUBJECT, BODY, FILE, '<a href="https://clinic.example.invalid/">')
    assert AuditEvent.objects.filter(action="ticket_mail.read", actor=supervisor).count() == 1


def test_held_filters_do_not_query_message_contents(client, supervisor, message):
    client.force_login(supervisor)
    held = _url("held")
    assert _url("review", message).encode() in client.get(held).content
    assert (
        _url("review", message).encode()
        in client.get(held, {"reason": "unverified_sender"}).content
    )
    assert (
        b"No held email matches this filter"
        in client.get(held, {"reason": "invalid_thread"}).content
    )
    assert _url("review", message).encode() not in client.get(held, {"reason": "invalid"}).content


def test_settings_offer_no_address_and_reject_stale_or_unavailable_saves(
    client, admin, category, settings, configured
):
    client.force_login(admin)
    current = client.get(_url("settings"))
    _private(current)
    _absent(current, TO, settings.SENDGRID_PARSE_PUBLIC_KEY, "<dd>POP3 mailbox polling</dd>")
    assert b"<dt>Incoming mail</dt><dd>Signed SendGrid webhook</dd>" in current.content
    url = _url("edit")
    assert client.post(url, _mail_data(enabled="on", category=category.pk)).status_code == 302
    assert Mailbox.objects.get().enabled
    refused = client.post(url, _mail_data(reason="Synthetic stale draft."))
    assert refused.status_code == 200
    _private(refused)
    assert refused.context["form"]["reason"].value() == "Synthetic stale draft."
    assert str(refused.context["form"]["expected_revision"].value()) == "1"
    assert b"Current settings" in refused.content
    assert b"Ticket email changed" in refused.content
    assert Mailbox.objects.get().enabled
    settings.TICKET_MAIL_ADDRESS = ""
    unavailable = _mail_data(expected_revision="1", expected_route="unavailable")
    refused = client.post(url, dict(unavailable, enabled="on", category=category.pk))
    assert "enabled" in refused.context["form"].errors
    assert Mailbox.objects.get().enabled
    assert client.post(url, unavailable).status_code == 302
    assert not Mailbox.objects.get().enabled


def test_settings_show_pop3_without_credentials_and_require_a_fresh_route(
    client, admin, category, configured, settings
):
    client.force_login(admin)
    url = _url("edit")
    opened = client.get(url)
    assert b"<dt>Incoming mail</dt><dd>Signed SendGrid webhook</dd>" in opened.content
    original = opened.context["form"]["expected_route"].value()
    _configure_pop3(settings)

    current = client.get(_url("settings"))
    assert b"<dt>Incoming mail</dt><dd>POP3 mailbox polling</dd>" in current.content
    assert b"Held email for independent verification" in current.content
    jobs_url = reverse("jobs:overview")
    assert (
        f'Check the last poll in <a href="{jobs_url}">Scheduled jobs</a>'.encode()
        in current.content
    )
    stale = _mail_data(expected_route=original, enabled="on", category=category.pk)
    refused = client.post(url, stale)
    assert refused.status_code == 200
    _private(refused)
    assert not Mailbox.objects.exists()
    assert b"Review the current incoming mail route" in refused.content
    assert b"<dt>Incoming mail</dt><dd>POP3 mailbox polling</dd>" in refused.content
    form = refused.context["form"]
    assert form["reason"].value() == stale["reason"]
    assert str(form["category"].value()) == str(category.pk)
    assert form["expected_route"].value() == policy.route_stamp() != original
    for page in (current, refused, client.get(url)):
        _absent(page, TO, POP3_HOST, POP3_USERNAME, POP3_PASSWORD, POP3_CA_FILE)
    assert (
        client.post(url, dict(stale, expected_route=form["expected_route"].value())).status_code
        == 302
    )
    assert Mailbox.objects.get().enabled


def test_changed_pop3_mailbox_requires_review_before_ticket_email_resumes(
    client, admin, category, configured, settings
):
    _configure_pop3(settings)
    client.force_login(admin)
    url = _url("edit")
    assert client.post(url, _mail_data(enabled="on", category=category.pk)).status_code == 302
    draft = _mail_data(expected_revision="1", enabled="on", category=category.pk)
    settings.TICKET_MAIL_POP3_USERNAME = "second-synthetic-mailbox"

    current = client.get(_url("settings"))
    assert not current.context["operating"]
    for page in (current, client.get(url)):
        assert b"Incoming mail changed" in page.content
        assert b"save the settings with a reason to resume ticket email" in page.content
        _absent(page, settings.TICKET_MAIL_POP3_USERNAME, "automated ticket email account")
    refused = client.post(url, draft)
    assert refused.status_code == 200
    assert b"Review the current incoming mail route" in refused.content
    assert Mailbox.objects.get().revision == 1
    assert policy.active() is None
    assert (
        client.post(
            url, dict(draft, expected_route=refused.context["form"]["expected_route"].value())
        ).status_code
        == 302
    )
    current = client.get(_url("settings"))
    assert current.context["operating"]
    _absent(current, "save the settings with a reason to resume ticket email")


def test_release_demands_verification_and_stale_dismissal_keeps_reason(client, supervisor, message):
    client.force_login(supervisor)
    release = _url("release", message)
    dismiss = _url("dismiss", message)
    invalid = client.post(release, {"reason": "Synthetic: independently verified."})
    assert "verified" in invalid.context["form"].errors
    _private(invalid)
    assert not Review.objects.exists()
    assert client.post(dismiss, {"reason": "Synthetic: duplicate."}).status_code == 302
    refused = client.post(release, {"verified": "on", "reason": "Synthetic: later reason."})
    assert refused.status_code == 200
    assert refused.context["form"]["reason"].value() == "Synthetic: later reason."
    assert b"This message has already been reviewed." in refused.content
    assert b'type="submit">Release held email' not in refused.content
    assert Review.objects.get().reason == "Synthetic: duplicate."
    assert client.get(_url("review", message)).status_code == 404


def test_release_dismiss_and_settings_post_require_csrf(admin, supervisor, message):
    browser = Browser(enforce_csrf_checks=True)
    browser.force_login(supervisor)
    assert browser.post(_url("release", message), {"reason": "Missing token."}).status_code == 403
    assert browser.post(_url("dismiss", message), {"reason": "Missing token."}).status_code == 403
    browser.force_login(admin)
    assert browser.post(_url("edit"), _mail_data(expected_revision="1")).status_code == 403
    assert not Review.objects.exists()


def test_an_unreleasable_message_only_allows_dismissal(client, supervisor, message):
    receipt = intake.receive(
        ParsedMail(
            sender="unknown@clinic.example.invalid",
            recipient=TO,
            message_id="<unknown-pages@clinic.example.invalid>",
            subject="Unknown synthetic sender",
            body="Synthetic message.",
        ),
        raw_digest="1" * 64,
    )
    item = receipt.heldmessage
    client.force_login(supervisor)
    detail = client.get(_url("review", item))
    assert b"Release unavailable" in detail.content
    assert _url("release", item).encode() not in detail.content
    refused = client.post(_url("release", item), {"verified": "on", "reason": "Synthetic reason."})
    assert b"This message cannot be released to a ticket." in refused.content
    assert b'type="submit">Release held email' not in refused.content
    assert not Review.objects.exists()
    assert (
        client.post(_url("dismiss", item), {"reason": "Synthetic unknown sender."}).status_code
        == 302
    )


def test_oversized_mail_has_a_receipt_and_allows_only_dismissal(
    client, admin, supervisor, category, configured, settings
):
    _configure_pop3(settings)
    policy.save(
        actor=admin,
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Enable the synthetic mailbox.",
    )
    receipt = intake.receive(ParsedMail(issue="oversized"), raw_digest="3" * 64)
    item = receipt.heldmessage
    client.force_login(supervisor)
    queue = client.get(_url("held"), {"reason": "oversized"})
    detail = client.get(_url("review", item))
    assert _url("review", item).encode() in queue.content
    assert b"This email can only be dismissed." in detail.content
    assert b"The message exceeded the size limit" in detail.content
    _absent(
        detail,
        _url("release", item),
        "<dt>Sender shown in the email</dt>",
        "No plain text available.",
    )
    stale_release = client.post(
        _url("release", item), {"verified": "on", "reason": "Synthetic attempt."}
    )
    assert not stale_release.context["can_submit"]
    assert not Review.objects.exists()
    assert (
        client.post(_url("dismiss", item), {"reason": "Synthetic oversized message."}).status_code
        == 302
    )
    assert Review.objects.get(message=item).ticket is None


def test_category_choices_distinguish_equal_names_in_different_groups(client, admin, category):
    from taxonomy.models import RequestCategory

    group = RequestCategory.objects.create(key="example-other", name="Example other work")
    RequestCategory.objects.create(
        key="other-missing", name=category.name, parent=group, client_may_raise=True
    )
    client.force_login(admin)
    response = client.get(_url("edit"))
    for field in ("category", "text_categories"):
        labels = [label for _, label in response.context["form"].fields[field].choices]
        assert f"{category.parent.name} / {category.name}" in labels
        assert f"{group.name} / {category.name}" in labels


def test_disable_after_restriction_keeps_only_eligible_selections(
    client, admin, category, configured
):
    from taxonomy.models import RequestCategory

    other = RequestCategory.objects.create(key="pickup", name="Pickup", parent=category.parent)
    client.force_login(admin)
    url = _url("edit")
    choices = {"category": category.pk, "text_categories": [category.pk, other.pk]}
    assert client.post(url, _mail_data(enabled="on", **choices)).status_code == 302
    category.is_restricted = True
    category.save()
    assert client.post(url, _mail_data(expected_revision=1, **choices)).status_code == 302
    saved = Mailbox.objects.get()
    assert not saved.enabled and saved.category is None
    assert list(saved.text_categories.all()) == [other]


@pytest.mark.parametrize("quarantine", [False, True])
def test_release_requires_every_retained_file_but_dismissal_does_not(
    client, supervisor, message, settings, quarantine
):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    item = intake.receive(
        ParsedMail(
            sender=message.sender,
            recipient=TO,
            message_id="<synthetic-review@clinic.example.invalid>",
            subject=SUBJECT,
            body=BODY,
            files=(
                inspect_bytes(FILE, b"Private synthetic attachment"),
                inspect_bytes("second.txt", b"Another synthetic attachment"),
            ),
        ),
        raw_digest="2" * 64,
    ).heldmessage
    first, second = ScanRequest.objects.filter(source="ticket_mail.heldfile").order_by("object_id")
    scanning.complete(first)
    client.force_login(supervisor)
    detail = _url("review", item)
    release = _url("release", item)
    data = {"verified": "on", "reason": "Synthetic independent verification."}
    with CaptureQueriesContext(connection) as queries:
        page = client.get(detail)
    reads = [q["sql"] for q in queries if 'FROM "ticket_mail_heldfile"' in q["sql"]]
    assert len(reads) == 1 and '"content"' not in reads[0] and '"name"' not in reads[0]
    assert b"File 1" in page.content and b"Scanned (clean)" in page.content
    assert b"File 2" in page.content and b"Awaiting scan" in page.content
    _absent(page, FILE, "second.txt", release)
    assert b"Awaiting scan" in client.get(release).content
    refused = client.post(release, data)
    assert b"A file is unavailable" in refused.content
    assert not refused.context["can_submit"]
    assert refused.context["form"]["reason"].value() == data["reason"]
    assert not Review.objects.exists()

    scanning.complete(second, reason="detected" if quarantine else "")
    if quarantine:
        settings.ATTACHMENT_SCANNER_SOCKET = ""
        assert b"Quarantined. The scanner detected a threat." in client.get(detail).content
        refused = client.post(release, data)
        assert not refused.context["can_submit"] and b"Quarantined" in refused.content
        assert client.post(_url("dismiss", item), {"reason": "Duplicate."}).status_code == 302
        assert Review.objects.get().ticket is None
    else:
        assert release.encode() in client.get(detail).content
        assert client.post(release, data).status_code == 302
        delivered = Review.objects.get().ticket
        assert delivered.attachments.count() == 2
        assert ScanRequest.objects.filter(source="attachments.attachment").count() == 2
