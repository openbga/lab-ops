"""The cases next to the first review round's findings (.local review round 1): a class moved in
either direction between a finding's form and its save, links of a withdrawn finding, the insert
guards on each frozen table, and removing a link while the nonconformance module is off."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction

from core.models import LabModule
from internal_audits import services
from internal_audits.models import Answer, Finding, FindingLink
from internal_audits.tests.conftest import fresh, go, prepare_and_sign, tomorrow

pytestmark = pytest.mark.django_db


@pytest.fixture
def lists(modules_on, sup):
    return services.save_settings(
        actor=sup,
        expected_revision=0,
        action_classes="Major\nMinor",
        other_classes="Observation",
    )


@pytest.fixture
def running(make_audit, lists, sup):
    audit = make_audit()
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    return go(services.start, sup, audit, reason="The audit team is ready to begin.")


def record(audit, actor, choice, **changes):
    """Record a finding with `choice` as the form sends it (services.class_choice)."""
    name, rule = services.parse_choice(choice)
    values = {
        "statement": "Two synthetic tubes unlabelled.",
        "finding_class": name,
        "class_rule": rule,
        "requirement": "SOP-TEST-001",
        "evidence": "Tubes T-1 and T-2.",
        "respond_by": tomorrow(),
        **changes,
    }
    return go(
        services.record_finding, actor, audit, **values, reason="Document the inspection evidence."
    )


def move(sup, action, other):
    row = services.current_settings()
    services.save_settings(
        actor=sup,
        expected_revision=row.revision,
        action_classes=action,
        other_classes=other,
        reason="Apply the revised classification list.",
    )


@pytest.mark.parametrize(
    ("chosen", "action", "other", "needs_now"),
    [
        ("1:Minor", "Major", "Observation\nMinor", False),
        ("0:Observation", "Major\nMinor\nObservation", "", True),
    ],
)
def test_a_class_moved_either_way_since_the_form_is_refused(
    running, sup, chosen, action, other, needs_now
):
    move(sup, action, other)
    with pytest.raises(ValidationError) as refused:
        record(running, sup, chosen)
    assert refused.value.message_dict["finding_class"] == [services.CLASS_MOVED[needs_now]]
    assert not Finding.objects.filter(audit=running).exists()


def test_a_class_on_the_same_list_saves_whatever_else_moved(running, sup):
    move(sup, "Major", "Observation\nMinor")
    finding = record(running, sup, "1:Major")
    assert (finding.finding_class, finding.needs_action) == ("Major", True)


def test_a_finding_keeps_its_own_class_and_rule_when_saved_again(running, sup):
    finding = record(running, sup, "1:Minor")
    move(sup, "Major", "Observation\nMinor")
    go(
        services.update_finding,
        sup,
        running,
        finding=finding,
        statement="Changed synthetic statement.",
        finding_class="Minor",
        class_rule=True,
        requirement=finding.requirement,
        evidence=finding.evidence,
        respond_by=finding.respond_by,
        reason="Clarify the evidence collected.",
    )
    assert fresh(finding).needs_action is True
    # Choosing it from the list, where it now needs no action, applies the list's rule.
    go(
        services.update_finding,
        sup,
        running,
        finding=finding,
        statement="Changed synthetic statement.",
        finding_class="Minor",
        class_rule=False,
        requirement=finding.requirement,
        evidence=finding.evidence,
        respond_by=finding.respond_by,
        reason="Clarify the evidence collected.",
    )
    assert fresh(finding).needs_action is False


@pytest.fixture
def linked(running, sup, agent):
    from nonconformance import services as nc_services

    finding = record(running, sup, "1:Minor")
    nc = nc_services.raise_nonconformance(
        actor=agent, title="Synthetic", description="Synthetic.", source="audit", severity="minor"
    )
    go(
        services.link_record,
        sup,
        running,
        finding=finding,
        number=nc.number,
        reason="Track follow-up work.",
    )
    return finding, FindingLink.objects.get(finding=finding)


def test_a_withdrawn_findings_link_can_be_removed_but_none_added(running, sup, linked, agent):
    finding, link = linked
    go(services.withdraw_finding, sup, running, finding=finding, reason="Recorded in error.")
    with pytest.raises(ValidationError) as refused:
        go(
            services.link_record,
            sup,
            running,
            finding=finding,
            number="NC-1",
            reason="Track follow-up work.",
        )
    assert refused.value.messages == [services.FINDING_GONE]
    go(services.unlink_record, sup, running, link=link, reason="The finding was withdrawn.")
    assert fresh(link).removed_at is not None


def test_a_link_is_not_removed_while_the_nonconformance_module_is_off(running, sup, linked):
    _finding, link = linked
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(ValidationError) as refused:
        go(services.unlink_record, sup, running, link=link, reason="Not this record.")
    assert refused.value.messages == [services.NC_OFF]
    assert fresh(link).removed_at is None


@pytest.fixture
def reported(running, sup):
    (question,) = go(
        services.add_questions,
        sup,
        running,
        questions="Labels checked?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        sup,
        running,
        question=question,
        answer=Answer.CONFORMING,
        reason="Record the outcome of the inspection.",
    )
    return prepare_and_sign(sup, running, summary="Synthetic summary.")


@pytest.mark.parametrize(
    ("table", "columns", "values"),
    [
        (
            "internal_audits_checklistquestion",
            "audit_id, number, text, reference, added_by_id, added_at, answer, note",
            "%(audit)s, 99, 'Added later?', '', %(user)s, now(), '', ''",
        ),
        (
            "internal_audits_finding",
            "audit_id, number, statement, finding_class, needs_action, requirement, evidence, "
            "recorded_by_id, recorded_at, withdrawal_reason, closure_note",
            "%(audit)s, 99, 'Added later', 'Observation', false, 'R', 'E', %(user)s, now(), '', ''",
        ),
        (
            "internal_audits_auditauditor",
            "audit_id, user_id, is_lead, added_by_id, added_at, statement_reason",
            "%(audit)s, %(other)s, false, %(user)s, now(), ''",
        ),
    ],
)
def test_the_database_refuses_rows_added_to_a_reported_audit(
    reported, sup, aud, table, columns, values
):
    params = {"audit": reported.pk, "user": sup.pk, "other": aud.pk}
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {table} ({columns}) VALUES ({values})", params)


def test_the_database_still_takes_rows_for_an_audit_in_progress(running, sup):
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO internal_audits_checklistquestion "
            "(audit_id, number, text, reference, added_by_id, added_at, answer, note) "
            "VALUES (%s, 99, 'Added now?', '', %s, now(), '', '')",
            [running.pk, sup.pk],
        )
    assert services.live_questions(running).filter(number=99).exists()
