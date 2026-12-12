"""Round-one review of trend forms, their snapshots, and the quality lists. Synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, current_thread

import pytest
from django.db import connections
from django.urls import reverse
from django.utils.html import strip_tags

from core.models import AuditEvent
from nonconformance import capa_services, services, trend_views, trends
from nonconformance.models import Capa, CapaLink, Trend
from nonconformance.tests.test_capa_services import close, to_checked
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper
from nonconformance.tests.test_kept_typing import (
    browser_for,
    drawn_revision,
    kept_then_signed_in,
)

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(f"nonconformance:{name}", args=args)


def raise_record(tech, index, area="Receiving"):
    return services.raise_nonconformance(
        actor=tech,
        title=f"Synthetic counted record {index}",
        description="Synthetic incident details",
        source="internal",
        severity="minor",
        area=area,
    )


def reach_rule(lead, name="Receiving pattern"):
    rule, (reached,) = trends.create_rule(
        actor=lead, name=name, sources=[], grouping="area", period_days=14, threshold=2
    )
    return rule, reached


@pytest.fixture
def reached(module_on, lead, tech):
    for index in range(2):
        raise_record(tech, index)
    return reach_rule(lead)[1]


def action_url(action, reached):
    name = "trend-capa" if action == "open" else "trend-decision"
    return url(name, reached.pk)


def decision_fields(browser, action, reached, existing=None):
    page = browser.get(action_url(action, reached))
    assert page.status_code == 200
    fields = {"expected_revision": drawn_revision(page)}
    if action == "open":
        form = page.context["form"]
        fields.update(
            title=form["title"].value(),
            problem=form["problem"].value(),
            reason="Investigate repeated incidents.",
        )
    elif action == "link":
        fields.update(
            decision="link", number=existing.number, note="The existing plan covers this pattern."
        )
    else:
        fields.update(decision="no_capa", note="Synthetic closure reason")
    return fields


@pytest.mark.parametrize("winner", ["open", "link", "no_capa"])
@pytest.mark.parametrize("later", ["open", "link", "no_capa"])
def test_two_open_decision_forms_record_only_one_decision(reached, lead, lead2, winner, later):
    first, second = browser_for(lead), browser_for(lead2)
    capa = capa_services.raise_capa(
        actor=lead, title="Existing", problem="Synthetic", origin="other"
    )
    earlier_input = decision_fields(second, later, reached, capa)
    winning_input = decision_fields(first, winner, reached, capa)
    assert first.post(action_url(winner, reached), winning_input).status_code == 302
    decided = Trend.objects.values().get(pk=reached.pk)
    audit_count, capa_count = AuditEvent.objects.count(), Capa.objects.count()

    response = second.post(action_url(later, reached), earlier_input)
    assert response.status_code == 200
    form = response.context["form"]
    assert list(form.non_field_errors()) == [trends.DECIDED]
    for key, value in earlier_input.items():
        assert str(form[key].value()) == str(value)
    assert Trend.objects.values().get(pk=reached.pk) == decided
    assert AuditEvent.objects.count() == audit_count
    assert Capa.objects.count() == capa_count


def rule_fields(browser, name, rule, reason):
    path = url(f"trend-rule-{name}", rule.pk)
    page = browser.get(path)
    assert page.status_code == 200
    posted = {"expected_revision": drawn_revision(page), "reason": reason}
    if name == "edit":
        posted.update(name=reason, threshold=rule.threshold, period_days=rule.period_days)
    return path, posted


@pytest.mark.parametrize("winner", ["edit", "retire"])
@pytest.mark.parametrize("later", ["edit", "retire"])
def test_two_open_rule_forms_keep_the_first_change(reached, lead, lead2, winner, later):
    rule = reached.rule
    first, second = browser_for(lead), browser_for(lead2)
    left, original_fields = rule_fields(second, later, rule, "Second supervisor's draft")
    right, winning_fields = rule_fields(first, winner, rule, "First supervisor's change")
    assert first.post(right, winning_fields).status_code == 302
    rule.refresh_from_db()
    first_revision = rule.revision
    audit_count = AuditEvent.objects.count()
    response = second.post(left, original_fields)
    assert response.status_code == 200
    form = response.context["form"]
    assert trends.RULE_STALE in form.non_field_errors()
    assert form["reason"].value() == original_fields["reason"]
    rule.refresh_from_db()
    assert rule.revision == first_revision
    assert rule.is_retired == (winner == "retire")
    assert AuditEvent.objects.count() == audit_count


@pytest.mark.parametrize("new_state", ["closed", "reopened"])
def test_link_uses_capa_status_at_save(reached, ctx, new_state):
    to_checked(ctx)
    browser = browser_for(ctx.lead)
    path = action_url("link", reached)
    if new_state == "reopened":
        close(ctx)
    posted = decision_fields(browser, "link", reached, ctx.capa)
    if new_state == "reopened":
        second = browser_for(ctx.lead2)
        reopen_path = url("capa-reopen", ctx.capa.pk)
        page = second.get(reopen_path)
        assert (
            second.post(
                reopen_path,
                {"expected_revision": drawn_revision(page), "reason": "Repeat observation"},
            ).status_code
            == 302
        )
    else:
        close(ctx)
    ctx.capa.refresh_from_db()
    before = ctx.capa.revision

    response = browser.post(path, posted)
    reached.refresh_from_db()
    ctx.capa.refresh_from_db()
    if new_state == "closed":
        assert response.status_code == 200
        assert "is closed" in str(response.context["form"].errors["number"])
        assert reached.is_waiting
        assert ctx.capa.revision == before
    else:
        assert response.status_code == 302
        assert reached.capa_id == ctx.capa.pk
        assert ctx.capa.revision == before + 1
    assert not CapaLink.objects.exists()


def test_link_from_other_browser_invalidates_open_capa_edit(reached, ctx):
    reader, supervisor = browser_for(ctx.agent), browser_for(ctx.lead2)
    edit = url("capa-edit", ctx.capa.pk)
    form = reader.get(edit).context["form"]
    submitted = {
        "expected_revision": form["expected_revision"].value(),
        "title": "Proposed title",
        "problem": form["problem"].value(),
        "origin": form["origin"].value(),
        "reason": "Clarify scope",
    }
    assert (
        supervisor.post(
            action_url("link", reached), decision_fields(supervisor, "link", reached, ctx.capa)
        ).status_code
        == 302
    )
    refused = reader.post(edit, submitted)
    assert refused.status_code == 200
    assert capa_services.STALE in refused.context["form"].non_field_errors()
    assert refused.context["form"]["title"].value() == submitted["title"]
    ctx.capa.refresh_from_db()
    assert ctx.capa.title != submitted["title"]


def change_rule(lead, rule, name):
    return trends.change_rule(
        actor=lead,
        rule=rule,
        expected_revision=rule.revision,
        name=name,
        threshold=rule.threshold,
        period_days=rule.period_days,
        reason="Updated terminology",
    )[0]


def test_prefilled_capa_keeps_reached_facts_after_corrections(reached, lead, lead2):
    reader, editor = browser_for(lead), browser_for(lead2)
    posted = decision_fields(reader, "open", reached)
    records = list(trends.counted_records(reached))
    for record in records:
        assert record.number in posted["problem"]
        assert record.title not in posted["problem"]
    edit, fields = rule_fields(editor, "edit", reached.rule, "New receiving rule name")
    assert editor.post(edit, fields).status_code == 302
    services.update_details(
        actor=lead2,
        nc=records[0],
        expected_revision=records[0].revision,
        title="Corrected title",
        description="Clarified incident",
        source="equipment",
        severity="major",
        area="Dispatch",
        reason="Correction after the trend was reached",
    )
    detail = reader.get(url("trend-detail", reached.pk)).content.decode()
    assert all(value in detail for value in ["Receiving pattern", "Corrected title", "Dispatch"])
    assert "Each record as it stands now" in detail
    assert "The rule has changed since" in detail
    assert reader.post(action_url("open", reached), posted).status_code == 302
    result = Capa.objects.get()
    assert result.title == posted["title"]
    assert result.problem == posted["problem"]
    assert "Receiving" in result.problem
    assert "Dispatch" not in result.problem
    assert not result.nonconformance_links.exists()


def test_trend_reports_intervening_rule_changes_even_after_original_values_return(
    client, reached, lead
):
    original = reached.rule_name
    rule = change_rule(lead, reached.rule, "Intermediate name")
    change_rule(lead, rule, original)
    client.force_login(lead)
    page = client.get(url("trend-detail", reached.pk))
    assert page.status_code == 200
    live_panel = page.content.decode().split('id="reached-heading"', 1)[1].split("</section>", 1)[0]
    fact_notes = strip_tags(live_panel).split()
    assert "The rule has changed since" in " ".join(fact_notes)


@pytest.mark.parametrize("action", ["open", "no_capa", "edit", "retire"])
def test_session_limit_restores_text_and_original_revision(reached, lead, lead2, action):
    if action in ("open", "no_capa"):
        path = action_url(action, reached)
        fields = (
            {"title": "Draft title", "problem": "Draft problem"}
            if action == "open"
            else {"decision": "no_capa", "note": "Draft reason"}
        )
    else:
        path = url(f"trend-rule-{action}", reached.rule_id)
        fields = {"reason": "Draft rule reason"}
        if action == "edit":
            fields.update(name="Draft name", period_days="22", threshold="4")
    browser, token = kept_then_signed_in(lead, path, fields)
    other = browser_for(lead2)
    if action in ("open", "no_capa"):
        assert (
            other.post(
                action_url("no_capa", reached), decision_fields(other, "no_capa", reached)
            ).status_code
            == 302
        )
    else:
        edit_path, posted = rule_fields(other, "edit", reached.rule, "Adopted name")
        assert other.post(edit_path, posted).status_code == 302

    restored = browser.get(path)
    assert restored.status_code == 200
    assert drawn_revision(restored) == token["v"] == 1
    for key, value in fields.items():
        assert str(restored.context["form"][key].value()) == value
    audit_count = AuditEvent.objects.count()
    refused = browser.post(path, {**fields, "expected_revision": drawn_revision(restored)})
    assert refused.status_code == 200
    assert refused.context["form"].non_field_errors()
    assert AuditEvent.objects.count() == audit_count


def test_selected_rule_filter_chip_names_the_rule(reached, lead):
    browser = browser_for(lead)
    page = browser.get(url("trend-list"), {"rule": reached.rule_id})
    assert list(page.context["page_obj"]) == [reached]
    (chip,) = page.context["active_filters"]
    assert chip["value"] == reached.rule_name


def test_reused_rule_name_can_be_distinguished_in_the_filter(reached, lead):
    original = reached.rule
    trends.retire_rule(actor=lead, rule=original, expected_revision=1, reason="Watch again")
    replacement, newer = reach_rule(lead, name=original.name)
    reader = browser_for(lead)
    for rule, trend in ((original, reached), (replacement, newer)):
        page = reader.get(url("trend-list"), {"rule": rule.pk})
        assert list(page.context["page_obj"]) == [trend]
    labels = dict(page.context["filter_form"].fields["rule"].choices)
    assert labels[str(original.pk)] != labels[str(replacement.pk)]


def test_filter_views_include_retired_renamed_rules_and_empty_states(module_on, lead, tech):
    reader = browser_for(tech)
    path = url("trend-list")
    empty = reader.get(path)
    assert "No trends reached yet" in empty.content.decode()
    assert "No rules in use" in empty.content.decode()
    for index in range(2):
        raise_record(tech, index)
    a, waiting = reach_rule(lead, "Historical wording")
    b, decided = reach_rule(lead, "Other rule")
    a = change_rule(lead, a, "New wording")
    trends.retire_rule(actor=lead, rule=a, expected_revision=a.revision, reason="Superseded")
    trends.record_no_capa(actor=lead, trend=decided, expected_revision=1, note="Local correction")
    cases = [
        ({}, [waiting]),
        ({"show": "decided"}, [decided]),
        ({"show": "any"}, [decided, waiting]),
        ({"rule": a.pk}, [waiting]),
        ({"show": "any", "q": "Historical"}, [waiting]),
        ({"show": "any", "q": "New wording"}, []),
        ({"show": "decided", "decision": "no_capa", "rule": b.pk}, [decided]),
        ({"decision": "no_capa"}, []),
    ]
    for params, expected in cases:
        response = reader.get(path, params)
        assert response.status_code == 200
        assert list(response.context["page_obj"]) == expected, params
        if not expected:
            assert "No trends match" in response.content.decode()
    invalid = reader.get(path, {"rule": "unlisted"})
    assert "rule" in invalid.context["filter_form"].errors
    assert list(invalid.context["page_obj"]) == []


def test_prefill_lists_at_most_fifty_numbers(module_on, tech, lead):
    records = [raise_record(tech, index) for index in range(51)]
    _, reached = reach_rule(lead)
    page = browser_for(lead).get(action_url("open", reached))
    problem = page.context["form"]["problem"].value()
    assert all(record.number in problem for record in records[:50])
    assert records[-1].number not in problem
    assert "and 1 more, listed on the trend" in problem


@pytest.mark.django_db(transaction=True)
def test_capa_form_drawn_during_another_decision_keeps_its_original_revision(
    reached, lead, lead2, monkeypatch
):
    """A real GET starts, another browser decides, then the first browser receives and posts it."""
    original = trend_views._trend_or_404
    read, decided = Event(), Event()

    def pause_after_first_read(user, pk):
        result = original(user, pk)
        if current_thread().name.startswith("trend-drawing"):
            read.set()
            assert decided.wait(10)
        return result

    monkeypatch.setattr(trend_views, "_trend_or_404", pause_after_first_read)
    reader, writer = browser_for(lead), browser_for(lead2)
    open_url = action_url("open", reached)
    decision_url = action_url("no_capa", reached)
    decision = decision_fields(writer, "no_capa", reached)

    def read_form():
        try:
            return reader.get(open_url)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="trend-drawing") as pool:
        reading = pool.submit(read_form)
        try:
            assert read.wait(10)
            assert writer.post(decision_url, decision).status_code == 302
        finally:
            decided.set()
        page = reading.result(timeout=10)
    assert page.status_code == 200
    assert drawn_revision(page) == 1
    form = page.context["form"]
    refused = reader.post(
        open_url,
        {
            "reason": "Address the recurring problem.",
            "expected_revision": drawn_revision(page),
            "title": form["title"].value(),
            "problem": form["problem"].value(),
        },
    )
    assert refused.status_code == 200
    assert trends.DECIDED in refused.context["form"].non_field_errors()
    assert not Capa.objects.exists()


def test_group_snapshot_retains_area_as_written_on_oldest_record(module_on, tech, lead):
    first = raise_record(tech, 1, area="Cold  Room")
    second = raise_record(tech, 2, area="cold room")
    _, trend = reach_rule(lead)
    assert list(trends.counted_records(trend)) == [first, second]
    first.refresh_from_db()
    assert trend.group_area == first.area
