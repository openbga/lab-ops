"""Exercise the published rule list through real staff, portal, clock and history paths."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.urls import reverse

from core.models import AuditEvent
from decision_tables.services import import_table, preview_import
from desk.models import Channel, EntryKind, ServiceRequest
from desk.services import create_request
from desk.timeline import audit_changes, describe
from request_forms.tests.test_capture_consistency import other_connection
from routing import engine, services
from routing.facts import sample_facts
from routing.fields import load_catalog
from routing.models import Event, Outcome, Rule, RuleRevision, RuleRun
from taxonomy.choices import Priority
from taxonomy.models import RequestCategory
from teams.models import Team, ensure_default_team

pytestmark = pytest.mark.django_db
JUSTIFICATION = "Use the response team for this intake."
EVERY = {"all": []}


@dataclass
class Example:
    admin: object
    operator: object
    portal: object
    category: RequestCategory
    fallback: Team
    team: Team


@pytest.fixture
def case(staff, client_org, portal_user):
    client_org.state = "NY"
    client_org.save()
    parent = RequestCategory.objects.create(key="enquiries", name="Enquiries")
    fallback = ensure_default_team()
    team = Team.objects.create(name="Regional", slug="regional")
    category = RequestCategory.objects.create(
        parent=parent,
        key="delivery",
        name="Delivery",
        default_team=fallback,
        default_priority=Priority.NORMAL,
        client_may_raise=True,
    )
    return Example(
        staff("writer", "admin"),
        staff("operator", "client_services"),
        portal_user(client_org),
        category,
        fallback,
        team,
    )


def publish(case, **values):
    return services.create_rule(
        **{
            "actor": case.admin,
            "name": "East desk",
            "priority": Priority.HIGH,
            "reason": JUSTIFICATION,
            "conditions": EVERY,
            **values,
        },
    )


def intake(case, **values):
    return create_request(
        **{
            "actor": case.operator,
            "category": case.category,
            "channel": Channel.PHONE,
            "client": case.portal.client,
            "subject": "Example service request",
            "first_entry_kind": EntryKind.NOTE,
            "first_entry_body": "Example private message",
            **values,
        },
    )


def eq(key, value):
    return {"field": key, "op": "eq", "value": value}


def trial(case, **overrides):
    raw = {"channel": "phone", "priority": Priority.NORMAL, **overrides}
    return engine.try_rules(
        actor=case.admin,
        facts=sample_facts(raw, load_catalog()),
        team=case.fallback,
        priority=raw["priority"],
    )


def table(case, team, existing=None):
    values = {
        "name": "Coverage",
        "actor": case.admin,
        "content": f"client_state,team,set_priority\nNY,{team.pk},urgent\n".encode(),
        "table_id": existing,
    }
    preview = preview_import(**values)
    return import_table(
        **values,
        expected_version=preview.expected_version,
        digest=preview.digest,
        reason="Approve the New York queue.",
    )


def test_rules_use_original_facts_and_keep_exact_provenance(case, client, rf):
    first = publish(case, team=case.team)
    publish(
        case,
        name="Only high requests",
        priority=Priority.LOW,
        conditions={"all": [eq("priority", "high")]},
    )
    publish(
        case,
        name="After review",
        conditions={"all": [eq("priority", "normal")]},
        priority=Priority.URGENT,
        stop=True,
    )
    publish(case, name="Never reached", priority=Priority.LOW)
    preview = trial(case)
    assert not RuleRun.objects.exists()
    assert not ServiceRequest.objects.exists()
    assert (preview.team, preview.priority) == (case.team, Priority.URGENT)
    ticket = intake(case)
    assert (ticket.team, ticket.priority) == (preview.team, preview.priority)
    runs = list(ticket.rule_runs.order_by("pk"))
    assert (
        [s.outcome for s in preview.steps]
        == [r.outcome for r in runs]
        == [Outcome.APPLIED, Outcome.UNMATCHED, Outcome.APPLIED]
    )
    assert [(r.team_id, r.priority) for r in runs] == [
        (case.team.pk, "high"),
        (None, ""),
        (None, "urgent"),
    ]
    assert all(r.actor_id == case.operator.pk for r in runs)
    assert all(r.event == Event.CREATED for r in runs)
    services.change_rule(
        actor=case.admin,
        rule=first,
        expected_revision=1,
        name="Renamed",
        conditions=EVERY,
        priority=Priority.NORMAL,
        reason="Update the name.",
    )
    timeline = describe(list(ticket.entries.filter(event_action="rule_applied").order_by("pk")))
    assert "East desk (revision 1)" in timeline[0].phrase
    assert "Renamed" not in timeline[0].phrase
    history = AuditEvent.objects.filter(action="request.rule_applied", object_id=str(ticket.pk))
    assert history.count() == 2
    assert all("Example private" not in str(row.after) for row in history)
    request = rf.get("/")
    request.user = case.admin
    assert any(
        ("Ticket rule", "Not recorded", "East desk (revision 1)") in change.changes
        for change in audit_changes(history, request=request)
    )
    client.force_login(case.admin)
    page = client.get(reverse("desk:request-history", args=[ticket.pk]))
    assert "East desk (revision 1)" in page.text
    assert "Example private message" not in page.text


def test_portal_intake_and_explicit_team(case):
    publish(
        case,
        team=case.team,
        priority="",
        conditions={
            "any": [
                eq("channel", "portal"),
                eq("client_state", "NY"),
            ]
        },
    )
    assert intake(case, actor=case.portal).team == case.team
    manual = intake(case, team=case.fallback)
    assert manual.team == case.fallback
    assert manual.rule_runs.get().outcome == Outcome.KEPT
    publish(case, name="Urgent coverage", team=case.team, priority=Priority.URGENT)
    later = intake(case, team=case.fallback)
    assert later.team == case.fallback and later.priority == Priority.URGENT
    assert later.rule_runs.get(outcome=Outcome.APPLIED).team_id is None


def test_inactive_team_cancels_the_whole_rule_including_stop(case):
    publish(case, team=case.team, priority=Priority.URGENT, stop=True)
    publish(case, name="Standard queue", priority=Priority.LOW)
    Team.objects.filter(pk=case.team.pk).update(is_active=False)
    decision = trial(case)
    ticket = intake(case)
    assert decision.steps[0].outcome == Outcome.INACTIVE
    assert ticket.team == case.fallback and ticket.priority == Priority.LOW
    skipped = ticket.rule_runs.get(outcome=Outcome.INACTIVE)
    assert skipped.matched and skipped.team_id is None and not skipped.priority


def test_lookup_reuses_one_version_and_never_reinterprets_a_prior_run(case):
    first = table(case, case.team)
    publish(case, table=first.table, priority="", stop=True)
    publish(case, name="Fallback", priority=Priority.LOW)
    ticket = intake(case)
    run = ticket.rule_runs.get()
    assert ticket.team == case.team
    assert run.table_version == first and run.table_row.number == 2
    second = table(case, case.fallback, first.table_id)
    later = intake(case)
    assert later.team == case.fallback and later.rule_runs.get().table_version == second
    run.refresh_from_db()
    assert run.table_version == first and run.team == case.team
    no_client = intake(case, client=None)
    assert no_client.priority == Priority.LOW
    assert no_client.rule_runs.get(outcome=Outcome.NO_ROW).table_version == second
    assert trial(case, client_state="NY").steps[0].table_row.number == 2


def test_revision_order_and_retirement_are_recorded(case):
    one = publish(case)
    two = publish(case, name="Second", priority=Priority.LOW)
    three = publish(case, name="Third", priority=Priority.URGENT)
    order = services.ordering_key(Rule.objects.all())
    moved = services.move_rule(
        actor=case.admin,
        rule=one,
        position=3,
        expected_revision=1,
        expected_order=order,
        reason="Apply the local exception last.",
    )
    assert moved.current.number == 2
    assert list(Rule.objects.values_list("pk", "position")) == [
        (two.pk, 1),
        (three.pk, 2),
        (one.pk, 3),
    ]
    assert intake(case).priority == Priority.HIGH
    with pytest.raises(ValidationError, match="changed"):
        services.move_rule(
            actor=case.admin,
            rule=three,
            position=1,
            expected_revision=1,
            expected_order=order,
            reason="Stale reorder",
        )
    with pytest.raises(ValidationError, match="changed"):
        services.retire_rule(actor=case.admin, rule=one, expected_revision=1, reason="Stale change")
    retired = services.retire_rule(
        actor=case.admin, rule=three, expected_revision=1, reason="Covered by another queue."
    )
    assert retired.retired and retired.current.operation == "retired"
    assert list(Rule.objects.filter(retired=False).values_list("position", flat=True)) == [1, 2]
    assert not intake(case).rule_runs.filter(rule=retired).exists()
    assert AuditEvent.objects.filter(action="ticket_rule.moved", object_id=str(one.pk)).get().reason


@pytest.mark.parametrize(
    "change",
    [
        {"event": "unknown"},
        {"stop": "no"},
        {"priority": "severe"},
        {"reason": " "},
        {"event": "created", "note": "Private note"},
        {"notify": ["unknown"]},
        {"event": "assigned", "notify": ["person:2"]},
        {"priority": ""},
        {"conditions": {"all": [eq("subject", "example")]}},
        {"event": "elapsed"},
        {"event": "target", "timer": {"target": "status"}},
        {"event": "elapsed", "timer": {"state": "closed", "minutes": 1, "business": False}},
    ],
)
def test_invalid_definitions_leave_no_revision(case, change):
    with pytest.raises(ValidationError):
        publish(case, **change)
    assert not Rule.objects.exists()
    assert not RuleRevision.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="ticket_rule.").exists()


def test_authorization_rechecked_at_publication(case):
    first = publish(case)
    case.admin.groups.clear()
    with pytest.raises(PermissionDenied):
        publish(case)
    with pytest.raises(PermissionDenied):
        trial(case)
    with pytest.raises(PermissionDenied):
        services.retire_rule(actor=case.admin, rule=first, reason="Old form", expected_revision=1)
    assert first.revisions.count() == 1


def test_runs_and_revisions_are_immutable_and_audit_is_atomic(case, monkeypatch):
    rule = publish(case)
    ticket = intake(case)
    for row in (ticket.rule_runs.get(), rule.current):
        with pytest.raises(DatabaseError), transaction.atomic():
            type(row).objects.filter(pk=row.pk).update(actor_id=case.operator.pk)
        with pytest.raises(DatabaseError), transaction.atomic():
            type(row).objects.filter(pk=row.pk).delete()

    def refuse(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr("routing.actions.record_event", refuse)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        intake(case)
    assert ServiceRequest.objects.count() == RuleRun.objects.count() == 1
    monkeypatch.setattr("routing.services.record_event", refuse)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        publish(case)
    assert Rule.objects.count() == RuleRevision.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["rule", "table"])
def test_detail_reads_its_head_and_history_together(client, case, monkeypatch, kind):
    from decision_tables import views as table_views
    from routing import views as rule_views

    if kind == "rule":
        rule = publish(case)
        url = reverse("routing:rule-detail", args=[rule.pk])
        views = rule_views
        head = "revision"

        def edit():
            return services.retire_rule(
                actor=case.admin, rule=rule, expected_revision=1, reason="Trial ended"
            )

    else:
        version = table(case, case.team)
        url = reverse("decision_tables:table-detail", args=[version.table_id])
        views = table_views
        head = "version"

        def edit():
            return table(case, case.fallback, existing=version.table_id)

    read = views.get_object_or_404

    def read_then_publish(*args, **kwargs):
        record = read(*args, **kwargs)
        other_connection(edit)
        return record

    client.force_login(case.admin)
    with monkeypatch.context() as patch:
        patch.setattr(views, "get_object_or_404", read_then_publish)
        response = client.get(url)
    assert response.context[head].number == 1
    assert [item.number for item in response.context["history"]] == [1]
    assert client.get(url).context[head].number == 2


@pytest.mark.django_db(transaction=True)
def test_committed_rule_cannot_have_an_unpublished_revision(case):
    rule = publish(case)
    original = rule.current
    other = publish(case)
    heads = Rule.objects.filter(pk=rule.pk)
    with pytest.raises(DatabaseError, match="latest revision"), transaction.atomic():
        heads.update(current=other.current)
    retired = services.retire_rule(
        actor=case.admin, rule=rule, expected_revision=1, reason="Finished trial"
    )
    with pytest.raises(DatabaseError, match="latest revision"), transaction.atomic():
        original.pk = None
        original.number = retired.current.number + 1
        original.save(force_insert=True)
    assert heads.get().current == retired.current
    assert list(rule.revisions.values_list("number", flat=True)) == [2, 1]


@pytest.mark.django_db(transaction=True)
def test_competing_editors_cannot_publish_two_replacements(case):
    rule = publish(case)
    ready = Barrier(2)

    def edit(name):
        try:
            ready.wait(timeout=15)
            try:
                services.change_rule(
                    actor=case.admin,
                    rule=rule,
                    expected_revision=1,
                    name=name,
                    conditions=EVERY,
                    priority=Priority.LOW,
                    reason=JUSTIFICATION,
                )
            except ValidationError as error:
                assert "changed" in str(error)
                return False
            return True
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(edit, ["One", "Two"])) == [False, True]
    rule.refresh_from_db()
    assert rule.current.number == 2
    assert rule.revisions.count() == 2


def test_created_or_changed_to_value_routes_then_notifies_once(
    case, staff, settings, django_capture_on_commit_callbacks
):
    from django.core import mail

    from desk.services import update_properties
    from jobs.models import Notice
    from routing import notices
    from teams.models import TeamMembership

    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.PUBLIC_URL = "https://example.invalid"
    lead = staff("lead", "technical")
    TeamMembership.objects.create(team=case.team, user=lead, is_lead=True)
    rule = publish(
        case,
        triggers=[
            {"event": "priority", "condition": eq("to.priority", "urgent")},
            {"event": "created"},
        ],
        conditions={"all": [eq("channel", "phone")]},
        priority="",
        team=case.team,
        notify=["leads", f"staff:{lead.pk}"],
    )
    assert rule.current.event == Event.PRIORITY
    # The created event is the secondary trigger. The creation author is retained.
    with django_capture_on_commit_callbacks(execute=True):
        ticket = intake(case)
        assert ticket.team == case.team
        run = ticket.rule_runs.get()
        assert (run.event, run.actor, run.notified) == (Event.CREATED, case.operator, 1)
        assert not mail.outbox
    notices_sent = Notice.objects.filter(topic=notices.TOPIC, object_id=ticket.pk)
    assert notices_sent.get().recipient == lead
    emails = [m for m in mail.outbox if lead.email in m.to and ticket.number in m.body]
    assert len(emails) == 1 and "private message" not in emails[0].body

    def change(priority):
        return update_properties(
            actor=case.operator,
            request=ticket,
            expected_revision=ticket.revision,
            category=case.category,
            priority=priority,
        )

    ticket = change("high")
    assert ticket.rule_runs.latest("pk").outcome == Outcome.UNMATCHED
    assert notices_sent.count() == 1
    ticket = change("urgent")
    run = ticket.rule_runs.latest("pk")
    assert (run.event, run.outcome, run.notified) == (Event.PRIORITY, Outcome.APPLIED, 1)
    assert notices_sent.count() == 2
    # A changed-to value is on just one branch. The shared conditions apply to both.
    excluded = intake(case, channel="email")
    assert excluded.rule_runs.get().outcome == Outcome.UNMATCHED
    assert excluded.team == case.fallback
    assert not Notice.objects.filter(topic=notices.TOPIC, object_id=excluded.pk).exists()


def test_alternative_triggers_keep_one_revision_and_sample_only_real_changes(case):
    from routing.triggers import trigger_rows

    triggers = [
        {"event": "created"},
        {"event": "priority", "condition": eq("to.priority", "urgent")},
    ]
    rule = publish(case, triggers=triggers)
    publish(case, name="Other", priority="low")
    assert trigger_rows(rule.current) == triggers
    with pytest.raises(ValidationError, match="Change at least one"):
        services.change_rule(
            actor=case.admin,
            rule=rule,
            expected_revision=1,
            name=rule.current.name,
            triggers=triggers,
            conditions=EVERY,
            priority=Priority.HIGH,
            reason=JUSTIFICATION,
        )
    moved = services.move_rule(
        actor=case.admin,
        rule=rule,
        expected_revision=1,
        position=2,
        expected_order=services.ordering_key(Rule.objects.all()),
        reason=JUSTIFICATION,
    )
    assert moved.current.triggers == triggers
    for previous, matched in (("normal", True), ("urgent", False)):
        decision = engine.try_rules(
            actor=case.admin,
            event=Event.PRIORITY,
            facts=sample_facts(
                {"from.priority": previous, "to.priority": "urgent"},
                load_catalog(changes=True),
            ),
        )
        (step,) = decision.steps
        assert (step.event, step.matched) == (Event.PRIORITY, matched)
    assert not RuleRun.objects.exists()
    retired = services.retire_rule(
        actor=case.admin, rule=moved, expected_revision=2, reason=JUSTIFICATION
    )
    assert retired.current.triggers == triggers
    assert set(retired.revisions.values_list("event", flat=True)) == {Event.CREATED}
    assert not intake(case).rule_runs.filter(rule=retired).exists()


def test_run_can_only_name_a_subscribed_event(case):
    rule = publish(case, triggers=[{"event": "created"}, {"event": "client_reply"}])
    ticket = intake(case)
    with pytest.raises(DatabaseError, match="must name the revision"), transaction.atomic():
        RuleRun.objects.create(
            rule=rule,
            revision=rule.current,
            request=ticket,
            actor=case.admin,
            event=Event.STATUS,
            outcome=Outcome.UNMATCHED,
            matched=False,
        )


@pytest.mark.parametrize(
    "triggers",
    [
        [],
        "created",
        [{"event": "created"}] * 21,
        [{"event": "created"}, {"event": "created", "timer": {}}],
        [{"event": "priority", "condition": eq("to.priority", "unknown")}],
        [{"event": "priority", "condition": eq("to.status", "open")}],
        [{"event": "created", "condition": eq("to.priority", "high")}],
        [{"event": "priority", "condition": eq("priority", "urgent")}],
        [{"event": "priority", "condition": {"all": []}}],
        [{"event": "created"}, {"event": "target"}],
        [{"event": "created"}, {"event": "unknown"}],
        [{"event": "created"}, {"event": "client_reply", "extra": "ignored"}],
    ],
)
def test_invalid_triggers_cannot_publish_partial_rules(case, triggers):
    with pytest.raises(ValidationError):
        publish(case, triggers=triggers)
    assert not Rule.objects.exists()


def test_secondary_creation_trigger_cannot_bypass_intake_note_guard(case):
    with pytest.raises(ValidationError):
        publish(
            case,
            triggers=[{"event": "client_reply"}, {"event": "created"}],
            note="Do not include at intake.",
        )


@pytest.mark.parametrize(
    ("placement", "attributes", "error"),
    [
        (False, {"triggers": [{"event": "status"}]}, "Invalid ticket rule triggers"),
        (
            False,
            {
                "event": "status",
                "triggers": [{"event": "status"}, {"event": "created"}],
                "note": "Intake note",
            },
            "routing_intake_actions",
        ),
        (
            True,
            {"triggers": [{"event": "created"}, {"event": "status"}]},
            "A placement only assigns a team",
        ),
        (True, {"notify": ["leads"]}, "A placement only assigns a team"),
    ],
)
def test_database_rejects_inconsistent_or_unsafe_trigger_history(
    case, placement, attributes, error
):
    with pytest.raises(DatabaseError, match=error), transaction.atomic():
        RuleRevision.objects.create(
            rule=Rule.objects.create(position=1, placement=placement),
            actor=case.admin,
            name="Inconsistent revision",
            reason=JUSTIFICATION,
            number=1,
            position=1,
            operation="created",
            team=case.team,
            conditions=EVERY,
            stop=True,
            **{"event": "created", **attributes},
        )


@pytest.mark.django_db(transaction=True)
def test_trigger_migration_preserves_prior_runs_and_protects_new_history(case):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    rule = publish(case)
    ticket = intake(case)
    run = ticket.rule_runs.get()
    previous = [("routing", "0004_approval_event")]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(previous)
        MigrationExecutor(connection).migrate(latest)
        rule.refresh_from_db()
        assert rule.current.triggers == []
        assert ticket.rule_runs.get() == run
        assert intake(case).rule_runs.get().revision == run.revision

        alternative = publish(case, triggers=[{"event": "status"}, {"event": "created"}])
        with pytest.raises(DatabaseError, match="Keep ticket rule triggers"):
            MigrationExecutor(connection).migrate(previous)
        assert intake(case).rule_runs.get(rule=alternative).event == Event.CREATED
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_mixed_rule_intake_trial_uses_the_same_starting_team_and_status_as_live(case):
    publish(
        case,
        triggers=[{"event": "status"}, {"event": "created"}],
        conditions={"all": [eq("status", "open"), eq("team", str(case.fallback.pk))]},
        team=case.team,
    )
    preview = trial(case)
    assert preview.steps[0].matched and preview.team == case.team
    assert not RuleRun.objects.exists()
    assert intake(case).team == preview.team
