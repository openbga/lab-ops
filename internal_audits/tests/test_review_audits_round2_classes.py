"""Finding classes selected from a page or the laboratory's list, and simultaneous list edits."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from core.models import AuditEvent
from internal_audits import services
from internal_audits.forms import RECORDED_NO_ACTION, recorded_label
from internal_audits.models import Finding
from internal_audits.tests.conftest import fresh, go, tomorrow
from internal_audits.tests.test_pages import form_inputs, url
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_audits_round1_forms import submit as submit_page
from internal_audits.tests.test_review_audits_round1_rules import finding_data, save_classes
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit as in_thread
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def running(make_audit, aud):
    audit = make_audit(lead=aud)
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    return go(services.start, aud, audit, reason="The audit team is ready to begin.")


def record(aud, audit, choice):
    # Adopted (round 2 fix): a form's value names the rule it was offered with; the service
    # takes the name and that rule apart (services.parse_choice), and a plain name stays whole.
    name, rule = services.parse_choice(choice) if choice[:2] in ("0:", "1:") else (choice, None)
    return go(
        services.record_finding,
        aud,
        audit,
        class_rule=rule,
        **finding_data(finding_class=name, respond_by=tomorrow()),
        reason="Document the inspection evidence.",
    )


@pytest.mark.parametrize("edit", [False, True], ids=["record", "edit"])
@pytest.mark.parametrize("now_action", [True, False], ids=["now-action", "now-no-action"])
def test_form_explains_a_selected_class_moving_lists(running, sup, aud, now_action, edit):
    name = "Inspection"
    old_action = "" if now_action else name
    old_other = f"Note\n{name}" if now_action else "Note"
    save_classes(sup, 0, action=old_action, other=old_other)
    auditor, supervisor = browser(aud), browser(sup)
    if edit:
        finding = record(aud, running, "Note")
        address = url("finding-edit", running.pk, finding.pk)
    else:
        address = url("finding-add", running.pk)
    drawn = auditor.get(address)
    group = "Needs no corrective action" if now_action else "Needs corrective action"
    options = dict(drawn.context["form"].fields["finding_class"].choices)[group]
    choice = next(value for value, label in options if label == name)
    submit_page(
        supervisor,
        url("classes"),
        action_classes=name if now_action else "",
        other_classes="Note" if now_action else f"Note\n{name}",
    )
    typed = {
        **finding_data(finding_class=choice, respond_by=tomorrow().isoformat()),
        "evidence": "Example sheet 72 is missing the date.",
    }
    response = auditor.post(address, {**form_inputs(drawn), **typed})

    assert response.status_code == 200
    form = response.context["form"]
    assert form["evidence"].value() == typed["evidence"]
    if edit:
        assert (fresh(finding).finding_class, fresh(finding).evidence) == ("Note", finding.evidence)
    else:
        assert not Finding.objects.filter(audit=running).exists()
    assert list(form.errors["finding_class"]) == [services.CLASS_MOVED[now_action]]


def test_existing_edit_choice_keeps_its_position_on_an_unchanged_list(running, sup, aud):
    names = ["Critical", "Major", "Minor"]
    save_classes(sup, 0, action="\n".join(names))
    finding = record(aud, running, "Minor")
    page = browser(aud).get(url("finding-edit", running.pk, finding.pk))
    field = page.context["form"]["finding_class"]
    choices = dict(field.field.choices)["Needs corrective action"]
    assert field.value() == services.class_choice("Minor", True)
    assert [label for value, label in choices] == names


@pytest.mark.parametrize("with_suffix_class", [False, True], ids=["sole-class", "two-classes"])
def test_plain_class_names_passed_by_service_callers_are_kept_whole(
    running, sup, aud, with_suffix_class
):
    # Both entries are accepted names. The demonstration seed also passes a bare class name.
    literal = "1:Review"
    save_classes(sup, 0, action=f"{literal}\nReview" if with_suffix_class else literal)
    # Adopted: called as a service caller calls it, with the name alone (record() takes form
    # values apart).
    finding = go(
        services.record_finding,
        aud,
        running,
        **finding_data(finding_class=literal, respond_by=tomorrow()),
        reason="Document the inspection evidence.",
    )
    assert (finding.finding_class, finding.needs_action) == (literal, True)


@pytest.mark.parametrize(
    ("name", "needs_action"),
    [("0:Review", True), ("1:Review", False), ("Minor: packaging / ②", True)],
)
def test_page_choice_preserves_every_character_in_the_name(running, aud, sup, name, needs_action):
    save_classes(sup, 0, action=name if needs_action else "", other="" if needs_action else name)
    auditor = browser(aud)
    address = url("finding-add", running.pk)
    page = auditor.get(address)
    groups = dict(page.context["form"].fields["finding_class"].choices)
    group = "Needs corrective action" if needs_action else "Needs no corrective action"
    (option,) = groups[group]
    value, label = option
    assert label == name
    result = auditor.post(
        address,
        {
            **form_inputs(page),
            **finding_data(finding_class=value, respond_by=tomorrow().isoformat()),
        },
    )
    assert result.status_code == 302
    finding = Finding.objects.get(audit=running)
    assert (finding.finding_class, finding.needs_action) == (name, needs_action)


def test_edit_can_keep_a_retired_rule_or_explicitly_choose_the_current_rule(running, aud, sup):
    save_classes(sup, 0, other="Packing")
    finding = record(aud, running, "Packing")
    save_classes(sup, 1, action="Packing")
    auditor = browser(aud)
    address = url("finding-edit", running.pk, finding.pk)
    page = auditor.get(address)
    form = page.context["form"]
    groups = dict(form.fields["finding_class"].choices)
    # Adopted (round 2 fix): the class as recorded is offered in a group of its own naming the
    # rule it keeps, ahead of the laboratory's lists.
    (kept,) = groups[RECORDED_NO_ACTION]
    (live,) = groups["Needs corrective action"]
    assert kept[1] == recorded_label("Packing", False) and live[1] == "Packing"
    assert form["finding_class"].value() == kept[0]
    updated = finding_data(evidence="Synthetic sheet 5.")
    response = auditor.post(
        address,
        {
            **form_inputs(page),
            **updated,
            "finding_class": kept[0],
            "respond_by": "",
        },
    )
    assert response.status_code == 302 and not fresh(finding).needs_action
    page = auditor.get(address)
    response = auditor.post(
        address,
        {
            **form_inputs(page),
            **updated,
            "finding_class": live[0],
            "respond_by": "",
        },
    )
    assert response.status_code == 200 and "respond_by" in response.context["form"].errors
    submit_page(
        auditor,
        address,
        **{**updated, "finding_class": live[0], "respond_by": tomorrow().isoformat()},
    )
    assert fresh(finding).needs_action


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("roll_back", [False, True], ids=["commit", "rollback"])
def test_recording_waits_for_a_supervisors_list_change(running, sup, aud, roll_back):
    save_classes(sup, 0, action="Inspection")
    write = partial(record, aud, running, services.class_choice("Inspection", True))
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            save_classes(sup, 1, other="Inspection")
            pid, later = in_thread(pool, write)
            assert wait_until_finished_or_blocked(pid, later) == "blocked"
            transaction.set_rollback(roll_back)
        if roll_back:
            saved = later.result(timeout=15)
            assert (saved.finding_class, saved.needs_action) == ("Inspection", True)
        else:
            with pytest.raises(ValidationError) as refused:
                later.result(timeout=15)
            assert refused.value.message_dict == {"finding_class": [services.CLASS_MOVED[False]]}
            assert not Finding.objects.filter(audit=running).exists()
            assert not AuditEvent.objects.filter(action="internal_audit.finding_recorded").exists()


@pytest.mark.django_db(transaction=True)
def test_supervisors_move_waits_for_the_finding_to_commit(running, aud, sup):
    save_classes(sup, 0, action="Inspection")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            finding = record(aud, running, services.class_choice("Inspection", True))
            pid, later = in_thread(pool, partial(save_classes, sup, 1, other="Inspection"))
            assert wait_until_finished_or_blocked(pid, later) == "blocked"
        settings = later.result(timeout=15)
    assert fresh(finding).needs_action
    assert settings.other_classes == ["Inspection"]
    next_finding = record(aud, running, services.class_choice("Inspection", False))
    assert not next_finding.needs_action


@pytest.mark.django_db(transaction=True)
def test_a_rolled_back_first_class_list_save_leaves_the_other_supervisor_revision_zero(
    modules_on, sup, sup2
):
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            save_classes(sup, 0, action="Draft")
            pid, later = in_thread(pool, partial(save_classes, sup2, 0, other="Note"))
            assert wait_until_finished_or_blocked(pid, later) == "blocked"
            transaction.set_rollback(True)
        kept = later.result(timeout=15)
    assert (kept.action_classes, kept.other_classes, kept.revision) == ([], ["Note"], 1)
    assert AuditEvent.objects.get(action="internal_audit.classes_saved").actor == sup2


@pytest.mark.django_db(transaction=True)
def test_shared_settings_lookup_holds_any_first_revision_it_returns(modules_on, sup, sup2):
    """A reader may see the old empty lists, or the first committed lists held until it finishes."""
    with ThreadPoolExecutor(1) as pool:
        initial_save = None

        def save_after_first_read(execute, sql, params, many, context):
            nonlocal initial_save
            result = execute(sql, params, many, context)
            if (
                initial_save is None
                and sql.lstrip().upper().startswith("SELECT")
                and "internal_audits_auditsettings" in sql
            ):
                pid, initial_save = in_thread(
                    pool, partial(save_classes, sup, 0, action="Inspection")
                )
                wait_until_finished_or_blocked(pid, initial_save)
            return result

        with transaction.atomic():
            with connection.execute_wrapper(save_after_first_read):
                observed = services.current_settings(share=True)
            if observed.revision == 0:
                assert observed.action_classes == [] and observed.other_classes == []
            else:
                assert (observed.revision, observed.action_classes) == (1, ["Inspection"])
                pid, later = in_thread(pool, partial(save_classes, sup2, 1, other="Inspection"))
                assert wait_until_finished_or_blocked(pid, later) == "blocked", (
                    "The supervisor changed the first revision while the reading was still open."
                )
        assert initial_save is not None and initial_save.result(timeout=15).revision == 1


def test_retired_class_and_a_literal_local_name_have_distinct_edit_labels(running, sup, aud):
    save_classes(sup, 0, other="Observation")
    finding = record(aud, running, "Observation")
    save_classes(sup, 1, other="Observation (as recorded)")
    edit = browser(aud).get(url("finding-edit", running.pk, finding.pk))
    field = edit.context["form"]["finding_class"]
    # Adopted (round 2 fix): the class as recorded has a group of its own, so the two choices
    # are told apart by their group and label.
    groups = dict(field.field.choices)
    choices = [
        (group, value, label)
        for group in (RECORDED_NO_ACTION, "Needs no corrective action")
        for value, label in groups[group]
    ]
    assert len(choices) == 2
    assert len({value for _group, value, _label in choices}) == 2
    assert field.value() == services.class_choice("Observation", False)
    shown = [(group, label) for group, _value, label in choices]
    assert len(set(shown)) == len(shown), f"Different classes are shown alike: {shown}"
