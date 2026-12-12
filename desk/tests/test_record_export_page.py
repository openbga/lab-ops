"""One staff ticket export, with an explicit choice on every submission."""

from io import BytesIO
from urllib.parse import urlencode
from zipfile import ZipFile

import pytest
from django.test import Client
from django.urls import reverse

from accounts import confirmation
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from desk.models import Status

from .conftest import PASSWORD
from .test_contract import new_request, set_status
from .test_emergency_restricted import grant, opened

pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket(client, agent, category, clinic):
    client.force_login(agent)
    return new_request(agent, category, client=clinic)


def export_url(ticket):
    return reverse("desk:request-export", args=[ticket.pk])


def exports():
    return AuditEvent.objects.filter(action="request.record_exported")


def test_setup_on_closed_ticket_logs_only_the_ticket_read(client, ticket, agent):
    set_status(ticket, Status.CLOSED)
    record = reverse("desk:request-detail", args=[ticket.pk])
    url = export_url(ticket)
    assert url.encode() in client.get(record).content
    reads = AccessRecord.objects.filter(ticket_id=ticket.pk, account=agent, kind=AccessKind.TICKET)
    before = reads.count()
    page = client.get(url, {"format": "zip", "include_patient": "on", "list": "view=all"})
    assert reads.count() == before + 1
    assert page.context["cancel_url"] == record + "?list=view%3Dall"
    assert "no-store" in page["Cache-Control"]
    assert b"Export ticket" in page.content and ticket.subject.encode() in page.content
    assert b"internal notes" in page.content and b"personal information" in page.content
    assert b"Printable record" in page.content and b"Download ZIP" in page.content
    assert b'name="include_patient"' not in page.content
    assert b'<form class="vr-form" method="post" novalidate>' in page.content
    assert b"data-vr-form-page" not in page.content
    grant(agent, "view_patient_information")
    page = client.get(url, {"include_patient": "on"})
    assert b'name="include_patient"' in page.content
    assert not page.context["form"]["include_patient"].value()
    assert client.head(url).status_code == 200
    assert client.put(url).status_code == 405
    assert not exports().exists()


def test_no_export_through_emergency_or_portal_access(
    client, agent, privacy_category, make_user, clinic, clinic_portal
):
    ticket = new_request(make_user("manager", "admin"), privacy_category, client=clinic)
    grant(agent, "use_emergency_access")
    opened(agent, ticket)
    url = export_url(ticket)
    client.force_login(agent)
    detail = client.get(reverse("desk:request-detail", args=[ticket.pk]))
    assert detail.status_code == 200 and url.encode() not in detail.content
    for actor, status in ((agent, 404), (clinic_portal, 403)):
        client.force_login(actor)
        assert client.get(url).status_code == status
        data = {"format": "html", "expected_revision": ticket.revision}
        assert client.post(url, data).status_code == status
    assert not exports().exists()


def test_export_requires_csrf_and_current_explicit_choices(client, ticket, agent):
    url = export_url(ticket)
    data = {"format": "html", "expected_revision": ticket.revision}
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(agent)
    assert browser.post(url, data).status_code == 403
    assert client.post(url, {**data, "include_patient": "on"}).status_code == 403
    for invalid in (
        {"format": "pdf"},
        {"format": ["html", "zip"]},
        {"include_patient": ["off", "on"]},
        {"expected_revision": ""},
        {"expected_revision": ticket.revision + 1},
    ):
        page = client.post(url, {**data, **invalid})
        assert b"Export unavailable" in page.content
        assert page.context["form"]["expected_revision"].value() == ticket.revision
        assert "no-store" in page["Cache-Control"]
    assert not exports().exists()


@pytest.mark.confirmation
def test_confirmation_returns_to_unchecked_setup_without_export(client, ticket, agent):
    grant(agent, "view_patient_information")
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    url = export_url(ticket)
    data = {"format": "zip", "expected_revision": ticket.revision, "include_patient": "on"}
    response = client.post(url, data, HTTP_REFERER="http://testserver" + url)
    confirm = reverse("account-confirm-reveal")
    assert response.url == confirm + "?" + urlencode({"next": url})
    back = client.post(confirm, {confirmation.PASSWORD_FIELD: PASSWORD, "next": url}, follow=True)
    assert back.redirect_chain == [(url, 302)]
    assert not back.context["form"]["include_patient"].value()
    assert not exports().exists()


@pytest.mark.parametrize("kind", ["html", "zip"])
def test_native_post_streams_a_private_record(client, ticket, kind):
    set_status(ticket, Status.CLOSED)
    data = {"format": kind, "expected_revision": ticket.revision}
    response = client.post(export_url(ticket), data)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"
    assert "default-src 'none'" in response["Content-Security-Policy"]
    assert "style-src 'self'" in response["Content-Security-Policy"]
    payload = b"".join(response.streaming_content)
    if kind == "zip":
        assert response["Content-Type"] == "application/zip"
        assert response["Content-Disposition"] == f'attachment; filename="{ticket.number}.zip"'
        with ZipFile(BytesIO(payload)) as package:
            payload = package.read("record.html")
    else:
        assert response["Content-Type"] == "text/html; charset=utf-8"
        assert response["Content-Disposition"] == f'inline; filename="{ticket.number}.html"'
    assert ticket.number.encode() in payload and b"<script" not in payload
    assert exports().get().after["format"] == kind
