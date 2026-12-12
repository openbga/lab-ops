"""Examined-record corrections, form feedback, and the date of the document version recorded."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from threading import Barrier

import pytest
from django.conf import settings
from django.db import connection
from django.db.models.signals import pre_save
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from documents import services as document_services
from documents.selectors import in_effect
from internal_audits import services
from internal_audits.models import ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import (
    add,
    examined_events,
    record_args,
)
from internal_audits.tests.test_examined_pages import open_form
from internal_audits.tests.test_pages import main, url
from links.models import ExternalRecordLink
from links.services import LONG_IDENTIFIER

pytestmark = pytest.mark.django_db


def test_document_version_matches_the_recorded_laboratory_day(
    running, aud, sup, make_document, monkeypatch
):
    document = make_document()
    lab_zone = timezone.get_default_timezone()
    retirement = timezone.localdate(timezone=lab_zone) + timedelta(days=1)
    document_services.retire_document(
        actor=sup,
        document=document,
        expected_revision=document.revision,
        retired_on=retirement,
        reason="Replaced by a new procedure.",
    )
    midnight = datetime.combine(retirement, time.min, lab_zone)
    moment = midnight - timedelta(milliseconds=2)
    monkeypatch.setattr(timezone, "now", lambda: moment)

    # The row is inserted just after midnight. Only the clock changes, on the same process.
    def cross_midnight(sender, **kwargs):
        nonlocal moment
        moment = midnight + timedelta(milliseconds=2)

    pre_save.connect(cross_midnight, sender=ExaminedRecord)
    try:
        row = add(aud, running, "document", document.number)
    finally:
        pre_save.disconnect(cross_midnight, sender=ExaminedRecord)

    added_on = timezone.localdate(row.added_at, timezone=lab_zone)
    effective = in_effect(added_on).filter(document=document).values_list("pk", flat=True).first()
    assert row.version_id == effective, f"recorded {added_on}, document retired {retirement}"


def test_retirement_after_listing_keeps_the_recorded_version_on_the_audit(
    client, running, aud, sup, make_document
):
    document = make_document()
    row = add(aud, running, "document", document.number)
    document_services.retire_document(
        actor=sup,
        document=document,
        expected_revision=document.revision,
        retired_on=services.laboratory_today(),
        reason="Replaced by a new procedure.",
    )
    client.force_login(aud)
    detail = client.get(url("detail", running.pk))
    assert detail.status_code == 200
    (shown,) = detail.context["live_examined"]
    assert shown.version_id == row.version_id
    assert shown.version.label == "3"
    assert services.examined_facts(running, aud)["examined"][0]["version"] == "3"
    assert not in_effect(services.laboratory_today()).filter(document=document).exists()


def test_corrected_external_record_note_keeps_both_listings_in_order(
    client, running, aud, sup, lis
):
    lead_client = Client()
    lead_client.force_login(sup)
    client.force_login(aud)
    first = go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis, note="First note."),
        reason="Cite the external evidence.",
    )
    address = url("examined-remove", running.pk, first.pk)
    earlier = open_form(client, aud, "examined-remove", running.pk, first.pk)
    lead_drawn = open_form(lead_client, sup, "examined-remove", running.pk, first.pk)
    reason = "Correcting the examination note."
    assert lead_client.post(address, {**lead_drawn, "reason": reason}).status_code == 302

    stale = client.post(address, {**earlier, "reason": "Another draft reason."})
    assert stale.status_code == 200
    assert services.EXAMINED_GONE in main(stale) and "Another draft reason." in main(stale)
    assert fresh(first).removal_reason == reason
    second = go(
        services.link_examined_record,
        aud,
        running,
        **record_args(lis, note="Corrected note.", display_label="Alternative label"),
        reason="Cite the external evidence.",
    )
    assert first.link_id == second.link_id
    assert second.link.display_label == first.link.display_label
    assert examined_events(running).count() == 3

    external = client.get(reverse("link_records:link-detail", args=[first.link_id]))
    assert external.status_code == 200
    assert [r.pk for r in external.context["audits_examined"]] == [first.pk, second.pk]
    for value in (running.number, "First note.", reason, "Corrected note."):
        assert value in main(external)
    detail = client.get(url("detail", running.pk))
    assert [r.pk for r in detail.context["examined"]] == [first.pk, second.pk]
    assert [r.pk for r in detail.context["live_examined"]] == [second.pk]
    assert [r["note"] for r in services.examined_facts(running, aud)["examined"]] == [
        "Corrected note."
    ]


@pytest.mark.parametrize("kind", ["ticket", "record"])
def test_browser_newlines_at_the_note_limit(client, running, aud, make_ticket, lis, kind):
    note = "n" * 499 + "\n" + "w" * 500
    if kind == "ticket":
        route = "examined-add"
        fields = {"number": make_ticket().number, "kind": "ticket"}
    else:
        route = "examined-record"
        fields = {**record_args(lis), "system": lis.pk}
    drawn = open_form(client, aud, route, running.pk)
    address = url(route, running.pk)
    refused = client.post(address, {**drawn, **fields, "note": note.replace("\n", "\r\n") + "!"})
    assert refused.status_code == 200 and "note" in refused.context["form"].errors
    assert not ExaminedRecord.objects.exists()
    assert not examined_events(running).exists()
    accepted = client.post(address, {**drawn, **fields, "note": note.replace("\n", "\r\n")})
    assert accepted.status_code == 302
    assert ExaminedRecord.objects.get(audit=running).note == note


def test_external_record_help_explains_when_a_shorter_label_is_required(client, running, aud, lis):
    address = url("examined-record", running.pk)
    drawn = open_form(client, aud, "examined-record", running.pk)
    fields = {**record_args(lis), "system": lis.pk, "identifier": "S" * 121, "display_label": ""}
    refused = client.post(address, {**drawn, **fields})
    assert refused.status_code == 200
    assert LONG_IDENTIFIER in refused.context["form"].errors["display_label"]
    assert not ExternalRecordLink.objects.filter(
        system=lis, identifier=fields["identifier"]
    ).exists()
    assert (
        client.post(address, {**drawn, **fields, "display_label": "Synthetic sample"}).status_code
        == 302
    )

    help_page = json.loads(
        (settings.BASE_DIR / "docs/pages/internal_audits/examined-record.json").read_text()
    )
    label_help = next(
        item["description"]
        for section in help_page["sections"]
        for item in section.get("items", [])
        if item["label"] == "Label"
    )
    assert any(
        term in label_help.lower() for term in ("longer", "required", "or fewer", "fits", "or less")
    ), label_help


@pytest.mark.django_db(transaction=True)
def test_two_auditors_posting_the_same_revision_commit_one_record(running, aud, sup, make_ticket):
    barrier = Barrier(2)
    attempts = []
    for actor in (aud, sup):
        browser = Client()
        form = open_form(browser, actor, "examined-add", running.pk)
        data = {**form, "kind": "ticket", "number": make_ticket(subject=actor.username).number}
        attempts.append((browser, data))
    address = url("examined-add", running.pk)

    def post(attempt):
        browser, data = attempt
        try:
            barrier.wait(timeout=15)
            response = browser.post(address, data)
            return response.status_code, response.content.decode()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(post, attempts))
    assert sorted(status for status, _ in results) == [200, 302]
    (refusal,) = [body for status, body in results if status == 200]
    assert services.STALE in refusal
    row = ExaminedRecord.objects.get(audit=running)
    event = AuditEvent.objects.get(
        action="internal_audit.examined_added", object_id=str(running.pk)
    )
    assert event.actor_id == row.added_by_id
    assert event.after["examined_id"] == row.pk
    assert fresh(running).revision == attempts[0][1]["expected_revision"] + 1
