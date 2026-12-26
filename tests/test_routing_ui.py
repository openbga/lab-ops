"""Ticket rule editor, read-only trials, revision checks and ticket-scoped runs."""

import json

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from clients.models import ClientSite
from desk.models import ServiceRequest
from routing import services
from routing.models import Outcome, Rule, RuleRun
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db


@pytest.fixture
def editor(client, staff):
    admin = staff("rule-writer", "admin")
    client.force_login(admin)
    return admin


@pytest.fixture
def team():
    return Team.objects.create(name="Routing east", slug="routing-east")


@pytest.fixture
def category(team):
    group = RequestCategory.objects.create(key="service", name="Service")
    return RequestCategory.objects.create(
        parent=group,
        key="restricted",
        name="Restricted",
        is_restricted=True,
        default_team=team,
        default_priority="high",
    )


def url(action, rule=None):
    return reverse(f"routing:rule-{action}", args=[rule.pk] if rule else [])


def draft(**kwargs):
    return {
        "event": "created",
        "name": "Customer questions",
        "counts": "0",
        "group0": "all",
        "priority": "urgent",
        "reason": "Introduce a new queue.",
        **kwargs,
    }


def add(editor, **kwargs):
    values = {
        "actor": editor,
        "name": "Call team",
        "priority": "high",
        "conditions": {"all": []},
        "reason": "Monthly review.",
        **kwargs,
    }
    return services.create_rule(**values)


def test_actor_boundaries_no_configuration_or_ticket_text(
    client, staff, editor, team, category, monkeypatch
):
    rule = add(
        editor,
        event="client_reply",
        team=team,
        note="Retain the office copy.",
        conditions={"all": [{"field": "channel", "op": "eq", "value": "fax"}]},
    )
    ticket = ServiceRequest.objects.create(
        number="REQ-003311",
        created_by=editor,
        category=category,
        team=team,
        channel="fax",
        subject="Private ticket text",
    )
    RuleRun.objects.create(
        actor=editor,
        rule=rule,
        revision=rule.current,
        event="client_reply",
        request=ticket,
        matched=True,
        outcome=Outcome.APPLIED,
        priority="high",
        team=team,
        noted=True,
        notified=1,
    )
    for action in ("list", "detail"):
        page = client.get(url(action, rule if action == "detail" else None))
        assert page.status_code == 200
        assert b"Channel is Fax" in page.content
        assert b"May move restricted tickets" in page.content
        assert b"Private ticket text" not in page.content
    assert b"Retain the office copy" in page.content
    assert b"Monthly review" in page.content
    assert client.get(url("check")).status_code == 405
    client.force_login(staff("reviewer", "supervisor"))
    assert client.post(url("check"), draft()).status_code == 403
    assert b"Call team" in client.get(url("list")).content
    page = client.get(url("detail", rule))
    for phrase in (ticket.number, "Matched", "Priority set to High", "Internal note added"):
        assert phrase.encode() in page.content
    for phrase in (
        "Channel is Fax",
        "Private ticket text",
        "Retain the office copy",
        "Monthly review",
        url("move", rule),
        url("try"),
        url("change", rule),
    ):
        assert phrase.encode() not in page.content
    for action in ("create", "try", "change", "move", "retire"):
        path = url(action, None if action in ("create", "try") else rule)
        assert client.get(path).status_code == 403
        assert client.post(path, draft()).status_code == 403
    monkeypatch.setattr("routing.views.staff_requests", lambda user: ServiceRequest.objects.none())
    page = client.get(url("detail", rule))
    assert b"No runs to show" in page.content
    assert ticket.number.encode() not in page.content
    client.force_login(staff("reader", "technical"))
    assert client.get(url("list")).status_code == 403
    assert client.get(url("detail", rule)).status_code == 403


def test_add_review_and_change_keep_rows_and_stale_input(client, editor, team, category):
    path = url("create")
    assert b"Add condition" in client.get(path).content
    page = client.post(path, draft(adjust="add-group"))
    assert page.context["form"]["counts"].value() == "0,1"
    post = draft(
        counts="1,1",
        team=team.pk,
        group1="any",
        t0_0_field="category",
        t0_0_previous="category",
        t0_0_op="eq",
        t0_0_value=category.pk,
        t1_0_field="channel",
        t1_0_previous="channel",
        t1_0_op="in",
        t1_0_value=["phone", "fax"],
    )
    page = client.post(path, {**post, "preview": "1"})
    assert b"May move restricted tickets" in page.content
    assert b"Phone, Fax" in page.content
    assert not Rule.objects.exists()
    invalid = client.post(path, {**post, "reason": ""})
    assert invalid.context["form"].errors.keys() == {"reason"}
    assert invalid.context["form"]["t1_0_value"].value() == ["phone", "fax"]
    assert not Rule.objects.exists()
    page = client.post(path, post)
    rule = Rule.objects.get()
    assert page.url == url("detail", rule)
    assert rule.current.conditions["all"][1] == {
        "any": [{"field": "channel", "op": "in", "value": ["phone", "fax"]}]
    }
    change = url("change", rule)
    assert client.get(change).context["form"]["t1_0_value"].value() == ["phone", "fax"]
    post.update(name="Revised call handling", expected_revision=1)
    assert client.post(change, post).status_code == 302
    page = client.post(change, {**post, "name": "Another revision"})
    assert services.STALE.encode() in page.content
    assert page.context["form"]["name"].value() == "Another revision"
    assert rule.revisions.count() == 2
    team.is_active = False
    team.save(update_fields=["is_active"])
    assert b"Inactive team" in client.get(url("list")).content
    assert b"Inactive team" in client.get(url("detail", rule)).content


def test_move_checks_entire_list_and_retire_keeps_history(client, editor):
    first = add(editor)
    second = add(editor, name="Next")
    move = url("move", second)
    previous = client.get(move).context["form"]["expected_order"].value()
    post = {
        "expected_revision": 1,
        "reason": "Place before the call team.",
        "expected_order": previous,
        "position": 1,
    }
    add(editor, name="Another")
    assert services.STALE.encode() in client.post(move, post).content
    post["expected_order"] = client.get(move).context["form"]["expected_order"].value()
    assert client.post(move, post).status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert (second.position, first.position) == (1, 2)
    retire = url("retire", second)
    assert b"Retire rule" in client.get(retire).content
    assert (
        client.post(retire, {"expected_revision": 2, "reason": "Coverage ended."}).status_code
        == 302
    )
    page = client.get(url("detail", second))
    assert b"Coverage ended" in page.content
    assert b"Place before the call team" in page.content
    assert url("change", second).encode() not in page.content
    assert client.get(url("change", second)).status_code == 404
    assert second.revisions.count() == 3


def test_timed_notifications_lookups_and_refresh(client, editor, client_org, staff):
    site = ClientSite.objects.create(client=client_org, name="Branch three")
    post = draft(
        counts="1",
        event="elapsed",
        state="unassigned",
        minutes=240,
        business="on",
        notify=["assignee", "leads"],
        staff=[editor.pk],
        note="Check with dispatch.",
        t0_0_field="site",
        t0_0_previous="site",
        t0_0_op="eq",
        t0_0_value=site.pk,
    )
    page = client.post(url("create"), {**post, "adjust": "add-0"})
    assert page.context["form"]["counts"].value() == "2"
    assert b"Branch three" in page.content
    assert page.context["form"]["notify"].value() == ["assignee", "leads"]
    assert client.post(url("create"), post).status_code == 302
    revision = Rule.objects.get().current
    assert revision.timer == {"state": "unassigned", "minutes": 240, "business": True}
    assert revision.notify == ["assignee", "leads", f"staff:{editor.pk}"]
    assert revision.conditions["all"][0]["value"] == str(site.pk)
    lookup = reverse("lookup", args=["rule-sites"])
    assert "Branch three" in client.get(lookup, {"q": "Branch"}).json()["results"][0]["text"]
    site.is_active = False
    site.save(update_fields=["is_active"])
    assert client.get(lookup).json()["results"] == []
    client.force_login(staff("other", "supervisor"))
    assert client.get(lookup).status_code == 403
    assert client.get(reverse("lookup", args=["rule-assignees"])).status_code == 403


def test_trial_matches_sample_defaults_with_no_ticket_or_run(client, editor, category, team):
    other = Team.objects.create(slug="west", name="Routing west")
    add(
        editor,
        team=other,
        priority="urgent",
        conditions={"all": [{"field": "priority", "op": "eq", "value": "high"}]},
    )
    path = url("try")
    page = client.post(path, {"event": "created", "category": category.pk})
    assert page.context["decision"].team == other
    assert page.context["priority"] == "Urgent"
    assert b"Matched" in page.content
    page = client.post(path, {"event": "created", "category": category.pk, "chosen_team": team.pk})
    assert page.context["decision"].team == team
    assert not ServiceRequest.objects.exists()
    assert not RuleRun.objects.exists()
    assert "no-store" in page.headers["Cache-Control"]


def test_approval_conditions_are_specific_to_staff_decisions(client, editor, category):
    from approvals.models import Step
    from request_forms.models import RequestTemplate
    from routing.engine import try_rules
    from routing.facts import sample_facts
    from routing.fields import load_catalog

    template = RequestTemplate.objects.create(key="dispatch", name="Dispatch", category=category)
    Step.objects.create(
        template=template, key="review", name="Office review", position=1, active=False
    )
    post = draft(
        event="approval",
        counts="2",
        t0_0_field="approval_outcome",
        t0_0_previous="approval_outcome",
        t0_0_op="eq",
        t0_0_value="changes",
        t0_1_field="approval_step",
        t0_1_previous="approval_step",
        t0_1_op="eq",
        t0_1_value="review",
    )
    fields = {"approval_outcome", "approval_step"}
    assert fields.isdisjoint(load_catalog(actor=editor, changes=True))
    invalid = client.post(url("create"), {**post, "event": "assigned"})
    assert invalid.context["form"].errors.keys() == {"t0_0_field", "t0_1_field"}
    preview = client.post(url("create"), {**post, "preview": "1"})
    assert b"Approval outcome is Approved with changes" in preview.content
    assert not Rule.objects.exists()
    assert client.post(url("create"), post).status_code == 302
    rule = Rule.objects.get()
    assert b"Approval step key is review" in client.get(url("detail", rule)).content
    with pytest.raises(ValidationError):
        add(editor, event="answer", conditions=rule.current.conditions)
    with pytest.raises(ValidationError):
        add(
            editor,
            event="approval",
            conditions={"all": [{"field": "to.team", "op": "empty", "value": ""}]},
        )
    trial = {"event": "approval", "approval_step": "review", "approval_outcome": "changes"}
    result = client.post(url("try"), trial)
    assert result.context["decision"].priority == "urgent"
    assert fields <= result.context["form"].fields.keys()
    assert (
        b"Did not match"
        in client.post(url("try"), {**trial, "approval_outcome": "approved"}).content
    )
    rejected = client.post(
        url("try"), {**trial, "approval_outcome": "withdrawn", "approval_step": "unknown"}
    )
    assert rejected.context["form"].errors.keys() == fields
    assert fields.isdisjoint(client.post(url("try"), {"event": "priority"}).context["form"].fields)
    facts = sample_facts({key: trial[key] for key in fields}, result.context["form"].catalog)
    with pytest.raises(ValidationError):
        try_rules(actor=editor, facts=facts, event="status")
    assert not RuleRun.objects.exists()


def test_approver_tables_are_unavailable_for_routing(client, editor, category):
    from decision_tables.services import import_table, preview_import
    from request_forms.models import RequestTemplate

    template = RequestTemplate.objects.create(key="dispatch", name="Dispatch", category=category)
    payload = {
        "actor": editor,
        "name": "Dispatch reviewers",
        "content": f"priority,approvers\nhigh,{editor.pk}\n".encode(),
        "purpose": "approvers",
        "template": template,
    }
    preview = preview_import(**payload)
    version = import_table(
        **payload,
        reason="Name the reviewers.",
        digest=preview.digest,
        expected_version=preview.expected_version,
    )
    assert b"Dispatch reviewers" not in client.get(url("create")).content
    direct = client.post(url("create"), draft(adjust="add-action-team"))
    assert b"No ticket routing tables have been published." in direct.content
    assert b"remove the direct team" not in direct.content
    post = draft(table=version.table_id, priority="", event="approval", preview="1")
    assert client.post(url("create"), post).context["form"].errors.keys() == {"table"}
    # Do not trust even a previously hydrated object, including its table purpose.
    table = version.table
    table.purpose = "routing"
    with pytest.raises(ValidationError, match="ticket routing table"):
        add(editor, table=table, priority="", event="approval")
    assert not Rule.objects.exists()


def test_try_table_reports_version_row_and_skip(client, editor, category, team):
    from decision_tables.services import import_table, preview_import

    payload = {
        "actor": editor,
        "name": "Desk routing",
        "content": f"channel,team,set_priority\nfax,{team.pk},low\n".encode(),
    }
    preview = preview_import(**payload)
    version = import_table(
        **payload,
        reason="Launch fax queue.",
        digest=preview.digest,
        expected_version=preview.expected_version,
    )
    path = url("create")
    assert b"add-action-table" in client.get(path).content
    direct = client.post(path, draft(adjust="add-action-team"))
    assert b"add-action-table" not in direct.content
    assert b"remove the direct team" in direct.content
    lookup = client.post(path, draft(priority="", adjust="add-action-table"))
    assert b"add-action-team" not in lookup.content
    assert b"add-action-priority" not in lookup.content
    assert b"Desk routing" in lookup.content
    conflict = client.post(path, draft(action_rows=["table"], table=version.table_id))
    assert conflict.context["form"].errors.keys() == {"table"}
    assert not Rule.objects.exists()
    post = draft(table=version.table_id, priority="")
    assert client.post(path, post).status_code == 302
    assert b"May move restricted tickets" in client.get(url("list")).content
    page = client.post(url("try"), {"event": "created", "channel": "fax"})
    assert "Version 1 · Row 2" in page.content.decode()
    assert page.context["priority"] == "Low"
    page = client.post(url("try"), {"event": "created", "channel": "phone"})
    assert b"No matching table row" in page.content
    assert not RuleRun.objects.exists()


def test_answer_input_precision_type_change_and_hidden_values(client, editor, category):
    from request_forms.models import FieldKind, RequestTemplate, TemplateField

    template = RequestTemplate.objects.create(name="Orders", key="order", category=category)
    field = TemplateField.objects.create(
        template=template, label="Estimated cost", key="cost", kind=FieldKind.NUMBER
    )
    key = f"answer.{field.pk}"
    post = draft(
        counts="1",
        t0_0_field=key,
        t0_0_previous=key,
        t0_0_kind="number",
        t0_0_op="gte",
        t0_0_value="1.2345",
    )
    invalid = client.post(url("create"), {**post, "t0_0_value": "1e2"})
    assert "t0_0_value" in invalid.context["form"].errors
    sample = {**post, f"sample-{key}": "1.2344"}
    assert not client.post(url("check"), sample).json()["matched"]
    sample[f"sample-{key}"] = "1.2345"
    assert client.post(url("check"), sample).json()["matched"]
    assert client.post(url("create"), post).status_code == 302
    rule = Rule.objects.get()
    page = client.post(url("try"), {"event": "created", key: "1.2344"})
    assert not page.context["decision"].steps[0].matched
    page = client.post(url("try"), {"event": "created", key: "1.2345"})
    assert page.context["decision"].steps[0].matched
    field.holds_patient_information = True
    field.save(update_fields=["holds_patient_information"])
    rejected = client.post(url("check"), sample)
    assert "error" in rejected.json() and b"1.2345" not in rejected.content
    for path in (url("list"), url("detail", rule), url("change", rule), url("try")):
        page = client.get(path)
        assert b"Estimated cost" not in page.content
        assert b"1.2345" not in page.content
    page = client.post(url("change", rule), {**post, "expected_revision": 1})
    assert b"Estimated cost" not in page.content
    assert b"1.2345" not in page.content
    assert rule.revisions.count() == 1


def test_changed_and_timed_event_trials(client, editor):
    add(
        editor,
        event="priority",
        conditions={"all": [{"field": "from.priority", "op": "eq", "value": "urgent"}]},
    )
    add(
        editor,
        name="Late",
        event="elapsed",
        timer={"state": "unassigned", "minutes": 30, "business": True},
    )
    page = client.post(
        url("try"),
        {
            "event": "priority",
            "from.priority": "urgent",
            "to.priority": "low",
        },
    )
    assert page.context["priority"] == "High"
    assert page.context["decision"].steps[0].matched
    sample = {"event": "elapsed", "state": "unassigned", "minutes": "30"}
    assert not client.post(url("try"), sample).context["decision"].steps
    page = client.post(url("try"), {**sample, "business": "on"})
    assert page.context["decision"].steps[0].matched


def test_edit_requires_explicit_removal_of_inactive_destination(client, editor, team):
    rule = add(editor, team=team)
    team.is_active = False
    team.save(update_fields=["is_active"])
    path = url("change", rule)
    assert b"Routing east (inactive)" in client.get(path).content
    page = client.post(path, draft(expected_revision=1, team=team.pk))
    assert "team" in page.context["form"].errors
    assert rule.revisions.count() == 1
    services.retire_rule(actor=editor, rule=rule, expected_revision=1, reason="No destination.")
    page = client.post(path, draft(expected_revision=1))
    assert services.STALE.encode() in page.content
    assert page.context["form"]["name"].value() == "Customer questions"


def test_preview_without_reason_does_not_publish_or_weaken_saves(client, editor):
    rule = add(editor)
    for path, extra in [(url("create"), {}), (url("change", rule), {"expected_revision": 1})]:
        post = draft(reason="", **extra)
        page = client.post(path, {**post, "preview": "1"})
        assert b"No changes saved." in page.content
        assert page.context["form"].fields["reason"].required
        assert client.post(path, post).context["form"].errors.keys() == {"reason"}
    assert Rule.objects.count() == rule.revisions.count() == 1
    assert not RuleRun.objects.exists()


def test_action_rows_survive_refresh_and_require_explicit_removal(client, editor):
    path = url("create")
    post = draft(event="client_reply", action_rows=["priority"], note="Review the request.")
    page = client.post(path, {**post, "adjust": "add-action-notify"})
    form = page.context["form"]
    assert form.focus == "notify"
    assert form["action_rows"].value() == ["priority", "note", "notify"]
    assert page.text.count('name="action_rows"') == 1
    post["action_rows"] = "priority note notify"
    assert 'value="priority note notify"' in page.text
    refresh = client.post(path, {**post, "adjust": "add-0"}).context["form"]
    assert refresh["action_rows"].value() == form["action_rows"].value()
    assert refresh["note"].value() == post["note"]
    assert client.post(path, post).context["form"].errors.keys() == {"notify"}
    post.update(notify=["leads"], event="created")
    invalid = client.post(path, {**post, "preview": "1"})
    assert invalid.context["form"].errors.keys() == {"event"}
    assert b"Review the request." in invalid.content
    assert not Rule.objects.exists()
    for key in ("notify", "note"):
        page = client.post(path, {**post, "adjust": f"remove-action-{key}"})
        form = page.context["form"]
        post["action_rows"] = form["action_rows"].value()
        assert key not in post["action_rows"]
        post.pop(key)
    assert client.post(path, post).status_code == 302
    revision = Rule.objects.get().current
    assert revision.priority == "urgent" and not revision.note and not revision.notify


def test_empty_groups_have_local_errors_and_stop_alone_is_not_an_action(client, editor):
    path = url("create")
    for values, field in [
        ({"group0": "any"}, "group0"),
        ({"counts": "0,0", "group1": "any"}, "group1"),
    ]:
        form = client.post(path, draft(**values)).context["form"]
        assert form.errors.keys() == {field}
    form = client.post(path, draft(priority="", stop="on")).context["form"]
    assert "Choose at least one action" in str(form.non_field_errors())
    assert not Rule.objects.exists()


def test_check_is_read_only_and_uses_the_same_group_and_change_logic(client, editor):
    post = {
        "event": "priority",
        "counts": "1,2",
        "group0": "all",
        "group1": "any",
        "t0_0_field": "channel",
        "t0_0_previous": "channel",
        "t0_0_op": "in",
        "t0_0_value": ["phone", "fax"],
        "t1_0_field": "from.priority",
        "t1_0_previous": "from.priority",
        "t1_0_op": "empty",
        "t1_1_field": "to.priority",
        "t1_1_previous": "to.priority",
        "t1_1_op": "eq",
        "t1_1_value": "urgent",
        "sample-channel": "phone",
        "sample-to.priority": "high",
    }
    path = url("check")
    response = client.post(path, post)
    assert "no-store" in response["Cache-Control"]
    assert response.json() == {"matched": True, "tests": [True, True, False]}
    # An unchanged value does not supply either side of a change.
    post["sample-from.priority"] = "high"
    assert client.post(path, post).json() == {"matched": False, "tests": [True, False, False]}
    post["group0"] = "any"
    assert client.post(path, post).json()["matched"]
    assert "error" in client.post(path, {**post, "counts": "1,0"}).json()
    assert "error" in client.post(path, {**post, "sample-channel": "unknown"}).json()
    assert "error" in client.post(path, {**post, "t0_0_previous": "priority"}).json()
    assert client.post(path, {**post, "counts": "51"}).status_code == 400
    assert client.post(path, draft()).json() == {"matched": True, "tests": []}
    assert not Rule.objects.exists()
    assert not RuleRun.objects.exists()
    assert not ServiceRequest.objects.exists()


def test_sample_and_view_survive_adjustment_but_are_never_published(client, editor):
    post = draft(
        counts="1",
        t0_0_field="channel",
        t0_0_previous="channel",
        t0_0_op="eq",
        t0_0_value="phone",
        condition_view="rows",
        sample_open="1",
        **{"sample-channel": "fax"},
    )
    page = client.post(url("create"), {**post, "adjust": "add-group"})
    form = page.context["form"]
    assert form["condition_view"].value() == "rows"
    assert form["sample_open"].value() == "1"
    assert form.sample["channel"].value() == "fax"
    assert client.post(url("create"), post).status_code == 302
    rule = Rule.objects.get()
    assert rule.current.conditions == {"all": [{"field": "channel", "op": "eq", "value": "phone"}]}
    reopened = client.get(url("change", rule)).context["form"]
    assert not reopened["condition_view"].value()
    assert not reopened.sample["channel"].value()


@pytest.mark.parametrize(
    "values",
    [{"t0_0_values": '["phone","fax"]'}, {"t0_0_value": ["phone", "fax"]}],
    ids=["compact", "repeated"],
)
def test_single_comparison_needs_a_choice_when_narrowing_a_list(client, editor, values):
    path = url("create")
    post = draft(counts="1", t0_0_field="channel", t0_0_previous="channel", t0_0_op="eq")
    ambiguous = {**post, **values}
    refreshed = client.post(path, {**ambiguous, "adjust": "t0_0_op"}).context["form"]
    assert refreshed.focus == "t0_0_value"
    assert not refreshed["t0_0_value"].value()
    assert "error" in client.post(url("check"), ambiguous).json()
    for extra in ({"preview": "1"}, {}):
        form = client.post(path, {**ambiguous, **extra}).context["form"]
        assert form.has_error("t0_0_value", "required")
    assert not Rule.objects.exists()
    assert client.post(path, {**post, "t0_0_value": "phone"}).status_code == 302
    assert Rule.objects.get().current.conditions["all"][0]["value"] == "phone"


def test_compact_condition_lists_still_validate_each_choice(client, editor):
    path = url("create")
    post = draft(
        counts="1",
        t0_0_field="channel",
        t0_0_previous="channel",
        t0_0_op="in",
        t0_0_values=json.dumps(["phone", "fax"]),
    )
    adjusted = client.post(path, {**post, "adjust": "add-group"})
    assert adjusted.context["form"]["t0_0_value"].value() == ["phone", "fax"]
    unavailable = {**post, "t0_0_values": json.dumps(["phone", "unavailable"])}
    assert "t0_0_value" in client.post(path, unavailable).context["form"].errors
    assert "error" in client.post(url("check"), unavailable).json()
    for invalid in (
        {"t0_0_values": "["},
        {"t0_0_values": json.dumps(["phone", 1])},
        {"t0_0_values": r'["phone", "\ud800"]'},
        {"t0_0_values": r'["phone", "\u0000"]'},
        {"t0_0_values": json.dumps(["phone"] * 101)},
        {"t0_0_values": [post["t0_0_values"]] * 2},
        {"t0_0_value": ["phone"]},
        {f"t0_{i}_values": post["t0_0_values"] for i in range(51)},
    ):
        assert client.post(path, {**post, **invalid}).status_code == 400
    assert not Rule.objects.exists()


@pytest.fixture
def multiple_answer(category):
    from request_forms.models import FieldKind, RequestTemplate, TemplateField

    template = RequestTemplate.objects.create(name="Orders", key="order", category=category)
    return TemplateField.objects.create(
        template=template,
        label="Supplies",
        key="supplies",
        kind=FieldKind.MULTIPLE_CHOICE,
        choices=["Box, small", "Tape", "12"],
    )


def test_compact_sample_answers_are_checked_but_never_published(client, editor, multiple_answer):
    answer = multiple_answer
    key = f"answer.{answer.pk}"
    post = draft(
        counts="1",
        t0_0_field=key,
        t0_0_previous=key,
        t0_0_kind=answer.kind,
        t0_0_op="eq",
        t0_0_value="Tape",
    )
    name = f"sample-{key}"
    packed = f"{name}-values"
    sample = {**post, packed: json.dumps(answer.choices)}
    check = url("check")
    assert client.post(check, sample).json()["matched"]
    assert client.post(check, {**post, name: answer.choices}).json()["matched"]
    assert "error" in client.post(check, {**post, packed: '["Tape", "Missing"]'}).json()
    for invalid in ({name: "Tape"}, {packed: "["}, {packed: '["Tape", 1]'}, {packed: ["[]", "[]"]}):
        assert client.post(check, {**sample, **invalid}).status_code == 400
    page = client.post(url("create"), {**sample, "adjust": "add-group"})
    assert page.context["form"].sample[key].value() == answer.choices
    assert not Rule.objects.exists()
    assert client.post(url("create"), sample).status_code == 302
    rule = Rule.objects.get()
    assert rule.current.conditions["all"][0]["value"] == "Tape"
    assert not client.get(url("change", rule)).context["form"].sample[key].value()


@pytest.mark.parametrize("compact", [True, False])
def test_preview_keeps_a_stale_sample_invalid(client, editor, multiple_answer, compact):
    key = f"answer.{multiple_answer.pk}"
    post = draft(
        counts="1",
        t0_0_field=key,
        t0_0_previous=key,
        t0_0_kind=multiple_answer.kind,
        t0_0_op="eq",
        t0_0_value="Tape",
    )
    name = f"sample-{key}"
    values = ["Tape", "Retired", "Another retired choice"]
    sample = {f"{name}-values": json.dumps(values)} if compact else {name: values}
    page = client.post(url("create"), {**post, **sample, "preview": "1"})
    assert "preview" in page.context
    field = page.context["form"].sample[key]
    html = str(field)
    assert html.count("Remove unavailable choices") == 1
    assert "Retired" not in html and "Another retired choice" not in html
    selected = [option.data["value"] for option in field if option.data["selected"]]
    assert "error" in client.post(url("check"), {**post, name: selected}).json()
    assert client.post(url("check"), {**post, name: "Tape"}).json()["matched"]
    # A stale sample blocks the check only. It is never part of the saved rule.
    assert client.post(url("create"), {**post, name: selected}).status_code == 302
    assert Rule.objects.get().current.conditions["all"][0]["value"] == "Tape"


def test_trial_checks_compact_answers_against_the_published_rules(client, editor, multiple_answer):
    answer = multiple_answer
    key = f"answer.{answer.pk}"
    add(editor, conditions={"all": [{"field": key, "op": "eq", "value": "Box, small"}]})
    path = url("try")
    packed = f"{key}-values"
    sample = {"event": "created", packed: json.dumps(answer.choices)}
    for post in (sample, {"event": "created", key: answer.choices}):
        page = client.post(path, post)
        assert page.context["decision"].steps[0].matched
        assert page.context["form"][key].value() == answer.choices
    refresh = client.post(path, {**sample, "adjust": "event"})
    assert refresh.context["form"][key].value() == answer.choices
    stale = client.post(path, {**sample, packed: '["Box, small", "Missing"]'})
    assert key in stale.context["form"].errors and "decision" not in stale.context
    assert "Remove unavailable choices" in str(stale.context["form"][key])
    assert "Missing" not in stale.text
    for invalid in ({key: "Tape"}, {packed: "["}, {packed: ["[]", "[]"]}):
        assert client.post(path, {**sample, **invalid}).status_code == 400
    assert not RuleRun.objects.exists()


def test_trial_rejects_lists_after_an_answer_becomes_a_number(client, editor, multiple_answer):
    from request_forms.models import FieldKind
    from request_forms.services import update_field

    key = f"answer.{multiple_answer.pk}"
    add(editor, conditions={"all": [{"field": key, "op": "eq", "value": "Tape"}]})
    choices = multiple_answer.choices
    update_field(
        actor=editor,
        field_id=multiple_answer.pk,
        expected_revision=multiple_answer.revision,
        kind=FieldKind.NUMBER,
        reason="Count supplies instead.",
    )
    for values in ({f"{key}-values": json.dumps(choices)}, {key: choices}):
        page = client.post(url("try"), {"event": "created", **values})
        assert key in page.context["form"].errors and "decision" not in page.context
    corrected = client.post(url("try"), {"event": "created", key: "12"})
    assert "decision" in corrected.context


def test_unavailable_list_choice_needs_review_after_row_changes(client, editor, multiple_answer):
    from request_forms.services import update_field

    key = f"answer.{multiple_answer.pk}"
    rule = add(editor, conditions={"all": [{"field": key, "op": "in", "value": ["Tape", "12"]}]})
    update_field(
        actor=editor,
        field_id=multiple_answer.pk,
        expected_revision=multiple_answer.revision,
        choices=["Box, small", "Tape"],
        reason="Retire the numbered option.",
    )
    path = url("change", rule)
    page = client.get(path)
    assert 'name="t0_0_confirm"' in page.text and "Remove unavailable choices" in page.text
    assert ">12</option>" not in str(page.context["form"]["t0_0_value"])
    previous = page.context["form"]["t0_0_previous"].value()
    assert previous == f"review:{key}"
    post = draft(
        expected_revision=1,
        counts="1",
        t0_0_field=key,
        t0_0_previous=previous,
        t0_0_kind=multiple_answer.kind,
        t0_0_op="in",
        t0_0_value=["Tape"],
    )
    assert "error" in client.post(url("check"), post).json()
    for submit in ({"preview": "1"}, {}):
        response = client.post(path, {**post, **submit})
        assert "t0_0_confirm" in response.context["form"].errors
        assert "preview" not in response.context
    assert rule.revisions.count() == 1
    second = {name.replace("t0_0_", "t0_1_"): value for name, value in post.items()}
    moved = client.post(path, {**second, "counts": "2", "adjust": "remove-0-0"})
    assert 'name="t0_0_confirm"' in moved.text
    assert moved.context["form"]["t0_0_value"].value() == ["Tape"]
    assert moved.context["form"]["t0_0_previous"].value() == previous
    confirmed = {**post, "t0_0_confirm": "on", f"sample-{key}": "Tape"}
    assert client.post(url("check"), confirmed).json()["matched"]
    # Another choice disappearing during the edit needs its own confirmation.
    stale = client.post(path, {**confirmed, "t0_0_value": ["Tape", "Another"]})
    form = stale.context["form"]
    assert form.has_error("t0_0_value", "invalid_choice")
    row = form.groups[0][1][0]
    assert row["previous"].value() == previous and not row["confirm"].value()
    assert rule.revisions.count() == 1
    assert client.post(path, confirmed).status_code == 302
    rule.refresh_from_db()
    assert rule.current.conditions["all"][0]["value"] == ["Tape"]
    assert 'name="t0_0_confirm"' not in client.get(path).text


@pytest.mark.parametrize("op", ["eq", "empty"])
def test_changing_comparison_keeps_pending_choice_review(client, editor, op):
    path = url("create")
    post = draft(
        event="client_reply",
        counts="1",
        t0_0_field="from.priority",
        t0_0_previous="review:from.priority",
        t0_0_op=op,
        t0_0_value="high",
    )
    form = client.post(path, {**post, "adjust": "t0_0_op"}).context["form"]
    assert form["t0_0_previous"].value() == "review:from.priority"
    assert not form["t0_0_confirm"].value()
    assert "error" in client.post(url("check"), post).json()
    for extra in ({"preview": "1"}, {}):
        form = client.post(path, {**post, **extra}).context["form"]
        assert form.has_error("t0_0_confirm", "required")
    assert not Rule.objects.exists()
    assert client.post(path, {**post, "t0_0_confirm": "on"}).status_code == 302
    assert Rule.objects.get().current.conditions["all"][0]["op"] == op


def test_unavailable_notification_recipients_survive_draft_changes(client, editor, staff):
    inactive = staff("former-recipient", "technical")
    other = staff("former-supervisor", "supervisor")
    notify = ["leads", f"staff:{editor.pk}", f"staff:{inactive.pk}", f"staff:{other.pk}"]
    rule = add(editor, event="client_reply", notify=notify)
    path = url("change", rule)
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    other.groups.clear()
    post = draft(
        expected_revision=1,
        event="client_reply",
        action_rows="priority notify staff",
        notify=["leads"],
        staff=[editor.pk, inactive.pk, other.pk],
    )

    # An account can become unavailable before opening the rule or while editing it.
    for page in (
        client.get(path),
        client.post(path, {**post, "adjust": "add-0"}),
        client.post(path, post),
    ):
        picker = str(page.context["form"]["staff"])
        assert picker.count("Unavailable recipients") == 1
        assert editor.username in picker
        assert inactive.username not in picker and other.username not in picker
        assert f'value="{inactive.pk}"' not in picker and f'value="{other.pk}"' not in picker

    post["staff"] = [editor.pk, "unavailable"]
    adjusted = client.post(path, {**post, "adjust": "add-action-note"})
    assert "Unavailable recipients" in str(adjusted.context["form"]["staff"])
    removed = client.post(path, {**post, "adjust": "remove-action-staff"})
    assert removed.context["form"]["action_rows"].value() == ["priority", "notify"]
    for submit in ({"preview": "1"}, {}):
        page = client.post(path, {**post, **submit})
        assert "Remove unavailable recipients" in page.context["form"].errors["staff"][0]
        assert "Unavailable recipients" in str(page.context["form"]["staff"])
        assert "preview" not in page.context
    assert rule.revisions.count() == 1
    assert client.post(path, {**post, "staff": [editor.pk]}).status_code == 302
    rule.refresh_from_db()
    assert rule.current.notify == notify[:2]
    assert rule.revisions.get(number=1).notify == notify


def test_multiple_triggers_share_actions_and_try_rules_uses_the_selected_event(
    client, editor, team
):
    path = url("create")
    post = draft(team=team.pk, notify=["leads"], staff=[editor.pk])
    form = client.post(path, {**post, "adjust": "add-trigger"}).context["form"]
    assert form.focus == "trigger1_event"
    assert [row["event"].value() for row in form.trigger_rows] == ["created", ""]
    assert not form.has_later_event
    assert form["notify"].value() == ["leads"]
    assert {field.name for field in form.action_fields} == {"team", "priority", "notify", "staff"}
    assert "note" not in {field.name for field in form.action_options}
    post.update(trigger1_event="priority")
    form = client.post(path, {**post, "adjust": "trigger1_event"}).context["form"]
    assert form.focus == "trigger1_event"
    assert form.has_later_event and not form.changes
    assert form["trigger1_field"].is_hidden
    assert form["trigger1_value"].value() == "any"
    post.update(trigger1_field="to.priority")
    assert form.trigger_rows[1]["change_label"] == "Priority changed to"
    assert form["trigger1_previous"].value() == "to.priority"
    post.update(trigger1_previous="to.priority", trigger1_value="any")
    assert client.post(path, {**post, "preview": "1"}).context["preview"].when == (
        "Ticket raised or Priority changed"
    )
    post["trigger1_value"] = "high"
    preview = client.post(path, {**post, "preview": "1"}).context["preview"]
    assert preview.when == "Ticket raised or Priority changed to High"
    assert "Send email to Team leads" in preview.actions
    assert not Rule.objects.exists()
    assert client.post(path, post).status_code == 302
    rule = Rule.objects.get()
    assert rule.current.triggers == [
        {"event": "created"},
        {"event": "priority", "condition": {"field": "to.priority", "op": "eq", "value": "high"}},
    ]
    assert rule.current.notify == ["leads", f"staff:{editor.pk}"]
    assert "Ticket raised or Priority changed to High" in client.get(url("list")).text
    edit = url("change", rule)
    reopened = client.get(edit).context["form"]
    assert reopened["trigger1_value"].value() == "high"
    assert reopened["trigger1_field"].value() == "to.priority"
    sample = {"event": "priority", "from.priority": "low", "to.priority": "high"}
    page = client.post(url("try"), sample)
    assert {"from.priority", "to.priority"}.issubset(page.context["form"].samples)
    assert page.context["decision"].steps[0].matched
    assert "Priority changed" in page.context["steps"][0]["event"]
    page = client.post(url("try"), {**sample, "from.priority": "high"})
    assert not page.context["decision"].steps[0].matched
    assert client.post(url("try"), {"event": "created"}).context["decision"].steps[0].matched
    assert not RuleRun.objects.exists()
    post.update(expected_revision=1)
    reduced = client.post(edit, {**post, "adjust": "remove-trigger-0"}).context["form"]
    assert reduced.focus == "event"
    assert reduced["event"].value() == "priority"
    assert reduced["trigger0_value"].value() == "high"
    assert "trigger1_event" not in reduced.fields
    assert reduced["staff"].value() == [str(editor.pk)]
    assert rule.revisions.count() == 1


def test_trigger_timers_keep_their_own_inputs_across_draft_adjustments(client, editor):
    post = draft(
        event="client_reply",
        trigger1_event="elapsed",
        trigger1_state="unassigned",
        trigger1_minutes="105",
        trigger1_business="on",
        trigger2_event="target",
        trigger2_target="response",
    )
    path = url("create")
    row = client.post(path, {**post, "adjust": "remove-trigger-0"}).context["form"]
    assert row["event"].value() == "elapsed" and row["minutes"].value() == "105"
    assert row["trigger1_target"].value() == "response"
    page = client.post(path, {**post, "preview": "1"})
    assert "Unassigned for 105 business minutes or First response target passed" in page.text
    assert client.post(path, post).status_code == 302
    rule = Rule.objects.get()
    assert rule.current.triggers[1] == {
        "event": "elapsed",
        "timer": {"state": "unassigned", "minutes": 105, "business": True},
    }
    reopened = client.get(url("change", rule)).context["form"]
    assert reopened["trigger1_minutes"].value() == 105
    assert reopened["trigger1_business"].value()
    assert reopened["trigger2_target"].value() == "response"


def test_intake_trial_uses_current_facts_for_rules_shared_with_later_events(
    client, editor, category, team
):
    from locations.models import PerformingLaboratory
    from teams.models import TeamMembership

    other = Team.objects.create(slug="west", name="Routing west")
    TeamMembership.objects.create(team=team, user=editor)
    path = url("try")
    sample = {"event": "created", "category": category.pk}
    assert "assignee" not in client.get(path).context["form"].fields
    add(
        editor,
        triggers=[{"event": "status"}, {"event": "created"}],
        team=other,
        priority="urgent",
        conditions={
            "all": [
                {"field": "status", "op": "eq", "value": "open"},
                {"field": "team", "op": "eq", "value": str(team.pk)},
                {"field": "assignee", "op": "eq", "value": str(editor.pk)},
            ]
        },
    )
    page = client.post(path, sample)
    assert "assignee" in page.context["form"].samples
    assert not page.context["decision"].steps[0].matched
    sample["assignee"] = editor.pk
    page = client.post(path, sample)
    decision = page.context["decision"]
    assert decision.steps[0].matched and decision.priority == "urgent"
    assert decision.team == team  # Choosing a person protects the starting team.
    page = client.post(path, {**sample, "chosen_team": other.pk})
    assert "assignee" in page.context["form"].errors
    PerformingLaboratory.objects.create(code="WEST", name="Routing lab")
    page = client.post(path, sample)
    assert "assignee" not in page.context["form"].fields
    assert not page.context["decision"].steps[0].matched
    assert not ServiceRequest.objects.exists() and not RuleRun.objects.exists()


def test_trigger_filter_cannot_disclose_or_reuse_an_unavailable_answer(client, editor, category):
    from request_forms.models import FieldKind, RequestTemplate, TemplateField

    template = RequestTemplate.objects.create(name="Orders", key="order", category=category)
    field = TemplateField.objects.create(
        template=template, label="Estimated cost", key="cost", kind=FieldKind.NUMBER
    )
    key = f"to.answer.{field.pk}"
    post = draft(
        trigger1_event="answer",
        trigger1_field=key,
        trigger1_previous=key,
        trigger1_kind="number",
        trigger1_value="42.005",
    )
    path = url("create")
    assert (
        "trigger1_value"
        in client.post(path, {**post, "trigger1_value": "3e7"}).context["form"].errors
    )
    assert client.post(path, post).status_code == 302
    rule = Rule.objects.get()
    assert rule.current.triggers[1]["condition"]["value"] == "42.005"
    field.holds_patient_information = True
    field.save(update_fields=["holds_patient_information"])
    for path in (url("list"), url("detail", rule), url("change", rule)):
        content = client.get(path).text
        assert "Estimated cost" not in content and "42.005" not in content
    post.update(expected_revision=1)
    path = url("change", rule)
    for extra in ({"adjust": "trigger1_event"}, {"preview": "1"}, {}):
        page = client.post(path, {**post, **extra})
        assert "Estimated cost" not in page.text and "42.005" not in page.text
        assert "Choose an available field or remove this trigger." in page.text
    first = draft(event="answer", trigger0_field="", adjust="event", expected_revision=1)
    page = client.post(path, first)
    assert page.context["form"]["trigger0_field"].value() == ""
    assert "Choose an available field or remove this trigger." in page.text
    assert rule.revisions.count() == 1


def test_trigger_validation_and_shared_condition_sample(client, editor):
    path = url("create")
    for values in (
        {"trigger2_event": "priority"},
        {"event": ["created", "status"]},
        {"trigger0_field": ["to.priority", "any"]},
        {"trigger1_previous": "to.priority"},
    ):
        assert client.post(path, draft(**values)).status_code == 400
    for post in (
        draft(trigger1_event="created"),
        draft(trigger1_event=""),
        draft(trigger1_event="priority", trigger1_field="to.status"),
        draft(trigger1_event="priority", trigger1_field="to.priority"),
        draft(event="client_reply", note="Call dispatch", trigger1_event="created"),
    ):
        page = client.post(path, {**post, "preview": "1"})
        assert page.context["form"].errors and "preview" not in page.context
    assert not Rule.objects.exists()
    post = draft(
        trigger1_event="assigned",
        trigger1_field="to.assignee",
        trigger1_previous="to.team",
        trigger1_value=editor.pk,
    )
    adjusted = client.post(path, {**post, "adjust": "trigger1_field"}).context["form"]
    assert not adjusted["trigger1_value"].value()
    invalid = client.post(path, post).context["form"]
    assert "Refresh choices and check the trigger again." in invalid.non_field_errors()
    assert "trigger1_value" not in invalid.fields
    post = draft(
        trigger1_event="status",
        counts="1",
        t0_0_field="to.status",
        t0_0_previous="to.status",
        t0_0_op="eq",
        t0_0_value="resolved",
    )
    sample = {**post, "sample-from.status": "open", "sample-to.status": "resolved"}
    assert client.post(url("check"), sample).json()["matched"]
    assert client.post(path, post).status_code == 302
