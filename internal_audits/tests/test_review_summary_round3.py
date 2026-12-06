"""Round-three confirmations through the audit summary's ordinary request path."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core import modules, preferences
from core.models import UserPreference
from internal_audits import summary_views
from internal_audits.tests.test_pages import record
from internal_audits.tests.test_programme_services import add, approve, write
from internal_audits.tests.test_review_summary_round1_counts import configure_classes
from internal_audits.tests.test_review_summary_round2_groups import (
    help_for,
    make_report,
    panel_text,
)
from internal_audits.tests.test_services import sign, start_audit
from nonconformance.seed import happened_at
from nonconformance.tests.test_review_round1 import in_second_connection

URL = reverse("internal_audits:summary")
pytestmark = pytest.mark.django_db


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["get", "head"])
def test_template_and_first_visit_marker_follow_the_transaction_boundary(
    client, modules_on, tech, monkeypatch, method
):
    marker = UserPreference.objects.filter(user=tech, key=preferences.WHATS_NEW_KEY)
    render = summary_views.render
    observed = []

    def render_and_observe(*args, **kwargs):
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            isolation = cursor.fetchone()[0]
        response = render(*args, **kwargs)
        observed.append((connection.in_atomic_block, isolation, marker.exists()))
        return response

    client.force_login(tech)
    monkeypatch.setattr(summary_views, "render", render_and_observe)
    response = getattr(client, method)(URL)
    assert response.status_code == 200
    assert observed == [(True, "repeatable read", False)]
    assert marker.exists() == (method == "get")
    assert bool(response.content) == (method == "get")


@pytest.mark.django_db(transaction=True)
def test_failed_first_render_discards_its_marker(client, settings, modules_on, tech, monkeypatch):
    settings.DEBUG_PROPAGATE_EXCEPTIONS = True
    render = summary_views.render
    marker = UserPreference.objects.filter(user=tech, key=preferences.WHATS_NEW_KEY)

    def abort_after_template(*args, **kwargs):
        render(*args, **kwargs)
        raise RuntimeError("Synthetic rendering failure")

    client.force_login(tech)
    with monkeypatch.context() as m:
        m.setattr(summary_views, "render", abort_after_template)
        with pytest.raises(RuntimeError, match="Synthetic rendering failure"):
            client.get(URL)
    assert not marker.exists()
    retry = Client()
    retry.cookies.update(client.cookies)
    assert retry.get(URL).status_code == 200
    assert marker.count() == 1


@pytest.mark.django_db(transaction=True)
def test_sidebar_layout_uses_the_preference_read_before_the_view(
    client, rf, modules_on, tech, monkeypatch
):
    writer_request = rf.post("/")
    writer_request.user = tech
    preferences.save(writer_request, "nav.collapsed", False)
    client.force_login(tech)
    original = summary_views.reading_account
    snapshot = []

    def read_after_sidebar_change(request):
        assert in_second_connection(lambda: preferences.save(writer_request, "nav.collapsed", True))
        account = original(request)
        snapshot.append(UserPreference.objects.get(user=account, key="nav.collapsed").value)
        return account

    def collapsed(response):
        assert response.status_code == 200
        return b'class="vr-shell vr-nav-collapsed"' in response.content

    with monkeypatch.context() as m:
        m.setattr(summary_views, "reading_account", read_after_sidebar_change)
        current = client.get(URL)
    assert collapsed(client.get(URL))
    assert snapshot == [True]
    # Adapted after round 3 (finding 1): layout preferences are read before the view, as on every
    # page (core.preferences); the summary's one reading covers the account's name and roles.
    assert not collapsed(current)


def test_laboratory_ahead_of_active_zone_moves_window_at_its_own_midnight(
    client, settings, modules_on, tech, sup
):
    settings.TIME_ZONE = "Pacific/Chatham"
    midnight = datetime(2028, 1, 1, tzinfo=ZoneInfo(settings.TIME_ZONE)).astimezone(UTC)
    day = date(2028, 1, 1)
    jan = write(sup, period_from=day, period_to=day)
    with timezone.override(UTC):
        for instant, expected_month, programmes in (
            (midnight - timedelta(seconds=1), date(2027, 12, 1), []),
            (midnight, day, [jan.pk]),
        ):
            with happened_at(instant):
                client.force_login(tech)
                response = client.get(URL)
            assert response.status_code == 200
            counts = response.context["counts"]
            assert counts["months"][0]["month"] == expected_month
            assert [entry["programme"].pk for entry in counts["programmes"]] == programmes
            assert counts["first"] == (date(2027, 1, 1) if not programmes else date(2027, 2, 1))


def test_unplanned_note_disappears_when_only_the_planned_report_stays_in_window(
    client, make_audit, tech, sup
):
    with happened_at(datetime(2027, 1, 15, 12, tzinfo=UTC)):
        configure_classes(sup, "Observation")
        make_report(make_audit, sup, [], 1, 1)
    with happened_at(datetime(2027, 2, 15, 12, tzinfo=UTC)):
        programme = write(sup)
        item = add(programme, sup)
        approve(programme, sup)
        make_report(make_audit, sup, [item], 1, 0)

    for year, month, expected_unplanned in [(2027, 12, 2), (2028, 1, 0)]:
        with happened_at(datetime(year, month, 15, 12, tzinfo=UTC)):
            client.force_login(tech)
            response = client.get(URL)
        assert response.status_code == 200
        counts = response.context["counts"]
        assert counts["unplanned"]["findings"] == expected_unplanned
        (area,) = counts["areas"]
        assert (area["label"], area["findings"]) == (item.area, 1)
        panel = panel_text(response, "areas-heading")
        if expected_unplanned:
            assert "2 findings of audits planned from no programme item (1 closed, 1 open)" in panel
        else:
            assert "no programme item" not in panel
        help_text = help_for(
            response, "Findings by area", "Findings of audits planned from no programme item"
        )
        assert "when none do, the note does not mention them" in help_text


def test_one_separator_and_no_separator_match_the_revised_class_help(client, make_audit, sup, tech):
    with happened_at(datetime(2027, 6, 1, 12, tzinfo=UTC)):
        audit = start_audit(make_audit(), sup)
        for text in ("Cold\t  room", " COLD\u00a0ROOM ", "Coldroom", "Cold ro om"):
            choice = configure_classes(sup, text).other_classes[0]
            record(audit, sup, finding_class=choice)
        sign(audit, sup)
        client.force_login(tech)
        response = client.get(URL)
    assert response.status_code == 200
    classes = response.context["counts"]["classes"]
    assert [(row["label"], row["findings"]) for row in classes] == [
        ("COLD ROOM", 2),
        ("Cold ro om", 1),
        ("Coldroom", 1),
    ]
    description = help_for(response, "Findings by class", "Class")
    assert "a run counts as one space" in description


def test_switch_preserves_unknown_address_semantics_then_protects_the_live_page(
    client, modules_on, admin, tech, settings
):
    settings.DEBUG = False
    client.force_login(tech)

    def switch(enabled, revision):
        modules.set_enabled(
            actor=admin,
            key="internal_audits",
            enabled=enabled,
            expected_revision=revision,
            reason="Check the synthetic summary route.",
        )

    switch(False, 1)
    for method in (client.get, client.head, client.post):
        off = method(URL)
        missing = method("/round-three-unlisted/")
        assert off.status_code == missing.status_code == 404
        for header in ("Cache-Control", "Allow", "Location", "Content-Type"):
            assert off.get(header) == missing.get(header)
    switch(True, 2)
    for method, status in ((client.get, 200), (client.head, 200), (client.post, 405)):
        live = method(URL)
        assert live.status_code == status
        assert "no-store" in live.headers["Cache-Control"].split(", ")


def test_architecture_programme_rule_accounts_for_the_rest_of_the_current_month(
    client, modules_on, sup, tech, settings
):
    """Compare the programmes overlapping the twelve named months with the rendered selection."""
    with happened_at(datetime(2027, 12, 1, 12, tzinfo=UTC)):
        starts_today = write(sup, period_from=date(2027, 12, 6), period_to=date(2027, 12, 6))
        starts_tomorrow = write(sup, period_from=date(2027, 12, 7), period_to=date(2027, 12, 7))
    with happened_at(datetime(2027, 12, 6, 12, tzinfo=UTC)):
        client.force_login(tech)
        response = client.get(URL)
    assert response.status_code == 200
    counts = response.context["counts"]
    months = {row["month"] for row in counts["months"]}
    assert all(p.period_from.replace(day=1) in months for p in (starts_today, starts_tomorrow))
    assert [entry["programme"].pk for entry in counts["programmes"]] == [starts_today.pk]

    architecture = (settings.BASE_DIR / "docs/architecture.md").read_text()
    paragraph = next(p for p in architecture.split("\n\n") if p.startswith("The audit summary ("))
    programme_rule = " ".join(paragraph.split()).partition("from `coverage.programme_coverage`")[0]
    if "each programme overlapping them" in programme_rule:
        assert any(word in programme_rule for word in ("today", "started", "begun", "as of")), (
            "December 7 overlaps the displayed December but is excluded on December 6. "
            f"Architecture: {programme_rule}"
        )
