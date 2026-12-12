"""Review the content and persistent effects of an ordinary staff visit to the audit summary."""

import logging
import re
from datetime import timedelta
from html import unescape
from urllib.parse import unquote

import pytest
from django.apps import apps
from django.urls import reverse
from django.utils import timezone

from accounts.models import AccountSession
from core.models import AccessRecord, AuditEvent, SignOff, UserPreference
from internal_audits import services
from internal_audits.tests.conftest import go, prepare_and_sign
from internal_audits.tests.test_programme_services import add, approve, write
from nonconformance.seed import happened_at

pytestmark = pytest.mark.django_db(transaction=True)

SUMMARY_URL = reverse("internal_audits:summary")
PRIVATE = "Review-private-"
PUBLIC = "Review-label-"


@pytest.fixture
def summary_records(make_audit, sup, aud):
    """An approved item, a signed audit and a finding that has just become overdue."""
    yesterday = timezone.now() - timedelta(days=1)
    with happened_at(yesterday):
        day = services.laboratory_today()
        programme = write(
            aud,
            title=PUBLIC + "programme",
            period_from=day - timedelta(days=10),
            period_to=day + timedelta(days=20),
            approach=PRIVATE + "approach",
        )
        item = add(
            programme,
            aud,
            area=PUBLIC + "area",
            processes=PRIVATE + "item-process",
            requirements=PRIVATE + "item-requirement",
            reason=PRIVATE + "frequency-reason",
        )
        approve(programme, sup)
        services.save_settings(
            actor=sup, expected_revision=0, action_classes=PUBLIC + "class", other_classes=""
        )
        audit = make_audit(
            items=[item],
            title=PRIVATE + "audit-title",
            areas=PRIVATE + "audit-area",
            processes=PRIVATE + "audit-process",
            requirements=PRIVATE + "audit-requirement",
            criteria=PRIVATE + "criterion",
            planned_from=day,
            planned_to=day,
        )
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        go(services.start, sup, audit, reason="The audit team is ready to begin.")
        go(
            services.record_finding,
            sup,
            audit,
            statement=PRIVATE + "statement",
            finding_class=PUBLIC + "class",
            requirement=PRIVATE + "requirement",
            evidence=PRIVATE + "evidence",
            respond_by=day,
            reason="Document the inspection evidence.",
        )
        prepare_and_sign(sup, audit, summary=PRIVATE + "conclusion")
    programme.refresh_from_db()
    return programme, audit


def test_only_summary_metadata_is_displayed_or_linked(client, tech, summary_records):
    programme, audit = summary_records
    client.force_login(tech)
    response = client.get(SUMMARY_URL)
    assert response.status_code == 200
    body = response.content.decode()
    main = body.split("<main", 1)[1].split("</main>", 1)[0]
    for label in (
        programme.number,
        programme.title,
        programme.period_from.isoformat(),
        programme.period_to.isoformat(),
        programme.get_status_display(),
        PUBLIC + "area",
        PUBLIC + "class",
    ):
        assert label in main
    assert PRIVATE not in body
    assert audit.number not in main
    assert response.wsgi_request.get_full_path() == "/audits/summary/"
    addresses = [unquote(unescape(url)) for url in re.findall(r'\b(?:href|action)="([^"]*)"', body)]
    assert reverse("internal_audits:programme-detail", args=[programme.pk]) in addresses
    assert reverse("internal_audits:finding-list") + "?show=overdue" in addresses
    assert all(PUBLIC not in url and PRIVATE not in url for url in addresses)


def test_reads_log_only_the_route_and_leave_record_history_intact(
    client, tech, summary_records, caplog
):
    client.force_login(tech)
    tracked = (
        *apps.get_app_config("internal_audits").get_models(),
        SignOff,
        AuditEvent,
        AccessRecord,
    )

    def stored_records():
        return {model: list(model.objects.order_by("pk").values()) for model in tracked}

    before = stored_records()
    caplog.set_level(logging.INFO)
    for method in ("get", "get", "head"):
        response = getattr(client, method)(SUMMARY_URL)
        assert response.status_code == 200
        request_id = response["X-Request-ID"]
        (entry,) = [
            record
            for record in caplog.records
            if record.name == "lab_ops.request" and record.request_id == request_id
        ]
        message = entry.getMessage()
        assert re.fullmatch(
            rf"method={method.upper()} route=audits/summary/ status=200 duration_ms=\d+\.\d",
            message,
        )
        assert PRIVATE not in caplog.text and PUBLIC not in caplog.text
        assert stored_records() == before


def test_first_summary_get_changes_no_stored_state_as_help_says(client, modules_on, tech):
    """Adapted after round 1 (finding 5): the help now says opening the page changes no audit,
    finding or programme and records no history event. The shared top bar's What's new marker
    (core.templatetags.whats_new) is the only preference a first page of any kind saves."""
    client.force_login(tech)
    session = AccountSession.objects.get(user=tech)
    last_active = session.last_active_at
    prefs = UserPreference.objects.filter(user=tech)
    assert not prefs.exists()

    assert client.get(SUMMARY_URL).status_code == 200
    session.refresh_from_db()
    # Authenticated requests count as session activity (accounts.sessions._is_activity).
    assert session.last_active_at > last_active
    added_preferences = list(prefs.values_list("key", flat=True))
    assert added_preferences == ["whats_new.seen"]


def test_first_summary_head_does_not_mark_release_notes_seen(client, modules_on, tech):
    client.force_login(tech)
    response = client.head(SUMMARY_URL)
    assert response.status_code == 200 and response.content == b""
    assert not UserPreference.objects.filter(user=tech).exists()
