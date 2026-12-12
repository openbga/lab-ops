"""Internal audit services: who plans, the plan's rules, statements, the checklist, findings, the
signed report and what it fixes (services and database triggers), the acknowledgement, follow-up
by nonconformance and CAPA, closing, and the audit events. Synthetic data only."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, InternalError, transaction
from django.http import Http404
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import AUDIT_CAPABILITY
from core.models import AuditEvent, LabModule, SignOff
from core.modules import ModuleOff
from internal_audits import services
from internal_audits.models import (
    Audit,
    AuditAuditor,
    AuditSettings,
    AuditStatus,
    ChecklistQuestion,
    Finding,
    FindingLink,
)
from internal_audits.tests.conftest import fresh, go, grant_audit, prepare_and_sign, today, tomorrow
from nonconformance import services as nc_services
from nonconformance.models import Capa
from nonconformance.signing import SIGNED_CHANGED
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db


def refused(exc, fn, *args, **kwargs):
    with pytest.raises(exc) as info:
        fn(*args, **kwargs)
    return info.value


def fields_of(error):
    return set(error.message_dict)


def events(audit, action=None):
    rows = AuditEvent.objects.filter(object_type="internal_audits.audit", object_id=str(audit.pk))
    return rows.filter(action=action) if action else rows


def plan_with(args, **changes):
    return {**args, **changes}


@pytest.fixture
def classes(modules_on, sup):
    return services.save_settings(
        actor=sup,
        expected_revision=0,
        action_classes="Major nonconformity",
        other_classes="Observation",
    )


@pytest.fixture
def planned(make_audit, aud):
    """Planned audit: lead sup, other auditor aud, manager 'manager'."""
    return make_audit(auditors=[aud])


def start_audit(audit, *people):
    """Every person states, then the lead (first person) starts it."""
    for person in people:
        go(
            services.state_independence,
            person,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
    return go(services.start, people[0], audit, reason="The audit team is ready to begin.")


@pytest.fixture
def running(planned, sup, aud):
    return start_audit(planned, sup, aud)


@pytest.fixture
def question(running, sup):
    return go(
        services.add_questions,
        sup,
        running,
        questions="Is every sample labelled?",
        reason="Cover the planned checks.",
    )[0]


def answer_all(audit, actor, answer="conforming"):
    for q in services.live_questions(audit):
        go(
            services.answer_question,
            actor,
            audit,
            question=q,
            answer=answer,
            note="",
            reason="Record the outcome of the inspection.",
        )


@pytest.fixture
def report_ready(running, sup, aud, question, classes):
    """In progress, every question answered, one needs-action finding and one other."""
    go(
        services.answer_question,
        sup,
        running,
        question=question,
        answer="finding",
        note="Seen.",
        reason="Record the outcome of the inspection.",
    )
    go(
        services.record_finding,
        aud,
        running,
        statement="Two tubes unlabelled.",
        finding_class="Major nonconformity",
        requirement="SOP-TEST-001 4.2",
        evidence="Tubes T-1 and T-2.",
        respond_by=tomorrow(),
        question=question,
        reason="Document the inspection evidence.",
    )
    go(
        services.record_finding,
        aud,
        running,
        statement="Pen colour varies.",
        finding_class="Observation",
        requirement="None.",
        evidence="Seen on the bench.",
        reason="Document the inspection evidence.",
    )
    return running


def sign(audit, actor, **extra):
    return prepare_and_sign(
        actor,
        audit,
        summary=extra.pop("summary", "Receiving is mostly in order."),
        **extra,
    )


@pytest.fixture
def reported(report_ready, sup):
    return sign(report_ready, sup)


def acknowledge(audit, actor):
    return go(services.acknowledge, actor, audit, reason="I have reviewed the approved report.")


# --- 1. who may plan ----------------------------------------------------------------------------


class TestWhoMayPlan:
    def test_a_supervisor_and_a_capability_holder_plan(self, make_audit, plan_args, sup, aud):
        by_sup = make_audit()
        by_holder = make_audit(creator=aud, lead=aud)
        assert by_sup.number.startswith("AUD-") and by_holder.created_by == aud
        update = {
            **plan_args,
            "title": "Renamed",
            "lead": sup,
            "auditors": [],
            "reason": "Clarify the audit scope.",
        }
        assert go(services.update_plan, aud, by_sup, **update).title == "Renamed"
        added = go(
            services.add_questions,
            aud,
            by_sup,
            questions="One?\nTwo?",
            reason="Cover the planned checks.",
        )
        assert [q.number for q in added] == [1, 2]

    def test_a_technical_account_without_the_grant_is_refused(
        self, planned, plan_args, tech, sup, make_audit
    ):
        refused(PermissionDenied, services.create_audit, actor=tech, lead=sup, **plan_args)
        refused(
            PermissionDenied,
            go,
            services.update_plan,
            tech,
            planned,
            **{**plan_args, "lead": sup, "auditors": []},
        )
        refused(PermissionDenied, go, services.add_questions, tech, planned, questions="Q?")

    def test_portal_and_roleless_accounts_are_refused(
        self, planned, plan_args, portal, no_role, sup
    ):
        for who in (portal, no_role):
            refused(PermissionDenied, services.create_audit, actor=who, lead=sup, **plan_args)
            refused(PermissionDenied, go, services.add_questions, who, planned, questions="Q?")
        assert Audit.objects.count() == 1

    def test_an_ended_grant_gives_nothing(self, modules_on, make_user, plan_args, sup):
        holder = grant_audit(make_user("ended", "technical"))
        permission = Permission.objects.get(
            content_type__app_label="accounts", codename=AUDIT_CAPABILITY
        )
        CapabilityEnd.objects.create(
            user=holder, permission=permission, ends_at=timezone.now() - timedelta(hours=1)
        )
        refused(PermissionDenied, services.create_audit, actor=holder, lead=sup, **plan_args)

    def test_a_grant_to_come_still_holds(self, modules_on, make_user, plan_args, sup):
        holder = grant_audit(make_user("ending", "technical"))
        permission = Permission.objects.get(
            content_type__app_label="accounts", codename=AUDIT_CAPABILITY
        )
        CapabilityEnd.objects.create(
            user=holder, permission=permission, ends_at=timezone.now() + timedelta(days=2)
        )
        audit = services.create_audit(actor=holder, lead=holder, auditors=[], **plan_args)
        assert audit.pk

    def test_the_audit_module_must_be_on(self, make_audit, plan_args, sup):
        LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
        refused(ModuleOff, services.create_audit, actor=sup, lead=sup, auditors=[], **plan_args)
        assert not Audit.objects.exists()


# --- 2. plan validation -------------------------------------------------------------------------


class TestPlanValidation:
    def create(self, plan_args, sup, **changes):
        args = {"lead": sup, "auditors": [], **plan_args, **changes}
        return services.create_audit(actor=sup, **args)

    def test_a_lead_is_required(self, plan_args, sup, modules_on):
        error = refused(ValidationError, self.create, plan_args, sup, lead=None)
        assert fields_of(error) == {"lead"}

    def test_the_manager_cannot_be_the_lead_or_another_auditor(
        self, plan_args, sup, aud, manager, modules_on
    ):
        grant_audit(manager)
        error = refused(ValidationError, self.create, plan_args, sup, lead=manager)
        assert "manager" in fields_of(error)
        error = refused(ValidationError, self.create, plan_args, sup, auditors=[manager])
        assert "manager" in fields_of(error)

    def test_an_auditor_must_be_a_supervisor_or_capability_holder(
        self, plan_args, sup, tech, modules_on
    ):
        error = refused(ValidationError, self.create, plan_args, sup, lead=tech)
        assert "lead" in fields_of(error)
        error = refused(ValidationError, self.create, plan_args, sup, auditors=[tech])
        assert "auditors" in fields_of(error)
        assert not Audit.objects.exists()

    def test_the_last_day_cannot_precede_the_first(self, plan_args, sup, modules_on):
        error = refused(
            ValidationError,
            self.create,
            plan_args,
            sup,
            planned_from=today(),
            planned_to=today() - timedelta(days=1),
        )
        assert "planned_to" in fields_of(error)

    def test_an_inactive_team_is_refused(self, plan_args, sup, team, modules_on):
        Team.objects.filter(pk=team.pk).update(is_active=False)
        error = refused(ValidationError, self.create, plan_args, sup)
        assert "team" in fields_of(error)

    def test_the_lead_listed_again_among_the_auditors_is_one_row(
        self, plan_args, sup, aud, modules_on
    ):
        audit = self.create(plan_args, sup, auditors=[sup, aud])
        assert services.live_auditors(audit).count() == 2
        assert services.live_auditors(audit).filter(is_lead=True).get().user == sup

    def test_an_auditor_listed_twice_is_one_row(self, plan_args, sup, aud, modules_on):
        audit = self.create(plan_args, sup, auditors=[aud, aud])
        assert services.live_auditors(audit).filter(user=aud).count() == 1

    def test_the_audit_is_planned_with_its_event(self, make_audit, sup):
        audit = make_audit()
        assert audit.status == AuditStatus.PLANNED and audit.revision == 1
        created = events(audit, "internal_audit.created").get()
        assert created.actor == sup and created.after["number"] == audit.number


# --- 3. update_plan -----------------------------------------------------------------------------


class TestUpdatePlan:
    def update(self, audit, actor, plan_args, **changes):
        args = {
            "lead": changes.pop("lead", None),
            "auditors": [],
            "reason": "Clarify the audit scope.",
            **plan_args,
        }
        args.update(changes)
        return go(services.update_plan, actor, audit, **args)

    def current(self, audit, plan_args, **changes):
        rows = list(services.live_auditors(audit))
        lead = next(r.user for r in rows if r.is_lead)
        others = [r.user for r in rows if not r.is_lead]
        return {
            **plan_args,
            "team": audit.team,
            "manager": audit.manager,
            "lead": lead,
            "auditors": others,
            "reason": "Clarify the audit scope.",
            **changes,
        }

    def test_the_reason_is_required_while_planned(self, planned, plan_args, sup):
        args = self.current(planned, plan_args, title="Renamed")
        error = refused(
            ValidationError, go, services.update_plan, sup, planned, **{**args, "reason": ""}
        )
        assert "reason" in fields_of(error)
        audit = go(services.update_plan, sup, planned, **args)
        assert audit.title == "Renamed" and audit.revision == planned.revision + 1
        assert events(audit, "internal_audit.plan_updated").get().reason == args["reason"]

    def test_a_reason_is_required_once_in_progress(self, running, plan_args, sup):
        args = self.current(running, plan_args, title="Renamed", reason="")
        error = refused(ValidationError, go, services.update_plan, sup, running, **args)
        assert "reason" in fields_of(error)
        audit = go(services.update_plan, sup, running, **{**args, "reason": "Scope clarified."})
        assert audit.title == "Renamed"
        assert events(audit, "internal_audit.plan_updated").get().reason == "Scope clarified."

    def test_a_save_without_a_change_is_refused(self, planned, plan_args, sup):
        args = self.current(planned, plan_args)
        refused(ValidationError, go, services.update_plan, sup, planned, **args)
        assert fresh(planned).revision == planned.revision

    def test_removing_an_auditor_keeps_the_row(self, planned, plan_args, sup, aud):
        args = self.current(planned, plan_args, auditors=[])
        go(services.update_plan, sup, planned, **args)
        row = AuditAuditor.objects.get(audit=planned, user=aud)
        assert row.removed_at is not None and row.removed_by == sup
        assert not services.live_auditors(planned).filter(user=aud).exists()

    def test_naming_a_removed_auditor_again_starts_without_a_statement(
        self, planned, plan_args, sup, aud
    ):
        go(
            services.state_independence,
            aud,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        go(services.update_plan, sup, planned, **self.current(planned, plan_args, auditors=[]))
        go(services.update_plan, sup, planned, **self.current(planned, plan_args, auditors=[aud]))
        live = services.live_auditors(planned).get(user=aud)
        assert live.stated_at is None
        assert AuditAuditor.objects.filter(audit=planned, user=aud).count() == 2

    def test_a_new_team_clears_every_statement_and_keeps_the_lead_flag(
        self, planned, plan_args, sup, aud
    ):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        go(
            services.state_independence,
            aud,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        other = Team.objects.create(slug="logistics", name="Logistics")
        args = self.current(planned, plan_args, team=other)
        audit = go(services.update_plan, sup, planned, **args)
        live = services.live_auditors(audit)
        assert live.count() == 2 and not live.exclude(stated_at=None).exists()
        assert live.get(is_lead=True).user == sup
        assert AuditAuditor.objects.filter(audit=audit).exclude(removed_at=None).count() == 2
        after = events(audit, "internal_audit.plan_updated").get().after
        assert sorted(after["statements_cleared_for"]) == sorted([sup.pk, aud.pk])

    def test_an_unstated_auditor_keeps_their_row_when_the_team_changes(
        self, planned, plan_args, sup, aud
    ):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        other = Team.objects.create(slug="logistics", name="Logistics")
        go(services.update_plan, sup, planned, **self.current(planned, plan_args, team=other))
        assert AuditAuditor.objects.filter(audit=planned, user=aud, removed_at=None).count() == 1
        assert AuditAuditor.objects.filter(audit=planned, user=aud).count() == 1

    def test_the_lead_can_change(self, planned, plan_args, sup, aud):
        audit = go(
            services.update_plan,
            sup,
            planned,
            **self.current(planned, plan_args, lead=aud, auditors=[sup]),
        )
        assert services.is_lead(aud, audit) and not services.is_lead(sup, audit)

    def test_a_stale_revision_is_refused(self, planned, plan_args, sup):
        args = self.current(planned, plan_args, title="Renamed")
        error = refused(
            ValidationError,
            services.update_plan,
            actor=sup,
            audit=planned,
            expected_revision=planned.revision - 1,
            **args,
        )
        assert error.messages == [services.STALE]
        error = refused(
            ValidationError,
            services.update_plan,
            actor=sup,
            audit=planned,
            expected_revision=None,
            **args,
        )
        assert error.messages == [services.STALE]

    def test_the_plan_is_frozen_once_reported(self, reported, plan_args, sup):
        args = self.current(reported, plan_args, title="Renamed", reason="Late.")
        error = refused(ValidationError, go, services.update_plan, sup, reported, **args)
        assert error.messages == [services.PLAN_FROZEN]


# --- 4. state_independence ----------------------------------------------------------------------


class TestStateIndependence:
    def test_a_named_auditor_states(self, planned, aud):
        audit = go(
            services.state_independence,
            aud,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        row = services.auditor_row(aud, audit)
        assert row.stated_at is not None and row.stated_in_team is False
        assert row.statement_reason == "" and audit.revision == planned.revision + 1
        assert events(audit, "internal_audit.auditor_stated").get().after["in_team"] is False

    def test_only_a_named_auditor_holding_the_grant(self, planned, tech, agent, manager, sup2):
        for who in (tech, agent, manager, sup2):
            refused(PermissionDenied, go, services.state_independence, who, planned)

    def test_an_auditor_who_lost_the_grant_cannot_state(self, planned, aud):
        aud.user_permissions.clear()
        refused(PermissionDenied, go, services.state_independence, aud, planned)

    def test_a_removed_auditor_cannot_state(self, planned, plan_args, sup, aud):
        args = {**plan_args, "lead": sup, "auditors": []}
        go(services.update_plan, sup, planned, reason="The team changed.", **args)
        refused(PermissionDenied, go, services.state_independence, aud, planned)

    def test_a_member_of_the_team_gives_a_reason(self, planned, aud, team):
        TeamMembership.objects.create(team=team, user=aud)
        error = refused(ValidationError, go, services.state_independence, aud, planned)
        assert "reason" in fields_of(error)
        audit = go(services.state_independence, aud, planned, reason="No other auditor.")
        row = services.auditor_row(aud, audit)
        assert row.stated_in_team is True and row.statement_reason == "No other auditor."
        assert events(audit, "internal_audit.auditor_stated").get().reason == "No other auditor."

    def test_a_non_members_reason_only_appears_in_history(self, planned, aud):
        audit = go(
            services.state_independence, aud, planned, reason="My work falls outside the audit."
        )
        row = services.auditor_row(aud, audit)
        assert row.stated_in_team is False and row.statement_reason == ""
        assert (
            events(audit, "internal_audit.auditor_stated").get().reason
            == "My work falls outside the audit."
        )

    def test_stating_twice_is_refused(self, planned, aud):
        go(
            services.state_independence,
            aud,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        refused(ValidationError, go, services.state_independence, aud, planned)

    def test_not_after_the_report(self, reported, aud):
        refused(ValidationError, go, services.state_independence, aud, reported)

    def test_the_statement_can_be_made_while_in_progress(self, planned, plan_args, sup, aud):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        started = go(services.start, sup, planned, reason="The audit team is ready to begin.")
        assert started.status == AuditStatus.IN_PROGRESS
        go(
            services.state_independence,
            aud,
            started,
            reason="The work selected is outside my responsibilities.",
        )


# --- 5. start -----------------------------------------------------------------------------------


class TestStart:
    def test_the_lead_starts_a_planned_audit(self, planned, sup):
        audit = go(services.start, sup, planned, reason="The audit team is ready to begin.")
        assert audit.status == AuditStatus.IN_PROGRESS
        assert audit.started_by == sup and audit.started_at is not None
        event = events(audit, "internal_audit.started").get()
        assert event.before == {"status": "planned"} and event.after == {"status": "in_progress"}

    def test_only_the_lead(self, planned, aud, sup2, tech, manager):
        for who in (aud, sup2, tech, manager):
            refused(PermissionDenied, go, services.start, who, planned)
        assert fresh(planned).status == AuditStatus.PLANNED

    def test_a_lead_without_the_grant_is_refused(self, planned, sup):
        # A supervisor is always audit staff; drop the supervisor role instead.
        sup.groups.clear()
        refused(PermissionDenied, go, services.start, sup, planned)

    def test_only_from_planned(self, running, reported, sup):
        refused(ValidationError, go, services.start, sup, running)
        refused(ValidationError, go, services.start, sup, reported)


# --- 6. questions -------------------------------------------------------------------------------


class TestQuestions:
    def test_several_lines_are_added_at_once_and_numbered_after_the_last(self, planned, sup):
        first = go(
            services.add_questions,
            sup,
            planned,
            questions="A?\n\n  B?  \nC?",
            reference="4.2",
            reason="Cover the planned checks.",
        )
        assert [(q.number, q.text, q.reference) for q in first] == [
            (1, "A?", "4.2"),
            (2, "B?", "4.2"),
            (3, "C?", "4.2"),
        ]
        go(
            services.remove_question,
            sup,
            planned,
            question=first[2],
            reason="Outside the revised scope.",
        )
        more = go(
            services.add_questions, sup, planned, questions="D?", reason="Cover the planned checks."
        )
        assert more[0].number == 4  # a removed number is not reused
        assert events(planned, "internal_audit.questions_added").count() == 2

    def test_blank_input_is_refused(self, planned, sup):
        error = refused(ValidationError, go, services.add_questions, sup, planned, questions=" \n ")
        assert "questions" in fields_of(error)

    def test_update_changes_text_and_refuses_no_change(self, planned, sup):
        (q,) = go(
            services.add_questions, sup, planned, questions="A?", reason="Cover the planned checks."
        )
        refused(ValidationError, go, services.update_question, sup, planned, question=q, text="A?")
        updated = go(
            services.update_question,
            sup,
            planned,
            question=q,
            text="A2?",
            reference="x",
            reason="Clarify the inspection criteria.",
        )
        assert updated.text == "A2?" and updated.reference == "x"
        assert events(planned, "internal_audit.question_updated").get().before["text"] == "A?"

    def test_remove_keeps_the_row(self, planned, sup):
        (q,) = go(
            services.add_questions, sup, planned, questions="A?", reason="Cover the planned checks."
        )
        go(services.remove_question, sup, planned, question=q, reason="Outside the revised scope.")
        row = fresh(q)
        assert row.removed_at is not None and row.removed_by == sup
        assert not services.live_questions(planned).exists()
        refused(Http404, go, services.remove_question, sup, planned, question=q)

    def test_a_question_a_live_finding_refers_to_cannot_be_removed(
        self, running, classes, sup, question
    ):
        finding = go(
            services.record_finding,
            sup,
            running,
            statement="Tube unlabelled.",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            question=question,
            reason="Document the inspection evidence.",
        )
        error = refused(
            ValidationError, go, services.remove_question, sup, running, question=question
        )
        assert error.messages == [services.QUESTION_CITED]
        assert fresh(question).removed_at is None
        assert not events(running, "internal_audit.question_removed").exists()
        # Edited text is still allowed while the finding stands.
        go(
            services.update_question,
            sup,
            running,
            question=question,
            text="Reworded?",
            reason="Clarify the inspection criteria.",
        )
        # Once the finding is withdrawn the question may go.
        go(services.withdraw_finding, sup, running, finding=finding, reason="Recorded in error.")
        go(
            services.remove_question,
            sup,
            running,
            question=question,
            reason="Outside the revised scope.",
        )
        assert fresh(question).removed_at is not None

    def test_a_question_cited_only_by_another_question_s_finding_can_go(
        self, running, classes, sup, question
    ):
        (other,) = go(
            services.add_questions,
            sup,
            running,
            questions="Second?",
            reason="Cover the planned checks.",
        )
        go(
            services.record_finding,
            sup,
            running,
            statement="s",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            question=question,
            reason="Document the inspection evidence.",
        )
        go(
            services.remove_question,
            sup,
            running,
            question=other,
            reason="Outside the revised scope.",
        )
        assert fresh(other).removed_at is not None

    def test_a_question_of_another_audit_is_not_found(self, planned, make_audit, sup):
        other = make_audit()
        (q,) = go(
            services.add_questions, sup, other, questions="A?", reason="Cover the planned checks."
        )
        refused(Http404, go, services.update_question, sup, planned, question=q, text="B?")

    def test_an_answered_question_no_longer_changes_or_goes(self, running, sup, question):
        go(
            services.answer_question,
            sup,
            running,
            question=question,
            answer="conforming",
            reason="Record the outcome of the inspection.",
        )
        refused(
            ValidationError,
            go,
            services.update_question,
            sup,
            running,
            question=question,
            text="Z?",
        )
        refused(ValidationError, go, services.remove_question, sup, running, question=question)

    def test_questions_can_change_while_in_progress_but_not_after_the_report(self, running, sup):
        go(
            services.add_questions,
            sup,
            running,
            questions="Late?",
            reason="Cover the planned checks.",
        )

    def test_not_after_the_report(self, reported, sup):
        error = refused(ValidationError, go, services.add_questions, sup, reported, questions="Q?")
        assert error.messages == [services.PLAN_FROZEN]
        q = services.live_questions(reported).first()
        refused(ValidationError, go, services.remove_question, sup, reported, question=q)
        refused(ValidationError, go, services.update_question, sup, reported, question=q, text="Z?")

    def test_the_limit_is_two_hundred_live_questions(self, planned, sup):
        go(
            services.add_questions,
            sup,
            planned,
            questions="\n".join(f"Q{i}?" for i in range(200)),
            reason="Cover the planned checks.",
        )
        error = refused(
            ValidationError, go, services.add_questions, sup, planned, questions="One more?"
        )
        assert "questions" in fields_of(error)
        assert services.live_questions(planned).count() == 200

    def test_a_removed_question_makes_room(self, planned, sup):
        added = go(
            services.add_questions,
            sup,
            planned,
            questions="\n".join(f"Q{i}?" for i in range(200)),
            reason="Cover the planned checks.",
        )
        go(
            services.remove_question,
            sup,
            planned,
            question=added[0],
            reason="Outside the revised scope.",
        )
        more = go(
            services.add_questions,
            sup,
            planned,
            questions="One more?",
            reason="Cover the planned checks.",
        )
        assert more[0].number == 201


# --- 7. answers ---------------------------------------------------------------------------------


class TestAnswers:
    def answer(self, audit, actor, question, answer, note=""):
        return go(
            services.answer_question,
            actor,
            audit,
            question=question,
            answer=answer,
            note=note,
            reason="Record the outcome of the inspection.",
        )

    def test_a_stated_auditor_answers_while_in_progress(self, running, question, aud):
        answered = self.answer(running, aud, question, "conforming")
        assert answered.answer == "conforming" and answered.answered_by == aud
        assert events(running, "internal_audit.question_answered").count() == 1

    @pytest.mark.parametrize("answer", ["finding", "observation", "not_examined"])
    def test_a_note_is_required_for_all_but_conforming(self, running, question, sup, answer):
        error = refused(ValidationError, self.answer, running, sup, question, answer)
        assert "note" in fields_of(error)
        assert self.answer(running, sup, question, answer, "Because.").note == "Because."

    def test_an_unknown_answer_is_refused(self, running, question, sup):
        error = refused(ValidationError, self.answer, running, sup, question, "maybe")
        assert "answer" in fields_of(error)

    def test_answering_again_replaces_and_a_no_change_is_refused(self, running, question, sup):
        self.answer(running, sup, question, "observation", "Odd.")
        refused(ValidationError, self.answer, running, sup, question, "observation", "Odd.")
        again = self.answer(running, sup, question, "conforming")
        assert again.answer == "conforming" and again.note == ""
        last = events(running, "internal_audit.question_answered").order_by("occurred_at").last()
        assert last.before["answer"] == "observation" and last.after["answer"] == "conforming"

    def test_not_while_planned(self, planned, sup):
        (q,) = go(
            services.add_questions, sup, planned, questions="A?", reason="Cover the planned checks."
        )
        error = refused(ValidationError, self.answer, planned, sup, q, "conforming")
        assert error.messages == [services.NOT_IN_PROGRESS]

    def test_not_after_the_report(self, reported, sup):
        q = services.live_questions(reported).first()
        error = refused(ValidationError, self.answer, reported, sup, q, "observation", "Late.")
        assert error.messages == [services.PLAN_FROZEN]

    def test_only_a_named_auditor(self, running, question, sup2, tech, manager):
        for who in (sup2, tech, manager):
            refused(PermissionDenied, self.answer, running, who, question, "conforming")

    def test_an_auditor_who_has_not_stated_is_refused(self, planned, sup, aud):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        started = go(services.start, sup, planned, reason="The audit team is ready to begin.")
        (q,) = go(
            services.add_questions, sup, started, questions="A?", reason="Cover the planned checks."
        )
        error = refused(ValidationError, self.answer, started, aud, q, "conforming")
        assert error.messages == [services.NOT_STATED]


# --- 8. findings --------------------------------------------------------------------------------


class TestFindings:
    def record(self, audit, actor, **changes):
        values = {
            "statement": "Tube unlabelled.",
            "finding_class": "Observation",
            "requirement": "SOP-TEST-001 4.2",
            "evidence": "Tube T-1.",
            **changes,
        }
        return go(
            services.record_finding,
            actor,
            audit,
            **values,
            reason="Document the inspection evidence.",
        )

    def test_a_stated_auditor_records_numbered_per_audit(
        self, running, classes, aud, sup, make_audit
    ):
        first = self.record(running, aud)
        second = self.record(running, sup)
        assert (first.number, second.number) == (1, 2)
        assert first.finding_class == "Observation" and first.needs_action is False
        other = make_audit()
        go(
            services.state_independence,
            sup,
            other,
            reason="The work selected is outside my responsibilities.",
        )
        other = go(services.start, sup, other, reason="The audit team is ready to begin.")
        assert self.record(other, sup).number == 1
        assert events(running, "internal_audit.finding_recorded").count() == 2

    def test_the_class_must_be_on_the_list(self, running, classes, sup):
        error = refused(ValidationError, self.record, running, sup, finding_class="Invented")
        assert "finding_class" in fields_of(error)

    def test_with_no_classes_nothing_can_be_recorded(self, running, sup):
        error = refused(ValidationError, self.record, running, sup)
        assert "finding_class" in fields_of(error)

    def test_a_class_that_needs_action_requires_a_response_date(self, running, classes, sup):
        error = refused(
            ValidationError, self.record, running, sup, finding_class="Major nonconformity"
        )
        assert "respond_by" in fields_of(error)
        found = self.record(
            running, sup, finding_class="Major nonconformity", respond_by=tomorrow()
        )
        assert found.needs_action is True

    def test_a_response_date_in_the_past_is_refused_and_today_is_not(self, running, classes, sup):
        error = refused(
            ValidationError,
            self.record,
            running,
            sup,
            finding_class="Major nonconformity",
            respond_by=today() - timedelta(days=1),
        )
        assert "respond_by" in fields_of(error)
        self.record(running, sup, finding_class="Major nonconformity", respond_by=today())

    def test_the_question_must_be_a_live_question_of_this_audit(
        self, running, classes, sup, question, make_audit
    ):
        other = make_audit()
        (foreign,) = go(
            services.add_questions,
            sup,
            other,
            questions="Else?",
            reason="Cover the planned checks.",
        )
        error = refused(ValidationError, self.record, running, sup, question=foreign)
        assert "question" in fields_of(error)
        go(
            services.remove_question,
            sup,
            running,
            question=question,
            reason="Outside the revised scope.",
        )
        error = refused(ValidationError, self.record, running, sup, question=question)
        assert "question" in fields_of(error)

    def test_a_finding_links_its_question(self, running, classes, sup, question):
        assert self.record(running, sup, question=question).question == question

    def test_only_a_named_auditor_records(self, running, classes, sup2, tech):
        for who in (sup2, tech):
            refused(PermissionDenied, self.record, running, who)

    def test_not_while_planned(self, make_audit, classes, sup):
        audit = make_audit()
        error = refused(ValidationError, self.record, audit, sup)
        assert error.messages == [services.NOT_IN_PROGRESS]

    def test_an_unstated_auditor_is_refused(self, planned, classes, sup, aud):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        started = go(services.start, sup, planned, reason="The audit team is ready to begin.")
        error = refused(ValidationError, self.record, started, aud)
        assert error.messages == [services.NOT_STATED]

    def test_update_changes_and_refuses_no_change(self, running, classes, sup):
        finding = self.record(running, sup)
        values = dict(
            finding=finding,
            statement=finding.statement,
            finding_class="Observation",
            requirement=finding.requirement,
            evidence=finding.evidence,
        )
        refused(ValidationError, go, services.update_finding, sup, running, **values)
        updated = go(
            services.update_finding,
            sup,
            running,
            **{**values, "evidence": "Tubes T-1 and T-9."},
            reason="Clarify the evidence collected.",
        )
        assert updated.evidence == "Tubes T-1 and T-9."
        assert events(running, "internal_audit.finding_updated").get().before["evidence"] == (
            "Tube T-1."
        )

    def test_an_unchanged_past_date_is_kept_on_update(self, running, classes, sup):
        finding = self.record(running, sup, finding_class="Major nonconformity", respond_by=today())
        Finding.objects.filter(pk=finding.pk).update(respond_by=today() - timedelta(days=3))
        values = dict(
            finding=finding,
            statement="Changed statement.",
            finding_class="Major nonconformity",
            requirement=finding.requirement,
            evidence=finding.evidence,
        )
        updated = go(
            services.update_finding,
            sup,
            running,
            respond_by=today() - timedelta(days=3),
            **values,
            reason="Clarify the evidence collected.",
        )
        assert updated.statement == "Changed statement."
        error = refused(
            ValidationError,
            go,
            services.update_finding,
            sup,
            running,
            respond_by=today() - timedelta(days=2),
            **values,
        )
        assert "respond_by" in fields_of(error)

    def test_a_finding_keeps_its_class_when_the_list_changes(self, running, classes, sup):
        finding = self.record(
            running, sup, finding_class="Major nonconformity", respond_by=tomorrow()
        )
        services.save_settings(
            actor=sup,
            expected_revision=AuditSettings.objects.get().revision,
            action_classes="Critical",
            other_classes="Observation",
            reason="Apply the revised classification list.",
        )
        updated = go(
            services.update_finding,
            sup,
            running,
            finding=finding,
            statement="Longer statement.",
            finding_class="Major nonconformity",
            requirement=finding.requirement,
            evidence=finding.evidence,
            respond_by=finding.respond_by,
            reason="Clarify the evidence collected.",
        )
        assert updated.finding_class == "Major nonconformity" and updated.needs_action

    def test_withdraw_requires_a_reason_and_keeps_the_row(self, running, classes, sup):
        finding = self.record(running, sup)
        error = refused(
            ValidationError, go, services.withdraw_finding, sup, running, finding=finding, reason=""
        )
        assert "reason" in fields_of(error)
        withdrawn = go(
            services.withdraw_finding, sup, running, finding=finding, reason="Recorded in error."
        )
        assert withdrawn.withdrawn_at is not None and withdrawn.withdrawal_reason
        refused(
            ValidationError,
            go,
            services.withdraw_finding,
            sup,
            running,
            finding=finding,
            reason="x",
        )
        assert events(running, "internal_audit.finding_withdrawn").get().reason == (
            "Recorded in error."
        )
        # Numbering goes on after a withdrawn finding.
        assert self.record(running, sup).number == 2

    def test_a_withdrawn_finding_cannot_be_updated(self, running, classes, sup):
        finding = self.record(running, sup)
        go(services.withdraw_finding, sup, running, finding=finding, reason="Error.")
        refused(
            ValidationError,
            go,
            services.update_finding,
            sup,
            running,
            finding=finding,
            statement="New.",
            finding_class="Observation",
            requirement="r",
            evidence="e",
        )

    def test_not_after_the_report(self, reported, sup):
        finding = Finding.objects.filter(audit=reported).first()
        error = refused(
            ValidationError,
            go,
            services.withdraw_finding,
            sup,
            reported,
            finding=finding,
            reason="x",
        )
        assert error.messages == [services.PLAN_FROZEN]
        refused(ValidationError, self.record, reported, sup)

    def test_the_classes_are_kept_by_supervisors_only(self, classes, aud, tech):
        for who in (aud, tech):
            refused(
                PermissionDenied,
                services.save_settings,
                actor=who,
                expected_revision=1,
                action_classes="X",
                other_classes="",
            )

    def test_the_classes_reject_stale_duplicates_and_no_change(self, classes, sup):
        def save(revision, action, other):
            return services.save_settings(
                actor=sup,
                expected_revision=revision,
                action_classes=action,
                other_classes=other,
                reason="Apply the revised classification list.",
            )

        error = refused(ValidationError, save, 0, "A", "")
        assert error.messages == [services.SETTINGS_STALE]
        refused(ValidationError, save, 1, "Major nonconformity", "Observation")
        error = refused(ValidationError, save, 1, "A", "a")
        assert "other_classes" in fields_of(error)
        error = refused(ValidationError, save, 1, "A\nA", "")
        assert "action_classes" in fields_of(error)
        assert AuditEvent.objects.filter(action="internal_audit.classes_saved").count() == 1


# --- 9. the signed report -----------------------------------------------------------------------


class TestReport:
    def test_a_supervisor_signs_once_everything_is_in(self, report_ready, sup, sup2):
        audit = sign(report_ready, sup, signer=sup2, password_hash=sup2.password)
        assert audit.status == AuditStatus.REPORTED and audit.is_reported
        assert audit.summary == "Receiving is mostly in order."
        sign_off = SignOff.objects.get(pk=audit.report_sign_off_id)
        assert sign_off.meaning == "approved"
        assert sign_off.record_type == "internal_audits.audit" and sign_off.record_id == audit.pk
        assert sign_off.signed_by == sup2
        event = events(audit, "internal_audit.report_signed").get()
        assert event.after["sign_off"] == sign_off.pk and event.before == {"status": "in_progress"}

    def test_only_the_lead_prepares(self, report_ready, aud, sup2, manager):
        for who in (aud, sup2, manager):
            refused(PermissionDenied, sign, report_ready, who)

    def test_not_until_every_auditor_has_stated(self, planned, sup, aud):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        started = go(services.start, sup, planned, reason="The audit team is ready to begin.")
        error = refused(ValidationError, sign, started, sup)
        assert "statement" in error.messages[0]

    def test_not_until_every_question_is_answered(self, running, question, sup):
        error = refused(ValidationError, sign, running, sup)
        assert "Answer every question" in error.messages[0]
        answer_all(running, sup)
        assert sign(running, sup).status == AuditStatus.REPORTED

    def test_a_removed_question_does_not_block(self, running, question, sup):
        go(
            services.remove_question,
            sup,
            running,
            question=question,
            reason="Outside the revised scope.",
        )
        assert sign(running, sup).is_reported

    def test_not_while_planned(self, planned, sup):
        error = refused(ValidationError, sign, planned, sup)
        assert error.messages == [services.NOT_IN_PROGRESS]

    def test_a_summary_is_required(self, report_ready, sup):
        error = refused(ValidationError, sign, report_ready, sup, summary="  ")
        assert "summary" in fields_of(error)

    def test_a_password_that_changed_is_refused(self, report_ready, sup):
        error = refused(ValidationError, sign, report_ready, sup, password_hash="not-the-hash")
        assert "confirm_password" in fields_of(error)
        assert fresh(report_ready).status == AuditStatus.IN_PROGRESS
        assert not SignOff.objects.exists()

    def test_a_digest_that_differs_is_refused(self, report_ready, sup):
        error = refused(ValidationError, sign, report_ready, sup, shown_digest="0" * 64)
        assert error.messages == [SIGNED_CHANGED]
        assert not SignOff.objects.exists()

    def test_the_digest_of_the_facts_shown_signs(self, report_ready, sup, sup2):
        from nonconformance.signing import facts_digest

        prepared = go(
            services.prepare_report,
            sup,
            report_ready,
            summary="Ready.",
            reason="The team has completed its review.",
        )
        facts = services.prepared_facts(prepared, sup2)
        audit = go(
            services.sign_report,
            sup2,
            prepared,
            shown_digest=facts_digest(facts, sup2),
            reason="The findings support the report.",
        )
        assert audit.is_reported

    def test_a_name_changed_since_the_page_was_drawn_is_refused(self, report_ready, sup, sup2, aud):
        from nonconformance.signing import facts_digest

        prepared = go(
            services.prepare_report,
            sup,
            report_ready,
            summary="Ready.",
            reason="The team has completed its review.",
        )
        shown = facts_digest(services.prepared_facts(prepared, sup2), sup2)
        aud.first_name = "Renamed"
        aud.save()
        error = refused(
            ValidationError, go, services.sign_report, sup2, prepared, shown_digest=shown
        )
        assert error.messages == [SIGNED_CHANGED]

    def test_withdrawn_findings_are_listed_apart_in_the_facts(self, report_ready, sup, aud):
        finding = Finding.objects.get(audit=report_ready, number=2)
        go(services.withdraw_finding, aud, report_ready, finding=finding, reason="Duplicate.")
        facts = services.report_facts(fresh(report_ready))
        assert [f["code"] for f in facts["findings"]] == [f"{report_ready.number}-F1"]
        assert [f["code"] for f in facts["withdrawn"]] == [f"{report_ready.number}-F2"]

    def test_after_the_report_services_refuse_every_change(self, reported, sup, aud, plan_args):
        question = services.live_questions(reported).first()
        finding = Finding.objects.get(audit=reported, number=1)
        refused(ValidationError, sign, reported, sup)
        refused(ValidationError, go, services.add_questions, sup, reported, questions="Late?")
        refused(
            ValidationError,
            go,
            services.answer_question,
            sup,
            reported,
            question=question,
            answer="observation",
            note="Late.",
        )
        refused(
            ValidationError,
            go,
            services.update_finding,
            aud,
            reported,
            finding=finding,
            statement="Edited.",
            finding_class="Observation",
            requirement="r",
            evidence="e",
        )
        args = {**plan_args, "lead": sup, "auditors": [aud], "title": "Renamed", "reason": "x"}
        refused(ValidationError, go, services.update_plan, sup, reported, **args)

    @pytest.mark.parametrize(
        ("model", "field", "value"),
        [
            (Finding, "statement", "Edited."),
            (ChecklistQuestion, "text", "Edited?"),
            (AuditAuditor, "is_lead", False),
            (Audit, "title", "Renamed"),
        ],
    )
    def test_the_database_refuses_changes_to_a_reported_audit(self, reported, model, field, value):
        rows = model.objects.filter(audit=reported) if model is not Audit else model.objects.all()
        with pytest.raises((InternalError, DatabaseError)):
            with transaction.atomic():
                rows.filter(pk=rows.first().pk).update(**{field: value})

    @pytest.mark.parametrize("model", [Audit, AuditAuditor, ChecklistQuestion, Finding])
    def test_the_database_refuses_to_delete_any_audit_row(self, reported, model):
        with pytest.raises((InternalError, DatabaseError)):
            with transaction.atomic():
                model.objects.filter(pk=model.objects.first().pk)._raw_delete(model.objects.db)

    def test_the_database_refuses_to_delete_or_rewrite_a_link(self, reported, sup, nc):
        finding = Finding.objects.get(audit=reported, number=1)
        link = go(
            services.link_record,
            sup,
            reported,
            finding=finding,
            number=nc.number,
            reason="Track follow-up work.",
        )
        with pytest.raises((InternalError, DatabaseError)):
            with transaction.atomic():
                FindingLink.objects.filter(pk=link.pk)._raw_delete(FindingLink.objects.db)
        with pytest.raises((InternalError, DatabaseError)):
            with transaction.atomic():
                FindingLink.objects.filter(pk=link.pk).update(opened_from_finding=True)

    def test_the_database_refuses_a_reported_audits_manager_swap_after_acknowledgement(
        self, reported, manager, sup, make_user
    ):
        acknowledge(reported, manager)
        other = make_user("other_mgr", "account_manager")
        with pytest.raises((InternalError, DatabaseError)):
            with transaction.atomic():
                Audit.objects.filter(pk=reported.pk).update(manager=other)


# --- 10. acknowledgement ------------------------------------------------------------------------


class TestAcknowledge:
    def test_the_manager_acknowledges_once_after_the_report(self, reported, manager):
        audit = acknowledge(reported, manager)
        assert audit.acknowledged_at is not None
        sign_off = SignOff.objects.get(pk=audit.acknowledgement_sign_off_id)
        assert (
            sign_off.meaning == "acknowledged" and sign_off.record_type == "internal_audits.audit"
        )
        assert events(audit, "internal_audit.acknowledged").count() == 1
        # Open findings: the audit is still Reported.
        assert audit.status == AuditStatus.REPORTED
        refused(ValidationError, acknowledge, audit, manager)

    def test_only_the_manager(self, reported, sup, aud, sup2):
        for who in (sup, aud, sup2):
            refused(PermissionDenied, acknowledge, reported, who)

    def test_not_before_the_report(self, running, make_audit, manager):
        refused(ValidationError, acknowledge, running, manager)
        refused(ValidationError, acknowledge, make_audit(), manager)

    def test_a_wrong_digest_is_refused(self, reported, manager):
        error = refused(
            ValidationError, go, services.acknowledge, manager, reported, shown_digest="0" * 64
        )
        assert error.messages == [SIGNED_CHANGED]

    def test_a_changed_password_is_refused(self, reported, manager):
        error = refused(
            ValidationError, go, services.acknowledge, manager, reported, password_hash="stale"
        )
        assert "confirm_password" in fields_of(error)

    def test_the_manager_can_be_changed_before_acknowledgement(
        self, reported, manager, sup, make_user
    ):
        newer = make_user("newer", "account_manager")
        audit = go(services.change_manager, sup, reported, manager=newer, reason="Left the team.")
        assert audit.manager == newer
        assert events(audit, "internal_audit.manager_changed").get().reason == "Left the team."
        refused(PermissionDenied, acknowledge, audit, manager)
        assert acknowledge(audit, newer).acknowledged_at is not None

    def test_change_manager_rules(self, reported, make_audit, manager, sup, aud, tech, make_user):
        newer = make_user("newer", "account_manager")
        change = services.change_manager
        error = refused(ValidationError, go, change, sup, reported, manager=newer, reason="")
        assert "reason" in fields_of(error)
        error = refused(ValidationError, go, change, sup, reported, manager=aud, reason="r")
        assert "manager" in fields_of(error)  # an auditor
        error = refused(ValidationError, go, change, sup, reported, manager=sup, reason="r")
        assert "manager" in fields_of(error)
        error = refused(ValidationError, go, change, sup, reported, manager=manager, reason="r")
        assert "manager" in fields_of(error)  # unchanged
        refused(PermissionDenied, go, change, tech, reported, manager=newer, reason="r")
        refused(PermissionDenied, go, change, manager, reported, manager=newer, reason="r")
        refused(ValidationError, go, change, sup, make_audit(), manager=newer, reason="r")

    def test_the_manager_cannot_be_changed_after_acknowledgement(
        self, reported, manager, sup, make_user
    ):
        acknowledge(reported, manager)
        newer = make_user("newer", "account_manager")
        refused(
            ValidationError, go, services.change_manager, sup, reported, manager=newer, reason="r"
        )


# --- 11. follow-up ------------------------------------------------------------------------------


@pytest.fixture
def nc(modules_on, agent):
    return nc_services.raise_nonconformance(
        actor=agent,
        title="Label printer jam",
        description="The printer jammed twice on the receiving bench.",
        source="equipment",
        severity="minor",
    )


class TestFollowUp:
    @pytest.fixture
    def finding(self, report_ready):
        return Finding.objects.get(audit=report_ready, number=1)

    def link(self, audit, actor, finding, number):
        return go(
            services.link_record,
            actor,
            audit,
            finding=finding,
            number=number,
            reason="Track follow-up work.",
        )

    @pytest.mark.parametrize("typed", ["{n}", "{n_lower}", " {n} ", "NC-{short}", "nc-{short}"])
    def test_a_record_is_linked_by_number_in_any_case_with_or_without_zeros(
        self, report_ready, finding, nc, sup, typed
    ):
        text = typed.format(n=nc.number, n_lower=nc.number.lower(), short=int(nc.number[3:]))
        link = self.link(report_ready, sup, finding, text)
        assert link.nonconformance == nc and link.opened_from_finding is False
        assert events(report_ready, "internal_audit.finding_linked").count() == 1

    def test_a_capa_is_linked_by_number(self, report_ready, finding, sup, modules_on):
        from nonconformance import capa_services

        capa = capa_services.raise_capa(
            actor=sup, title="Labelling", problem="Tubes unlabelled at receipt.", origin="audit"
        )
        link = self.link(report_ready, sup, finding, capa.number.lower())
        assert link.capa == capa

    def test_staff_and_the_manager_may_link_others_may_not(
        self, report_ready, finding, nc, aud, manager, tech, agent, portal
    ):
        refused(PermissionDenied, self.link, report_ready, tech, finding, nc.number)
        refused(PermissionDenied, self.link, report_ready, agent, finding, nc.number)
        refused(PermissionDenied, self.link, report_ready, portal, finding, nc.number)
        self.link(report_ready, manager, finding, nc.number)
        assert FindingLink.objects.count() == 1

    def test_an_auditor_with_the_grant_may_link(self, report_ready, finding, nc, aud):
        assert self.link(report_ready, aud, finding, nc.number).added_by == aud

    def test_a_duplicate_is_refused(self, report_ready, finding, nc, sup):
        self.link(report_ready, sup, finding, nc.number)
        error = refused(ValidationError, self.link, report_ready, sup, finding, nc.number.lower())
        assert "number" in fields_of(error)
        assert FindingLink.objects.count() == 1

    def test_an_unknown_or_malformed_number_is_refused(self, report_ready, finding, sup, nc):
        for text in ("NC-999999", "CAPA-000099", "", "hello", "NC-"):
            error = refused(ValidationError, self.link, report_ready, sup, finding, text)
            assert "number" in fields_of(error)

    def test_with_the_nonconformance_module_off_the_refusal_is_a_message(
        self, report_ready, finding, nc, sup
    ):
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        error = refused(ValidationError, self.link, report_ready, sup, finding, nc.number)
        assert error.messages == [services.NC_OFF]
        error = refused(
            ValidationError,
            go,
            services.open_nonconformance,
            sup,
            report_ready,
            finding=finding,
            title="T",
            description="D",
            severity="minor",
        )
        assert error.messages == [services.NC_OFF]
        error = refused(
            ValidationError,
            go,
            services.open_capa,
            sup,
            report_ready,
            finding=finding,
            title="T",
            problem="P",
        )
        assert error.messages == [services.NC_OFF]

    def test_unlink_requires_a_reason_and_keeps_the_row(self, report_ready, finding, nc, sup):
        link = self.link(report_ready, sup, finding, nc.number)
        error = refused(
            ValidationError, go, services.unlink_record, sup, report_ready, link=link, reason=""
        )
        assert "reason" in fields_of(error)
        go(services.unlink_record, sup, report_ready, link=link, reason="Wrong record.")
        row = fresh(link)
        assert row.removed_at is not None and row.removal_reason == "Wrong record."
        assert events(report_ready, "internal_audit.finding_unlinked").get().reason
        refused(
            ValidationError,
            go,
            services.unlink_record,
            sup,
            report_ready,
            link=link,
            reason="Again.",
        )
        # The record can be linked again once removed.
        assert self.link(report_ready, sup, finding, nc.number).pk != link.pk

    def test_open_a_nonconformance_from_a_finding(self, report_ready, finding, sup, aud):
        nc = go(
            services.open_nonconformance,
            aud,
            report_ready,
            finding=finding,
            title="Unlabelled tubes",
            description="Two tubes were unlabelled at receipt.",
            severity="major",
            reason="Investigate the finding.",
        )
        assert nc.source == "audit"
        link = FindingLink.objects.get(finding=finding)
        assert link.nonconformance == nc and link.opened_from_finding is True
        assert events(report_ready, "internal_audit.finding_opened").count() == 1

    def test_open_a_capa_needs_a_supervisor(self, report_ready, finding, sup, aud):
        refused(
            PermissionDenied,
            go,
            services.open_capa,
            aud,
            report_ready,
            finding=finding,
            title="Labelling",
            problem="Tubes unlabelled.",
        )
        assert not Capa.objects.exists()
        capa = go(
            services.open_capa,
            sup,
            report_ready,
            finding=finding,
            title="Labelling",
            problem="Tubes unlabelled.",
            reason="Plan corrective action.",
        )
        assert capa.origin == "audit"
        link = FindingLink.objects.get(finding=finding)
        assert link.capa == capa and link.opened_from_finding is True

    def test_a_refused_opening_leaves_no_record(self, report_ready, finding, sup, manager):
        refused(
            PermissionDenied,
            go,
            services.open_capa,
            manager,
            report_ready,
            finding=finding,
            title="T",
            problem="P",
        )
        assert not Capa.objects.exists() and not FindingLink.objects.exists()


class TestFollowUpStates:
    def test_not_while_planned(self, planned, sup, nc):
        # A planned audit has no findings: its follow-up refusal is about the audit's state.
        finding = Finding(pk=0, audit=planned)
        assert services.follow_up_refusal(planned, finding)

    def test_not_on_a_withdrawn_finding(self, running, classes, sup, nc):
        finding = go(
            services.record_finding,
            sup,
            running,
            statement="s",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            reason="Document the inspection evidence.",
        )
        go(services.withdraw_finding, sup, running, finding=finding, reason="Error.")
        error = refused(
            ValidationError,
            go,
            services.link_record,
            sup,
            running,
            finding=finding,
            number=nc.number,
        )
        assert error.messages == [services.FINDING_GONE]

    def test_linking_is_allowed_while_in_progress(self, running, classes, sup, nc):
        finding = go(
            services.record_finding,
            sup,
            running,
            statement="s",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            reason="Document the inspection evidence.",
        )
        assert go(
            services.link_record,
            sup,
            running,
            finding=finding,
            number=nc.number,
            reason="Track follow-up work.",
        ).pk

    def test_not_on_a_closed_finding(self, reported, sup, nc):
        finding = Finding.objects.get(audit=reported, number=2)
        go(
            services.close_finding,
            sup,
            reported,
            finding=finding,
            note="Done.",
            reason="The correction has been checked.",
        )
        error = refused(
            ValidationError,
            go,
            services.link_record,
            sup,
            reported,
            finding=finding,
            number=nc.number,
        )
        assert error.messages == [services.FINDING_GONE]

    def test_a_finding_of_another_audit_is_not_found(self, running, make_audit, classes, sup, nc):
        other = make_audit()
        go(
            services.state_independence,
            sup,
            other,
            reason="The work selected is outside my responsibilities.",
        )
        other = go(services.start, sup, other, reason="The audit team is ready to begin.")
        foreign = go(
            services.record_finding,
            sup,
            other,
            statement="s",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            reason="Document the inspection evidence.",
        )
        refused(
            Http404,
            go,
            services.link_record,
            sup,
            running,
            finding=foreign,
            number=nc.number,
        )


# --- 12. closing --------------------------------------------------------------------------------


class TestClosing:
    @pytest.fixture
    def f1(self, reported):
        return Finding.objects.get(audit=reported, number=1)

    @pytest.fixture
    def f2(self, reported):
        return Finding.objects.get(audit=reported, number=2)

    def close(self, audit, actor, finding, note="Carried out and checked."):
        return go(
            services.close_finding,
            actor,
            audit,
            finding=finding,
            note=note,
            reason="The correction has been checked.",
        )

    def test_not_before_the_report(self, running, classes, sup):
        finding = go(
            services.record_finding,
            sup,
            running,
            statement="s",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            reason="Document the inspection evidence.",
        )
        refused(ValidationError, self.close, running, sup, finding)

    def test_an_auditor_or_a_supervisor_not_the_manager_closes(
        self, reported, f2, aud, sup2, manager, tech, agent
    ):
        for who in (tech, agent, manager):
            refused(PermissionDenied, self.close, reported, who, f2)
        closed = self.close(reported, sup2, f2)  # a supervisor not named on the audit
        assert closed.closed_by == sup2 and closed.closure_note
        assert events(reported, "internal_audit.finding_closed").count() == 1

    def test_an_auditor_with_the_grant_closes(self, reported, f2, aud):
        assert self.close(reported, aud, f2).closed_by == aud

    def test_a_capability_holder_not_named_on_the_audit_cannot_close(self, reported, f2, aud2):
        refused(PermissionDenied, self.close, reported, aud2, f2)

    def test_a_supervisor_who_is_the_manager_cannot_close(
        self, make_audit, make_user, classes, sup
    ):
        boss = make_user("boss", "supervisor")
        audit = make_audit(manager=boss)
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        audit = go(services.start, sup, audit, reason="The audit team is ready to begin.")
        finding = go(
            services.record_finding,
            sup,
            audit,
            statement="s",
            finding_class="Observation",
            requirement="r",
            evidence="e",
            reason="Document the inspection evidence.",
        )
        audit = sign(audit, sup)
        refused(PermissionDenied, self.close, audit, boss, finding)

    def test_a_note_is_required(self, reported, f2, sup):
        error = refused(ValidationError, self.close, reported, sup, f2, note=" ")
        assert "note" in fields_of(error)

    def test_a_needs_action_finding_needs_a_live_link(self, reported, f1, sup, nc):
        error = refused(ValidationError, self.close, reported, sup, f1)
        assert "needs corrective action" in error.messages[0]
        go(
            services.link_record,
            sup,
            reported,
            finding=f1,
            number=nc.number,
            reason="Track follow-up work.",
        )
        assert self.close(reported, sup, f1).closed_at is not None

    def test_a_removed_link_no_longer_answers_the_finding(self, reported, f1, sup, nc):
        link = go(
            services.link_record,
            sup,
            reported,
            finding=f1,
            number=nc.number,
            reason="Track follow-up work.",
        )
        go(services.unlink_record, sup, reported, link=link, reason="Oops.")
        refused(ValidationError, self.close, reported, sup, f1)

    def test_a_closed_finding_cannot_be_closed_again(self, reported, f2, sup):
        self.close(reported, sup, f2)
        error = refused(ValidationError, self.close, reported, sup, f2)
        assert error.messages == [services.FINDING_GONE]

    def test_the_audit_closes_when_the_last_finding_closes_after_acknowledgement(
        self, reported, f1, f2, sup, manager, nc
    ):
        acknowledge(reported, manager)
        self.close(reported, sup, f2)
        assert fresh(reported).status == AuditStatus.REPORTED
        go(
            services.link_record,
            sup,
            reported,
            finding=f1,
            number=nc.number,
            reason="Track follow-up work.",
        )
        self.close(reported, sup, f1)
        audit = fresh(reported)
        assert audit.status == AuditStatus.CLOSED and audit.closed_at is not None
        assert events(audit, "internal_audit.closed").count() == 1

    def test_the_audit_closes_when_acknowledged_after_the_last_finding_closed(
        self, reported, f1, f2, sup, manager, nc
    ):
        go(
            services.link_record,
            sup,
            reported,
            finding=f1,
            number=nc.number,
            reason="Track follow-up work.",
        )
        self.close(reported, sup, f1)
        self.close(reported, sup, f2)
        assert fresh(reported).status == AuditStatus.REPORTED
        acknowledge(reported, manager)
        assert fresh(reported).status == AuditStatus.CLOSED
        assert events(reported, "internal_audit.closed").count() == 1

    def test_withdrawn_findings_do_not_hold_the_audit_open(
        self, report_ready, sup, aud, manager, nc
    ):
        # Withdraw the other finding before the report; close the first, then acknowledge.
        go(
            services.withdraw_finding,
            aud,
            report_ready,
            finding=Finding.objects.get(audit=report_ready, number=2),
            reason="Duplicate.",
        )
        audit = sign(report_ready, sup)
        f1 = Finding.objects.get(audit=audit, number=1)
        go(
            services.link_record,
            sup,
            audit,
            finding=f1,
            number=nc.number,
            reason="Track follow-up work.",
        )
        self.close(audit, sup, f1)
        acknowledge(audit, manager)
        assert fresh(audit).status == AuditStatus.CLOSED

    def test_an_audit_with_no_findings_closes_on_acknowledgement(self, running, sup, manager):
        audit = sign(running, sup)
        acknowledge(audit, manager)
        closed = fresh(audit)
        assert closed.status == AuditStatus.CLOSED and closed.closed_at is not None

    def test_a_closed_audit_refuses_everything(self, running, sup, manager, plan_args):
        audit = sign(running, sup)
        acknowledge(audit, manager)
        error = refused(ValidationError, go, services.add_questions, sup, audit, questions="Q?")
        assert error.messages == [services.CLOSED]
        with pytest.raises((InternalError, DatabaseError)):
            with transaction.atomic():
                Audit.objects.filter(pk=audit.pk).update(status=AuditStatus.REPORTED)


# --- 13. events ---------------------------------------------------------------------------------


def test_every_change_records_its_event_on_the_audit(
    report_ready, sup, aud, manager, nc, make_user
):
    audit = sign(report_ready, sup)
    f1 = Finding.objects.get(audit=audit, number=1)
    f2 = Finding.objects.get(audit=audit, number=2)
    go(
        services.link_record,
        sup,
        audit,
        finding=f1,
        number=nc.number,
        reason="Track follow-up work.",
    )
    acknowledge(audit, manager)
    go(
        services.close_finding,
        sup,
        audit,
        finding=f1,
        note="Done.",
        reason="The correction has been checked.",
    )
    go(
        services.close_finding,
        sup,
        audit,
        finding=f2,
        note="Done.",
        reason="The correction has been checked.",
    )
    actions = set(events(audit).values_list("action", flat=True))
    assert actions >= {
        "internal_audit.created",
        "internal_audit.auditor_stated",
        "internal_audit.started",
        "internal_audit.questions_added",
        "internal_audit.question_answered",
        "internal_audit.finding_recorded",
        "internal_audit.report_prepared",
        "internal_audit.report_signed",
        "internal_audit.finding_linked",
        "internal_audit.acknowledged",
        "internal_audit.finding_closed",
        "internal_audit.closed",
    }
    assert set(events(audit).values_list("object_type", flat=True)) == {"internal_audits.audit"}
    assert all(e.actor_id for e in events(audit))


def test_each_event_holds_values_before_and_after(planned, plan_args, sup):
    args = {
        **plan_args,
        "lead": sup,
        "auditors": [],
        "title": "Renamed",
        "reason": "Clarify the audit scope.",
    }
    go(services.update_plan, sup, planned, **args)
    event = events(planned, "internal_audit.plan_updated").get()
    assert event.before["title"] == plan_args["title"] and event.after["title"] == "Renamed"
    assert event.before["auditor_ids"] != event.after["auditor_ids"]


def test_a_refused_change_records_no_event(planned, tech):
    before = AuditEvent.objects.count()
    refused(PermissionDenied, go, services.start, tech, planned)
    assert AuditEvent.objects.count() == before
    assert fresh(planned).revision == planned.revision


def test_an_unknown_audit_is_not_found(modules_on, sup):
    with pytest.raises(Http404):
        services.start(
            actor=sup, audit=99999, expected_revision=1, reason="The audit team is ready to begin."
        )
