"""Quality work follows each register's assignments, dates and state transitions."""

# ruff: noqa: F811 - shared fixtures
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import LabModule
from due import quality
from due.sources import combine, filter_choices, scope_for
from internal_audits import services as audits
from internal_audits.tests.conftest import (  # noqa: F401
    admin,
    agent,
    aud,
    go,
    make_audit,
    make_user,
    manager,
    modules_on,
    plan_args,
    planned_audit,
    quick_password_hasher,
    running,
    sup,
    team,
    tech,
)
from internal_audits.tests.test_pages import record
from labeval import history
from labeval.tests.history_setup import args, released
from labeval.tests.test_history import retire, sign
from nonconformance import indicators, services
from nonconformance.indicator_models import Direction, Measure
from nonconformance.models import CorrectiveAction
from nonconformance.tests.conftest import lead, lead2, module_on  # noqa: F401
from nonconformance.tests.test_capa_services import (
    add,
    check,
    finish,
    make_nc,
    to_effectiveness,
)
from nonconformance.tests.test_capa_verification import (  # noqa: F401
    ask,
    ctx,
    decide,
    helper,
    to_implementing_with,
)
from region_access.models import RegionPolicy
from teams.models import TeamMembership

pytestmark = pytest.mark.django_db


def rows(user, *, overdue=False, **options):
    scope = scope_for(user, **options)
    selected = tuple(quality.sources(scope))
    return list(combine(scope, selected, overdue=overdue)) if selected else []


def test_corrective_action_assignment_membership_and_lab_midnight(ctx, team, settings):
    settings.TIME_ZONE = "America/New_York"
    nc = make_nc(ctx)
    action = CorrectiveAction.objects.create(
        nonconformance=nc,
        assignee=ctx.tech,
        description="Check the list.",
        due_on=date(2026, 12, 10),
        created_by=ctx.lead,
    )
    midnight = datetime(2026, 12, 11, 5, tzinfo=UTC)
    with timezone.override("Asia/Tokyo"):
        [item] = rows(ctx.tech, now=midnight - timedelta(seconds=1))
        assert item["kind"] == "corrective-action" and item["number"] == nc.number
        assert not item["late"]
        assert rows(ctx.tech, now=midnight, overdue=True)
    assert not rows(ctx.agent)  # Owns the record, not the action.
    membership = TeamMembership.objects.create(user=ctx.tech, team=team)
    assert rows(ctx.admin, team=team)
    membership.delete()
    assert not rows(ctx.admin, team=team)
    assert rows(ctx.admin, supervising=True)
    services.finish_action(
        actor=ctx.tech,
        nc=nc,
        expected_revision=nc.revision,
        action=action,
        done=True,
        note="Checked against the latest list.",
    )
    assert not rows(ctx.tech)


def test_capa_action_awaits_approval_and_follows_extension(ctx, team):
    ctx.action = add(ctx, owner=ctx.lead)
    after_due = timezone.now() + timedelta(days=9)
    [planned] = rows(ctx.lead, now=after_due)
    assert planned["kind"] == "capa-action" and not planned["late"]
    assert not rows(ctx.lead, now=after_due, overdue=True)

    to_implementing_with(ctx)
    extension = ask(ctx, actor=ctx.lead2)
    [open_action] = rows(ctx.lead, now=after_due, overdue=True)
    assert open_action["identity"] == planned["identity"]
    assert not rows(ctx.lead2)  # Asked for the extension.
    assert not rows(ctx.agent)  # CAPA owner, no supervisor role.
    assert not rows(ctx.admin, team=team)
    [decision] = rows(ctx.admin, now=after_due, overdue=True)
    assert decision["kind"] == "capa-extension"
    assert decision["deadline"] == ctx.action.due_on
    sources = {source.key: source for source in quality.sources(scope_for(ctx.admin))}
    assert sources["capa-extension"].url(decision["identity"], decision["destination"]) == reverse(
        "nonconformance:capa-extension-decide", args=[ctx.capa.pk, extension.pk]
    )
    decide(ctx, extension, actor=ctx.admin)
    assert not rows(ctx.admin)
    [extended] = rows(ctx.lead, now=after_due)
    assert extended["deadline"] == extension.new_due_on and not extended["late"]
    finish(ctx, actor=ctx.lead)
    assert not rows(ctx.lead)


def test_effectiveness_check_available_from_is_not_a_deadline(ctx):
    capa = to_effectiveness(ctx)
    [item] = rows(ctx.agent, now=timezone.now() + timedelta(days=7))
    assert item["kind"] == "capa-check" and item["deadline"] == capa.check_from
    assert not item["late"] and not rows(ctx.lead)
    check(ctx)
    assert not rows(ctx.agent)


def test_planned_audit_uses_the_whole_window_and_responsible_team(
    planned_audit, aud, manager, tech, team, admin, sup, plan_args
):
    audit = planned_audit
    for reader in (aud, manager):
        [item] = rows(reader, now=timezone.now() + timedelta(days=1))
        assert item["kind"] == "planned-audit" and item["deadline"] == audit.planned_from
        assert not item["late"]
    assert not rows(tech)
    assert rows(admin, team=team, now=timezone.now() + timedelta(days=3), overdue=True)
    go(
        audits.update_plan,
        sup,
        audit,
        **plan_args,
        lead=sup,
        auditors=[],
        reason="Change auditors.",
    )
    assert not rows(aud)
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    assert not rows(admin, team=team)


def test_started_audit_leaves_only_open_dated_findings(running, sup, aud, manager, tech):
    audits.save_settings(
        actor=sup, expected_revision=0, action_classes="Correction", other_classes="Observation"
    )
    record(running, sup)  # No response date.
    finding = record(running, sup, respond_by=timezone.localdate() + timedelta(days=1))
    for reader in (sup, aud, manager):
        [item] = rows(reader)
        assert item["kind"] == "finding-response"
        assert item["number"] == f"{running.number}-F{finding.number}"
    assert not rows(tech)
    go(audits.withdraw_finding, sup, running, finding=finding, reason="Duplicate.")
    assert not rows(aud)


def test_software_owner_sees_next_scheduled_review(sup, tech, monkeypatch):
    monkeypatch.setattr("labeval.release.day_of", lambda moment: date(2024, 1, 31))
    system = released(sup)
    assert not rows(sup)
    history.set_interval(**args(system), review_months=1, reason="Monthly review.")
    [item] = rows(sup, overdue=True)
    assert item["kind"] == "software-review" and item["deadline"] == date(2024, 2, 29)
    assert not rows(tech)
    sign(system)
    [next_review] = rows(sup)
    assert next_review["deadline"] == history.review_due_on(system) and not next_review["late"]
    retire(system)
    assert not rows(sup)


def test_external_findings_follow_their_owner_until_withdrawal_or_completion(
    modules_on, sup, tech, team, manager
):
    from internal_audits import assessment_services as visits
    from internal_audits.models import ExternalAssessment

    today = audits.laboratory_today()
    visit = visits.create_assessment(
        actor=sup,
        kind=ExternalAssessment.Kind.INSPECTION,
        body="Example assessor",
        visited_on=today - timedelta(days=3),
    )
    TeamMembership.objects.create(team=team, user=tech)
    for change in ("complete", "withdraw"):
        visit.refresh_from_db()
        finding = visits.add_finding(
            actor=sup,
            assessment=visit,
            expected_revision=visit.revision,
            reference=f"EX-{change}",
            statement="Missing service directory revision date.",
            due_on=today - timedelta(days=1),
            owner=tech,
            plan="Add the revision date.",
            reason="Record the visit report.",
        )
        [item] = rows(tech, overdue=True)
        assert item["kind"] == "external-finding" and item["number"] == finding.number
        assert rows(sup, team=team) == rows(sup, supervising=True) == [item]
        assert not rows(manager) and not rows(sup)
        scope = scope_for(tech)
        source = next(source for source in quality.sources(scope) if source.key == item["kind"])
        assert source.url(item["identity"], item["destination"]) == (
            reverse("internal_audits:assessment-detail", args=[visit.pk]) + f"#finding-{finding.pk}"
        )
        LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
        assert not rows(tech)
        LabModule.objects.filter(key="internal_audits").update(is_enabled=True)
        visit.refresh_from_db()
        args = dict(actor=sup, assessment=visit, expected_revision=visit.revision, finding=finding)
        if change == "complete":
            visits.complete_finding(
                **args,
                completion_note="Checked the revised directory.",
                reason="The new copy is in use.",
            )
        else:
            visits.withdraw_finding(**args, reason="Repeated entry.")
        assert not rows(tech) and not rows(sup, supervising=True)


def test_proficiency_follows_each_signer_then_evaluation_and_the_module(
    module_on, lead, lead2, tech, team
):
    from nonconformance import proficiency, proficiency_signing

    today = timezone.localdate(timezone=timezone.get_default_timezone())
    event = proficiency.create_event(
        actor=lead,
        program="Example program",
        reference="EX-01",
        due_on=today,
        analyst=tech,
        director=lead2,
    )
    TeamMembership.objects.create(team=team, user=tech)
    [item] = rows(tech)
    assert item["number"] == event.number and item["kind"] == "proficiency-sign"
    assert not rows(lead2) and not rows(lead)
    assert not rows(tech, overdue=True)
    assert rows(lead, team=team) == rows(lead, supervising=True) == [item]
    assert rows(tech, overdue=True, now=timezone.now() + timedelta(days=1))[0]["late"]
    for actor, attest in (
        (tech, proficiency_signing.sign_analyst),
        (lead2, proficiency_signing.sign_director),
    ):
        event = attest(
            actor=actor,
            event=event,
            expected_revision=event.revision,
            shown_digest=proficiency_signing.preview(event, actor)["digest"],
            proof=None,
        )
        assert not rows(tech) and not rows(lead, team=team)
        if actor == tech:
            assert rows(lead2) == [item]
    [evaluation] = rows(lead)
    assert evaluation["kind"] == "proficiency-evaluate"
    assert evaluation["number"] == event.number
    assert rows(lead, supervising=True) == [evaluation]
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    assert not rows(lead)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=True)
    proficiency.evaluate(
        actor=lead,
        event=event,
        expected_revision=event.revision,
        score="A",
        acceptable=True,
        evaluation="Accepted the supplied report.",
    )
    assert not rows(lead) and not rows(lead, supervising=True)


def test_indicator_review_selects_the_first_gap_with_current_access(
    modules_on, sup, admin, tech, team, settings
):
    settings.TIME_ZONE = "America/New_York"
    indicator = indicators.create_indicator(
        actor=admin,
        owner=sup,
        name="Response target",
        definition="First responses that met the target.",
        measure=Measure.RESPONSES,
        starts_on=date(2023, 11, 1),
        review_months=3,
        direction=Direction.MINIMUM,
        target=Decimal("95"),
    )
    TeamMembership.objects.create(team=team, user=sup)
    january = datetime(2024, 2, 1, 3, tzinfo=UTC)
    february = datetime(2024, 2, 1, 5, tzinfo=UTC)
    august = datetime(2024, 8, 12, tzinfo=UTC)
    assert not rows(sup, now=january)
    [first] = rows(sup, now=february)
    assert first["kind"] == "indicator-review"
    assert first["kind"] in filter_choices(scope_for(sup, now=february))
    assert first["number"] == indicator.number
    assert first["deadline"] == date(2024, 2, 29)
    assert not first["late"]
    assert not rows(admin, now=august)
    assert not rows(tech, now=august)
    [overdue] = rows(admin, now=august, supervising=True, overdue=True)
    assert rows(admin, team=team, now=august) == [overdue]
    assert overdue["late"]
    work = next(s for s in quality.sources(scope_for(sup, now=august)) if s.key == first["kind"])
    assert work.url(first["identity"], first["destination"]) == (
        reverse("nonconformance:indicator-detail", args=[indicator.pk]) + "?period=2023-11"
    )

    def review(month):
        indicator.refresh_from_db()
        indicators.record_review(
            actor=sup,
            indicator=indicator,
            expected_revision=indicator.revision,
            period_start=month,
            action="Discuss the response queue at the next meeting.",
        )

    review(date(2024, 5, 1))
    assert rows(sup, now=august) == [overdue]
    review(indicator.starts_on)
    [middle] = rows(sup, now=august)
    assert middle["deadline"] == date(2024, 5, 31)
    assert middle["destination"] == "2024-02-01"
    review(date(2024, 2, 1))
    assert not rows(sup, now=august)
    november = datetime(2024, 11, 2, tzinfo=UTC)
    [next_review] = rows(sup, now=november)
    assert next_review["deadline"] == date(2024, 11, 30)
    RegionPolicy.objects.update_or_create(pk=1, defaults={"is_enabled": True})
    assert not rows(sup, now=november)
    assert not rows(admin, now=november, supervising=True)
    assert first["kind"] not in filter_choices(scope_for(sup, now=november))
    assert first["kind"] not in filter_choices(scope_for(admin, now=november, supervising=True))


def test_indicator_retirement_truncates_the_last_period_and_stops_future_reminders(
    modules_on, sup, settings
):
    from desk.story import happened_at

    settings.TIME_ZONE = "America/New_York"
    with happened_at(datetime(2025, 2, 1, 3, tzinfo=UTC)), timezone.override("Asia/Tokyo"):
        indicator = indicators.create_indicator(
            actor=sup,
            owner=sup,
            name="Dispatch checks",
            definition="Count from dispatch.",
            measure=Measure.MANUAL,
            unit="checks",
            starts_on=date(2024, 12, 1),
            review_months=6,
            direction=Direction.MINIMUM,
            target=Decimal("6"),
        )
        indicator = indicators.retire_indicator(
            actor=sup,
            indicator=indicator,
            expected_revision=indicator.revision,
            reason="Replaced by a new service agreement.",
        )
        assert not rows(sup)

    now = datetime(2025, 2, 5, tzinfo=UTC)
    [last] = rows(sup, now=now)
    assert last["deadline"] == date(2025, 2, 28)
    indicators.record_review(
        actor=sup,
        indicator=indicator,
        expected_revision=indicator.revision,
        period_start=indicator.starts_on,
        action="No further action after retirement.",
    )
    assert not rows(sup, now=datetime(2026, 1, 1, tzinfo=UTC))
