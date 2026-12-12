"""Confirmation of assignment refusals, the removal form context and the reader help."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.urls import reverse

from accounts.acting import close_access
from core.models import LabModule
from core.modules import ModuleOff
from documents import reading, seed, services, views
from documents.models import ReadingAssignment, ReadingRequest

from .test_flow import fresh, new_document
from .test_reading_requests import ack, assign, release, remove
from .test_review_reading_round2_forms import ordinary_reader_at_redraw
from .test_review_reading_round2_writers import overlapping
from .test_reviews import at

pytestmark = pytest.mark.django_db


@pytest.mark.xfail(
    strict=True,
    reason="By design (round 4 resolution): every change holds the acting account and the "
    "module's switch first; the comment now says the target count is refused before the targets, "
    "the document and the audience are held, which test_reading_round1_resolution checks.",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("choice", ["both", "neither"])
@pytest.mark.parametrize("held", ["acting account", "module switch"])
def test_target_count_refusal_documented_as_preceding_all_locks(
    module_on, lead, team, tech, choice, held
):
    document = new_document(lead, team)
    targets = {"team": team, "person": tech} if choice == "both" else {}
    expected = reading.ASSIGN_ONE if targets else reading.ASSIGN_NONE

    def invalid_assignment():
        with pytest.raises(ValidationError) as refusal:
            reading.assign(
                actor=lead,
                document=document,
                expected_revision=document.revision,
                reason="The audience uses this procedure.",
                **targets,
            )
        assert refusal.value.messages == [expected]

    with overlapping(invalid_assignment) as start:
        with transaction.atomic():
            if held == "acting account":
                close_access([lead.pk])
            else:
                LabModule.objects.select_for_update().get(pk=module_on.pk)
            attempt = start()
            # The helper observes pg_blocking_pids or completion before it returns.
            finished_before_release = attempt.done()
    assert not ReadingAssignment.objects.filter(document=document).exists()
    assert finished_before_release, f"The {choice}-target refusal waited for the {held}."


@pytest.mark.parametrize("choice", ["both", "neither"])
def test_manager_and_module_refusals_still_precede_invalid_choices(
    module_on, lead, team, tech, choice
):
    document = new_document(lead, team)
    targets = {"team": team, "person": tech} if choice == "both" else {}
    with pytest.raises(PermissionDenied, match=services.MANAGE_REFUSAL):
        reading.assign(
            actor=tech,
            document=document,
            expected_revision=document.revision,
            reason="The audience uses this procedure.",
            **targets,
        )
    LabModule.objects.filter(pk=module_on.pk).update(is_enabled=False)
    with pytest.raises(ModuleOff):
        reading.assign(
            actor=lead,
            document=document,
            expected_revision=document.revision,
            reason="The audience uses this procedure.",
            **targets,
        )


@pytest.mark.parametrize("choice", ["both", "neither"])
@pytest.mark.parametrize("state", ["stale", "retired"])
def test_open_web_form_keeps_its_document_and_choice_refusals(
    module_on, client, lead, team, tech, choice, state
):
    document = new_document(lead, team)
    address = reverse("documents:reading-assign", args=[document.pk])
    client.force_login(lead)
    revision = client.get(address).context["form"]["expected_revision"].value()
    if state == "retired":
        services.retire_document(
            actor=lead,
            document=document,
            retired_on=services.laboratory_today(),
            reason="Procedure withdrawn.",
            expected_revision=revision,
        )
        document_reason = reading.ASSIGN_RETIRED
    else:
        services.edit_document(
            actor=lead,
            document=document,
            title="Revised procedure",
            owner_team=team,
            expected_revision=revision,
            reason="Correct the details of the synthetic document.",
        )
        document_reason = services.STALE
    targets = {"team": team, "person": tech} if choice == "both" else {}
    choice_reason = reading.ASSIGN_ONE if targets else reading.ASSIGN_NONE
    with pytest.raises(ValidationError) as direct:
        reading.assign(
            actor=lead,
            document=document,
            expected_revision=revision,
            reason="The audience uses this procedure.",
            **targets,
        )
    assert direct.value.messages == [choice_reason]
    response = client.post(
        address,
        {
            "expected_revision": revision,
            "reason": "The audience uses this procedure.",
            **{k: v.pk for k, v in targets.items()},
        },
    )
    assert response.status_code == 200
    assert set(response.context["form"].non_field_errors()) == {choice_reason, document_reason}
    assert fresh(document).revision == revision + 1
    assert not ReadingAssignment.objects.filter(document=document).exists()


def test_signing_the_predecessor_keeps_the_next_request_until_its_own_signature(
    module_on, client, lead, director, team, tech, pdf
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    document = new_document(lead, team)
    first = release(lead, director, document, pdf, "1", today)
    assign(lead, document, person=tech)
    second = release(
        lead, director, document, pdf, "2", today, effective=tomorrow, needs_reading=False
    )
    pending = ReadingRequest.objects.get(version=second, person=tech)
    ack(tech, document, first)
    address = reverse("documents:to-read")
    with at(tomorrow):
        client.force_login(tech)
        default = client.get(address)
        assert default.status_code == 200
        assert [r.pk for r in default.context["page_obj"]] == [pending.pk]
        ack(tech, document, second)
        assert not list(client.get(address).context["page_obj"])
        signed = client.get(address, {"show": "acknowledged"})
        assert {r.version_id for r in signed.context["page_obj"]} == {first.pk, second.pk}


def test_hidden_removal_redraw_keeps_the_reason_and_does_not_read_the_assignment(
    module_on, client, lead, admin, team, tech, monkeypatch
):
    document = new_document(lead, team)
    target, _ = assign(lead, document, person=tech)
    address = reverse("documents:reading-remove", args=[document.pk, target.pk])
    client.force_login(lead)
    opened = client.get(address)
    assert opened.context["assignment"].pk == target.pk and opened.context["shows_name"]
    revision = opened.context["form"]["expected_revision"].value()
    remove(admin, document, target)
    ordinary_reader_at_redraw(monkeypatch, lead)
    read_current = views.reading_account
    queries = []
    redrawing = False

    def redraw(request):
        nonlocal redrawing
        account = read_current(request)
        redrawing = True
        return account

    def observe(execute, sql, params, many, context):
        if redrawing and ReadingAssignment._meta.db_table in sql:
            queries.append(sql)
        return execute(sql, params, many, context)

    monkeypatch.setattr(views, "reading_account", redraw)
    with connection.execute_wrapper(observe):
        answer = client.post(address, {"expected_revision": revision, "reason": "Rotation ended."})
    assert redrawing and answer.status_code == 200
    assert answer.context["assignment"] is None and answer.context["shows_name"] is False
    assert answer.context["unavailable"] == services.MANAGE_REFUSAL
    assert answer.context["form"]["reason"].value() == "Rotation ended."
    assert not queries


def test_demo_seed_skips_a_missing_team_and_assigns_a_present_one(module_on, lead, team):
    document = new_document(lead, team)
    day = services.laboratory_today()
    seed._assign(lead, document, None, day)
    assert not ReadingAssignment.objects.filter(document=document).exists()
    seed._assign(lead, document, team, day)
    assignment = ReadingAssignment.objects.get(document=document)
    assert assignment.team_id == team.pk and assignment.person_id is None
