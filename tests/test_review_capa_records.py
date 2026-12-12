"""Independent regression tests for CAPA records with an approved plan, using synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from queue import Queue
from secrets import token_urlsafe
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts import kept
from accounts.tests.test_confirm_identity import account_change
from core import signoffs
from core.models import AuditEvent, LabModule, SignOff
from jobs.actor import system_account
from nonconformance import capa_forms, capa_selectors, capa_services, services, signing
from nonconformance.forms import SHOW_ALL
from nonconformance.models import (
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaActionState,
    CapaLink,
    CapaSettings,
    Nonconformance,
    NonconformanceCapaDecision,
    PlanApproval,
)
from nonconformance.tests import conftest as nc_fixtures
from nonconformance.tests import test_capa_pages as capa_pages
from nonconformance.tests import test_capa_services as capa_cases
from nonconformance.tests import test_kept_typing as nc_typing
from nonconformance.tests import test_review_kept_typing_nonconformance as nc_controls
from nonconformance.tests.conftest import PASSWORD, plan_check_for
from nonconformance.tests.test_capa_pages import add, approved, fresh, investigate
from nonconformance.tests.test_capa_services import make_nc, ready_nc
from tests.test_demo_seed import SHARED

pytestmark = pytest.mark.django_db

admin = nc_fixtures.admin
agent = nc_fixtures.agent
clinic = nc_fixtures.clinic
lead = nc_fixtures.lead
lead2 = nc_fixtures.lead2
make_user = nc_fixtures.make_user
module_on = nc_fixtures.module_on
no_role = nc_fixtures.no_role
plain_static_storage = nc_fixtures.plain_static_storage
portal = nc_fixtures.portal
quick_password_hasher = nc_fixtures.quick_password_hasher
tech = nc_fixtures.tech
review_capa = capa_pages.capa
capa = capa_pages.capa


# Approved revisions and signed facts


def _submit_for_signature(capa, owner):
    capa.refresh_from_db()
    plan_check_for(owner, capa)
    return capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=owner,
        capa=capa,
        expected_revision=capa.revision,
    )


def _signoff_for_revision(capa, number):
    row = PlanApproval.objects.get(capa=capa, number=number)
    return signoffs.SignOff.objects.get(pk=row.sign_off_id)


def _submit_signature_form(http, url, drawn):
    data = {field.name: field.value() for field in drawn.context["form"].hidden_fields()}
    return http.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **data,
            "confirm_username": drawn.wsgi_request.user.username,
            "confirm_password": PASSWORD,
        },
    )


def test_approval_cannot_silently_sign_an_action_persons_unseen_name(
    client, review_capa, agent, lead, make_user
):
    worker = make_user("review-assignee", "technical", first_name="Robin", last_name="Vale")
    administrator = make_user("review-administrator", "admin", is_staff=True, is_superuser=True)
    capa_pages.investigate(review_capa, agent)
    capa_pages.add(review_capa, agent, owner=worker)
    pending = _submit_for_signature(review_capa, agent)
    client.force_login(lead)
    url = reverse("nonconformance:capa-approve", args=[pending.pk])
    drawn = client.get(url)
    assert b"Robin Vale" in drawn.content

    admin_client = Client()
    admin_client.force_login(administrator)
    assert account_change(admin_client, worker, last_name="Linden").status_code == 302
    worker.refresh_from_db()
    assert worker.get_full_name() == "Robin Linden"
    response = _submit_signature_form(client, url, drawn)
    if response.status_code == 302:
        signature = _signoff_for_revision(pending, 1)
        assert signoffs.intact(signature)
        assert signoffs.signed(signature)["record"]["actions"][0]["person"] == {
            "id": worker.pk,
            "name": "Robin Vale",
        }
    else:
        assert response.status_code == 200
        assert not PlanApproval.objects.filter(capa=pending).exists()


def test_next_revision_identifies_removed_work_by_its_approved_wording(
    client, review_capa, agent, lead
):
    capa, original = capa_pages.approved(review_capa, agent, lead)
    first = signoffs.signed(_signoff_for_revision(capa, 1))["record"]
    previous = first["actions"][0]
    assert previous["id"] == original.pk
    updated = capa_services.update_action(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        action=original,
        kind=original.kind,
        description="Rotate the standby phone each Monday.",
        owner=agent,
        due_on=original.due_on,
        done_when=original.done_when,
        reason="Consider a new approach.",
    )
    assert updated.state == "planned"
    capa.refresh_from_db()
    capa_services.remove_action(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        action=updated,
        reason="Keep the existing rota.",
    )
    remaining = capa_pages.add(capa, agent, description="Check the published rota monthly.")
    _submit_for_signature(capa, agent)
    client.force_login(lead)
    url = reverse("nonconformance:capa-approve", args=[capa.pk])
    drawn = client.get(url)
    assert _submit_signature_form(client, url, drawn).status_code == 302
    signature = _signoff_for_revision(capa, 2)
    assert signoffs.intact(signature)
    record = signoffs.signed(signature)["record"]
    assert [item["id"] for item in record["actions"]] == [remaining.pk]
    assert record["removed_since_last_approval"] == [
        {"id": original.pk, "description": previous["description"]}
    ]


def test_approved_revision_discloses_the_signed_problem_and_extent_after_correction(
    client, review_capa, agent, lead
):
    capa, _action = capa_pages.approved(review_capa, agent, lead)
    original = signoffs.signed(_signoff_for_revision(capa, 1))["record"]["capa"]
    capa_services.update_details(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        title=capa.title,
        origin=capa.origin,
        problem="The issue concerns the evening shift only.",
        reason="Correct the period affected.",
    )
    capa.refresh_from_db()
    capa_services.record_investigation(
        reason="Record the findings of the review.",
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        extent="Reviewed only last week's alarms.",
        risk_level="",
        risk_reasoning="",
        root_cause="The updated rota was not posted.",
        root_cause_method="",
    )
    client.force_login(agent)
    detail = client.get(reverse("nonconformance:capa-detail", args=[capa.pk]))
    assert detail.status_code == 200
    section = (
        detail.content.decode()
        .split('aria-labelledby="revision-1"', 1)[1]
        .split("</section>", 1)[0]
    )
    assert escape(original["root_cause"]) in section
    missing = [field for field in ("problem", "extent") if escape(original[field]) not in section]
    assert not missing, f"Signed fields absent from Revision 1: {missing}"


def test_returned_plan_consumes_no_password_check_and_creates_no_approval(
    client, review_capa, lead, agent, monkeypatch
):
    capa_pages.investigate(review_capa, agent)
    capa_pages.add(review_capa, agent)
    pending = _submit_for_signature(review_capa, agent)
    client.force_login(lead)
    url = reverse("nonconformance:capa-approve", args=[pending.pk])
    drawn = client.get(url)
    owner_client = Client()
    owner_client.force_login(agent)
    returned = owner_client.post(
        reverse("nonconformance:capa-return", args=[pending.pk]),
        {"expected_revision": pending.revision, "reason": "Revise the action first."},
    )
    assert returned.status_code == 302

    def unexpected_check(*args, **kwargs):
        pytest.fail("A stale submission reached the password check")

    monkeypatch.setattr(capa_forms.ApprovePlanForm, "check_signing", unexpected_check)
    refused = _submit_signature_form(client, url, drawn)
    assert refused.status_code == 200
    assert capa_services.STALE in refused.content.decode()
    pending.refresh_from_db()
    assert pending.status == "investigating"
    assert pending.approved_revision == 0
    assert not PlanApproval.objects.filter(capa=pending).exists()
    assert not signoffs.for_record("nonconformance.capa", pending.pk).exists()


def test_second_approval_signs_every_live_state_and_opens_only_waiting_actions(
    client, review_capa, lead, agent
):
    capa_pages.investigate(review_capa, agent)
    completed = capa_pages.add(review_capa, agent, description="Update the rota.")
    ongoing = capa_pages.add(review_capa, agent, description="Test the bell.")
    removed = capa_pages.add(review_capa, agent, description="Test the buzzer.")
    pending = _submit_for_signature(review_capa, agent)
    client.force_login(lead)
    url = reverse("nonconformance:capa-approve", args=[pending.pk])
    assert _submit_signature_form(client, url, client.get(url)).status_code == 302
    first = _signoff_for_revision(pending, 1)
    assert signoffs.intact(first)
    pending.refresh_from_db()
    capa_services.finish_action(
        actor=agent,
        capa=pending,
        expected_revision=pending.revision,
        action=completed,
        note="Published the rota.",
    )
    pending.refresh_from_db()
    capa_services.remove_action(
        actor=agent,
        capa=pending,
        expected_revision=pending.revision,
        action=removed,
        reason="The buzzer was decommissioned.",
    )
    new = capa_pages.add(pending, agent, description="Check the new pager.")
    _submit_for_signature(pending, agent)
    drawn = client.get(url)
    assert all(a.description.encode() in drawn.content for a in (new, completed, ongoing, removed))
    assert _submit_signature_form(client, url, drawn).status_code == 302
    second = _signoff_for_revision(pending, 2)
    assert signoffs.intact(second)
    signed = signoffs.signed(second)["record"]
    assert signed["plan_revision"] == 2
    assert {action["id"]: action["state"] for action in signed["actions"]} == {
        new.pk: "planned",
        completed.pk: "done",
        ongoing.pk: "open",
    }
    assert signed["removed_since_last_approval"] == [
        {"id": removed.pk, "description": removed.description}
    ]
    assert dict(
        (pk, (state, rev))
        for pk, state, rev in pending.actions.values_list("pk", "state", "approved_in")
    ) == {
        new.pk: ("open", 2),
        completed.pk: ("done", 1),
        ongoing.pk: ("open", 1),
        removed.pk: ("removed", 1),
    }
    assert signoffs.signed(_signoff_for_revision(pending, 1)) == signoffs.signed(first)


def test_approval_message_reflects_when_no_action_is_open(client, review_capa, lead, agent):
    capa_pages.investigate(review_capa, agent)
    complete = capa_pages.add(review_capa, agent, description="Update the rota.")
    retired = capa_pages.add(review_capa, agent, description="Test the bell.")
    pending = _submit_for_signature(review_capa, agent)
    capa_services.approve_plan(
        reason="The proposed actions address the cause.",
        actor=lead,
        capa=pending,
        expected_revision=pending.revision,
    )
    pending.refresh_from_db()
    capa_services.finish_action(
        actor=agent,
        capa=pending,
        expected_revision=pending.revision,
        action=complete,
        note="Rota updated.",
    )
    pending.refresh_from_db()
    capa_services.remove_action(
        actor=agent,
        capa=pending,
        expected_revision=pending.revision,
        action=retired,
        reason="The bell was retired.",
    )
    _submit_for_signature(pending, agent)
    client.force_login(lead)
    url = reverse("nonconformance:capa-approve", args=[pending.pk])
    response = _submit_signature_form(client, url, client.get(url))
    assert response.status_code == 302
    assert not pending.actions.filter(state="open").exists()
    notices = [str(item) for item in get_messages(response.wsgi_request)]
    assert any("revision 2 approved" in notice.lower() for notice in notices)
    assert all("its actions are open" not in notice.lower() for notice in notices), notices


# Nonconformance closure after reopening


@pytest.mark.parametrize(
    "link_at_first_closing", [True, False], ids=["removed-while-closed", "linked-while-closed"]
)
def test_second_nc_closing_requires_a_decision_consistent_with_its_current_capas(
    review_capa, agent, lead, lead2, link_at_first_closing
):
    ctx = SimpleNamespace(capa=review_capa, agent=agent, lead=lead, lead2=lead2)
    nc = capa_cases.ready_nc(ctx)
    if link_at_first_closing:
        link = capa_cases.link_nc(ctx, nc)
    else:
        capa_cases.no_capa(ctx, nc)
    closed = capa_cases.close_nc(ctx, nc)
    original_decision = capa_cases.decision(closed)

    if link_at_first_closing:
        capa_services.unlink_nonconformance(
            actor=lead,
            capa=ctx.capa,
            expected_revision=capa_cases.rev(ctx),
            link=link,
            reason="The review covers a different incident.",
        )
    else:
        capa_cases.link_nc(ctx, closed)
    assert capa_cases.decision(closed) == original_decision
    closed.refresh_from_db()
    nc = services.reopen(
        actor=lead, nc=closed, expected_revision=closed.revision, reason="New information."
    )
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=agent,
        nc=nc,
        expected_revision=nc.revision,
        status="verification",
    )
    nc = services.record_effectiveness(
        actor=agent,
        nc=nc,
        expected_revision=nc.revision,
        result="no_action_needed",
        note="Reviewed again.",
    )
    try:
        closed_again = capa_cases.close_nc(ctx, nc)
    except ValidationError as error:
        assert "CAPA" in str(error)
        nc.refresh_from_db()
        assert nc.status == "verification"
    else:
        linked = CapaLink.objects.filter(nonconformance=nc, removed_at__isnull=True).exists()
        expected_decision = "needed" if linked else "not_needed"
        assert capa_cases.decision(closed_again) == expected_decision


# List results, preferences and help


@pytest.mark.parametrize("list_name", ["capa-list", "capa-action-list"])
def test_default_open_list_distinguishes_filtered_records_from_an_empty_lab(
    client, capa, agent, lead, list_name
):
    if list_name == "capa-action-list":
        action = add(capa, agent)
        assert action.state == "planned"
        expected = "No actions match"
    else:
        capa, action = approved(capa, agent, lead)
        capa_services.finish_action(
            actor=agent, capa=capa, expected_revision=capa.revision, action=action, note="Checked."
        )
        capa.refresh_from_db()
        capa_pages.verified(capa, action, lead)
        capa.refresh_from_db()
        capa = capa_services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            capa=capa,
            expected_revision=capa.revision,
            status="effectiveness_check",
        )
        capa = capa_services.record_effectiveness(
            actor=agent,
            capa=capa,
            expected_revision=capa.revision,
            result="effective",
            note="Legible.",
        )
        capa_services.close(
            actor=lead, capa=capa, expected_revision=capa.revision, note="Reviewed."
        )
        expected = "No CAPAs match"

    client.force_login(agent)
    url = reverse(f"nonconformance:{list_name}")
    assert client.get(url, {"show": SHOW_ALL}).context["page_obj"].paginator.count == 1
    response = client.get(url)
    assert response.context["page_obj"].paginator.count == 0
    main = response.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
    assert expected in main


@pytest.mark.parametrize(
    "route,ignored_default", [("capa-list", "-raised_at"), ("capa-action-list", "due_on")]
)
def test_capa_list_help_matches_clear_all_with_a_saved_sort(
    client, capa, agent, route, ignored_default
):
    import json
    from pathlib import Path

    from django.conf import settings

    client.force_login(agent)
    url = reverse(f"nonconformance:{route}")
    sort = "-number"
    assert sort != ignored_default
    filtered = client.get(url, {"q": capa.number, "sort": sort})
    assert f'href="{url}">Clear all</a>' in filtered.content.decode()
    cleared = client.get(url)
    assert cleared.context["sort"] == sort
    help_path = Path(settings.BASE_DIR) / "docs" / "pages" / "nonconformance" / f"{route}.json"
    sections = json.loads(help_path.read_text())["sections"]
    clear_help = next(
        item["description"]
        for section in sections
        for item in section.get("items", [])
        if "Clear all" in item["label"]
    )
    assert "restores the unfiltered list and default sort" not in clear_help


# Forms opened before another operator changed the record


def _form_address(name, *keys):
    return reverse(f"nonconformance:{name}", args=keys)


def _second_client(account):
    other = Client()
    other.force_login(account)
    return other


def _save_in_window(window, address, **fields):
    page = window.get(address)
    original = nc_controls.PostedControls(page).values
    if "signing_policy_revision" in original:
        fields.update(confirm_username=page.wsgi_request.user.username, confirm_password=PASSWORD)
    result = window.post(address, {**original, **fields})
    assert result.status_code == 302, (address, result.context["form"].errors)
    return result


def _check_old_forms(window, cases, save, record, message):
    originals = []
    for address, fields in cases:
        drawn = nc_controls.PostedControls(window.get(address)).values
        assert int(drawn["expected_revision"]) == record.revision
        originals.append((address, {**drawn, **fields}))

    save()
    record.refresh_from_db()
    revision = record.revision
    event_count = AuditEvent.objects.count()
    for address, data in originals:
        response = window.post(address, data)
        assert response.status_code == 200, address
        assert message in response.text, (address, response.context["form"].errors)
        record.refresh_from_db()
        assert record.revision == revision
        if "signing_policy_revision" in data:
            event_count += 1
        assert AuditEvent.objects.count() == event_count


def test_record_forms_refuse_earlier_revisions_through_the_plan_lifecycle(
    client, review_capa, lead, lead2, agent, tech, admin
):
    capa = review_capa
    client.force_login(lead)
    other = _second_client(lead2)

    def address(name, *keys):
        return _form_address("capa-" + name, capa.pk, *keys)

    def in_other(name, **fields):
        signer = _second_client(admin) if name in {"approve", "close"} else other
        _save_in_window(signer, address(name), **fields)

    def stale(cases, save):
        capa.refresh_from_db()
        _check_old_forms(client, cases, save, capa, capa_services.STALE)

    nc = services.raise_nonconformance(
        actor=lead, title="Review bench", description="Seal check", source="other", severity="minor"
    )
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        nc=nc,
    )
    capa_pages.investigate(capa, agent)
    action = capa_pages.add(capa, agent)
    plan_check_for(agent, capa)
    fields = {
        "kind": "preventive",
        "description": "Review the seal again.",
        "owner": tech.pk,
        "due_on": capa_pages.tomorrow().isoformat(),
        "done_when": "Inspection recorded.",
    }
    stale(
        [
            (address("edit"), {"title": "Revised bench", "reason": "Wording updated."}),
            (address("owner"), {"owner": tech.pk, "reason": "Coverage."}),
            (address("status"), {"status": "investigating", "reason": "Starting checks."}),
            (address("investigation"), {"extent": "Two benches."}),
            (address("link"), {"number": nc.number}),
            (address("unlink", link.pk), {"reason": "Duplicate."}),
            (address("action-add"), fields),
            (address("action-edit", action.pk), fields),
            (address("action-remove", action.pk), {"reason": "Superseded."}),
            (
                address("check-plan"),
                {"check_plan": "Read the seal log again.", "check_from": "2099-01-01"},
            ),
            (address("submit"), {"note": "Reviewed."}),
        ],
        lambda: in_other("submit", note="The proposal is ready for review."),
    )
    waiting = [
        (address("return"), {"reason": "Clarify the inspection."}),
        (address("approve"), {"confirm_password": PASSWORD}),
        (address("reject"), {"note": "Review the seals."}),
    ]
    stale(waiting, lambda: in_other("return", reason="Review the wording."))
    in_other("submit", note="The proposal is ready for review.")
    stale(
        waiting,
        lambda: in_other(
            "approve", confirm_password=PASSWORD, reason="The proposed actions address the cause."
        ),
    )
    open_cases = [
        (address("action-done", action.pk), {"note": "Checked."}),
        (address("action-remove", action.pk), {"reason": "Replaced."}),
    ]
    stale(
        open_cases,
        lambda: _save_in_window(
            other, address("action-edit", action.pk), **fields, reason="Reassigned."
        ),
    )
    stale(
        [(address("action-edit", action.pk), fields)],
        lambda: _save_in_window(
            other, address("action-remove", action.pk), reason="Different method."
        ),
    )
    in_other("action-add", **fields, reason="Include a second inspection.")
    in_other("submit", note="The proposal is ready for review.")
    in_other("approve", confirm_password=PASSWORD, reason="The proposed actions address the cause.")
    opened = capa.actions.get(state=CapaActionState.OPEN)
    _save_in_window(other, address("action-done", opened.pk), note="Inspected.")
    capa_pages.verified(capa, opened, agent)
    in_other("status", status="effectiveness_check", reason="All actions verified.")
    in_other("effectiveness", result="effective", note="Inspection matched.")
    stale(
        [
            (address("close"), {"note": "Reviewed."}),
            (address("effectiveness"), {"result": "effective", "note": "Checked again."}),
            (address("edit"), {"title": "New wording", "reason": "Clarified."}),
        ],
        lambda: in_other("close", note="Checked and complete."),
    )
    stale(
        [(address("reopen"), {"reason": "Repeat issue."})],
        lambda: in_other("reopen", reason="New issue."),
    )


def test_original_owner_cannot_save_after_handover(client, review_capa, agent, lead, tech):
    capa = review_capa
    client.force_login(agent)
    other = _second_client(lead)
    address = _form_address("capa-edit", capa.pk)
    data = nc_controls.PostedControls(client.get(address)).values
    _save_in_window(
        other, _form_address("capa-owner", capa.pk), owner=tech.pk, reason="Transfer to the bench."
    )
    response = client.post(address, {**data, "title": "New title", "reason": "Draft explanation."})
    assert response.status_code == 200
    assert capa_services.STALE in response.text and "Draft explanation." in response.text
    capa.refresh_from_db()
    assert capa.owner == tech and capa.title != "New title"
    assert client.get(address).status_code == 403


def test_nc_capa_forms_drawn_before_nc_closes_and_reopens_stay_stale(
    client, module_on, lead, lead2, agent
):
    from types import SimpleNamespace

    nc = capa_cases.ready_nc(SimpleNamespace(lead=lead, agent=agent))
    capa_services.record_no_capa(
        actor=agent, nc=nc, expected_revision=nc.revision, note="One incident."
    )
    nc.refresh_from_db()
    client.force_login(agent)
    other = _second_client(lead2)
    cases = [
        (_form_address("capa-from-nc", nc.pk), {"title": "Check condition", "problem": "Seal."}),
        (_form_address("capa-decision", nc.pk), {"decision": "not_needed", "note": "Same event."}),
    ]

    def close_and_reopen():
        _save_in_window(other, _form_address("close", nc.pk), note="Checked.")
        _save_in_window(other, _form_address("reopen", nc.pk), reason="Repeated.")

    _check_old_forms(client, cases, close_and_reopen, nc, services.STALE)


@pytest.mark.parametrize("change", ["last_role_removed", "deactivated"])
def test_changed_account_refused_when_it_posts_an_open_form(client, review_capa, agent, change):
    capa = review_capa
    client.force_login(agent)
    address = _form_address("capa-investigation", capa.pk)
    data = nc_controls.PostedControls(client.get(address)).values
    if change == "last_role_removed":
        agent.groups.clear()
    else:
        agent.is_active = False
        agent.save(update_fields=["is_active"])
    result = client.post(address, {**data, "extent": "Check both benches."})
    assert result.status_code in (302, 403)
    capa.refresh_from_db()
    assert capa.extent == "" and capa.revision == int(data["expected_revision"])


@pytest.mark.confirmation
def test_password_changed_after_opening_approval_cannot_sign_with_old_session(
    client, review_capa, lead, agent
):
    capa = review_capa
    capa_pages.investigate(capa, agent)
    capa_pages.add(capa, agent)
    capa.refresh_from_db()
    plan_check_for(agent, capa)
    capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
    )
    client.force_login(lead)
    address = _form_address("capa-approve", capa.pk)
    data = nc_controls.PostedControls(client.get(address)).values
    assert kept.FIELD not in data
    lead.set_password(token_urlsafe())
    lead.save(update_fields=["password"])
    response = client.post(address, {**data, "confirm_password": PASSWORD})
    assert response.status_code == 302 and "login" in response["Location"]
    assert not PlanApproval.objects.filter(capa=capa).exists()


def test_obsolete_list_values_are_refused_and_saved_historical_values_still_work(
    client, review_capa, lead, agent
):
    capa = review_capa
    other = _second_client(lead)
    client.force_login(agent)
    lists = _form_address("capa-settings")
    investigation = _form_address("capa-investigation", capa.pk)
    _save_in_window(other, lists, risk_levels="Low\nHigh", root_cause_methods="Interview\nSurvey")
    _save_in_window(
        client,
        investigation,
        reason="Record the interview.",
        risk_level="Low",
        root_cause_method="Interview",
    )
    drawn = nc_controls.PostedControls(client.get(investigation)).values
    _save_in_window(
        other,
        lists,
        reason="Apply the updated risk procedure.",
        risk_levels="Minor",
        root_cause_methods="Review",
    )
    submitted = {
        **drawn,
        "risk_level": "High",
        "root_cause_method": "Survey",
        "extent": "Two benches.",
    }
    result = client.post(investigation, submitted)
    assert result.status_code == 200
    assert {"risk_level", "root_cause_method"} <= set(result.context["form"].errors)
    assert "Two benches." in result.text
    capa.refresh_from_db()
    assert (capa.risk_level, capa.root_cause_method, capa.extent) == ("Low", "Interview", "")
    _save_in_window(
        client, investigation, reason="Record the affected benches.", extent="Two benches."
    )
    capa.refresh_from_db()
    assert (capa.risk_level, capa.root_cause_method, capa.extent) == (
        "Low",
        "Interview",
        "Two benches.",
    )


def test_session_limited_typing_restores_the_old_version_after_closure(
    client, review_capa, lead, lead2, agent
):
    capa = review_capa
    capa, action = capa_pages.approved(capa, agent, lead)
    other = _second_client(lead)
    _save_in_window(other, _form_address("capa-action-done", capa.pk, action.pk), note="Inspected.")
    capa_pages.verified(capa, action, lead2)
    _save_in_window(
        other,
        _form_address("capa-status", capa.pk),
        status="effectiveness_check",
        reason="All actions verified.",
    )
    _save_in_window(
        other, _form_address("capa-effectiveness", capa.pk), result="effective", note="Passed."
    )
    address = _form_address("capa-investigation", capa.pk)
    client.force_login(agent)
    drawn = nc_controls.keep_page(
        client, agent, client.get(address), {"extent": "Review both sites."}
    )
    _save_in_window(_second_client(lead2), _form_address("capa-close", capa.pk), note="Effective.")
    returned = client.get(address)
    fields = nc_controls.PostedControls(returned).values
    assert returned.context["kept"]["changed"] == "changed"
    assert fields["expected_revision"] == drawn["expected_revision"]
    assert fields["extent"] == "Review both sites."
    response = client.post(address, fields)
    assert response.status_code == 200 and capa_services.STALE in response.text
    capa.refresh_from_db()
    assert capa.extent != "Review both sites."


# Adapted (coordinator): a documented limit, not changed. What a session limit keeps is what a
# person typed (accounts.kept): a form whose only typed box is blank is not kept, a choice included.
# The CAPA help says so, as the nonconformance forms' help does.
@pytest.mark.xfail(
    strict=True, reason="Documented limit: a choice alone is not kept (accounts.kept)."
)
@pytest.mark.parametrize("name,field", [("capa-status", "status"), ("capa-owner", "owner")])
def test_session_limit_keeps_the_choice_when_the_optional_reason_is_blank(
    client, review_capa, lead, tech, name, field
):
    address = _form_address(name, review_capa.pk)
    client.force_login(lead)
    controls = nc_controls.PostedControls(client.get(address))
    value = "investigating" if field == "status" else str(tech.pk)
    assert {field, "reason"} <= set(controls.keep_names)
    nc_typing.end_open(lead)
    nc_typing.send(client, controls.values[kept.FIELD], {field: value, "reason": ""})
    client.force_login(lead)
    returned = client.get(address)
    assert nc_controls.PostedControls(returned).values.get(field) == value


def test_session_limit_identifies_the_first_list_revision_when_another_supervisor_saved(
    client, module_on, lead, lead2
):
    client.force_login(lead)
    other = _second_client(lead2)
    address = _form_address("capa-settings")
    original = nc_controls.keep_page(client, lead, client.get(address), {"risk_levels": "Minor"})
    # Adapted (coordinator): an unsaved list is revision 1, as a record's revisions start at 1.
    assert original["expected_revision"] == "1"
    _save_in_window(other, address, risk_levels="Routine")
    result = client.get(address)
    returned = nc_controls.PostedControls(result).values
    assert returned["expected_revision"] == "1" and returned["risk_levels"] == "Minor"
    refused = client.post(address, returned)
    assert "The CAPA lists changed after you opened this page" in refused.text
    assert CapaSettings.objects.get().risk_levels == ["Routine"]
    assert "This record changed after you typed it" in result.text


def test_refused_status_save_offers_only_moves_from_the_displayed_status(
    client, review_capa, lead, agent
):
    capa, _ = capa_pages.approved(review_capa, agent, lead)
    client.force_login(agent)
    address = _form_address("capa-status", capa.pk)
    data = nc_controls.PostedControls(client.get(address)).values
    refused = client.post(address, {**data, "status": "effectiveness_check"})
    assert refused.status_code == 200
    assert "Finish its open actions first" in refused.text
    assert {value for value, _ in refused.context["form"].fields["status"].choices} == {
        "effectiveness_check"
    }


# Adapted (coordinator): a documented limit that predates this change (the nonconformance action
# form's case is a strict xfail in nonconformance/tests/test_review_kept_typing_nonconformance.py):
# a person given back by kept typing is checked when the form is saved, not when it is drawn.
@pytest.mark.xfail(
    strict=True, reason="Documented limit: the person is checked at saving (accounts.kept)."
)
def test_restored_action_person_is_omitted_after_losing_their_last_staff_role(
    client, review_capa, agent, tech
):
    client.force_login(agent)
    address = _form_address("capa-action-add", review_capa.pk)
    typed = {"description": "Inspect the seals.", "owner": str(tech.pk)}
    nc_controls.keep_page(client, agent, client.get(address), typed)
    tech.groups.clear()
    returned = client.get(address)
    values = nc_controls.PostedControls(returned).values
    assert values["description"] == typed["description"]
    assert not values.get("owner") and returned.context["kept"]["missed"]


def test_unlink_form_for_a_closed_nc_cannot_clear_a_newly_reopened_nc_decision(
    client, review_capa, agent, lead, lead2
):
    from types import SimpleNamespace

    capa = review_capa
    nc = capa_cases.ready_nc(SimpleNamespace(lead=lead, agent=agent))
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        nc=nc,
    )
    other = _second_client(lead2)
    _save_in_window(other, _form_address("close", nc.pk), note="Check complete.")
    client.force_login(lead)
    address = _form_address("capa-unlink", capa.pk, link.pk)
    before = client.get(address)
    assert before.context["link"].nonconformance.is_closed
    data = nc_controls.PostedControls(before).values
    _save_in_window(other, _form_address("reopen", nc.pk), reason="Repeated seal issue.")
    assert services.capa_decision_of(nc) == "needed"
    response = client.post(address, {**data, "reason": "Remove historical association."})
    link.refresh_from_db()
    assert (response.status_code, link.removed_at is None, services.capa_decision_of(nc)) == (
        200,
        True,
        "needed",
    )


# Record integrity, upgrades, demo data and audit history


@pytest.mark.django_db(transaction=True)
def test_migration_0004_preserves_open_and_closed_records(module_on, lead, agent):
    prior = [("nonconformance", "0003_links_and_relations")]
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    # Set up both histories while the tables used by today's services are available.
    users = SimpleNamespace(lead=lead, agent=agent)
    waiting = ready_nc(users)
    to_close = ready_nc(users)
    try:
        old = MigrationExecutor(connection).migrate(prior).apps
        assert Capa._meta.db_table not in connection.introspection.table_names()
        records = old.get_model("nonconformance", "Nonconformance").objects
        events = old.get_model("core", "AuditEvent").objects
        closed = records.get(pk=to_close.pk)
        # Recreate the pre-0004 closing, including its attributed event, at the old schema.
        closed.status = "closed"
        closed.closed_at = timezone.now()
        closed.closed_by_id = lead.pk
        closed.closure_note = "Checked under the earlier workflow."
        closed.save()
        events.create(
            actor_id=lead.pk,
            action="nonconformance.closed",
            object_type="nonconformance.nonconformance",
            object_id=str(closed.pk),
            before={"status": "verification"},
            after={"status": "closed"},
        )
        old_records = list(records.order_by("pk").values())
        old_events = list(events.order_by("pk").values())
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert list(Nonconformance.objects.order_by("pk").values()) == [
        dict(row, laboratory_id=None, notice_evidence_id=None) for row in old_records
    ]
    assert list(AuditEvent.objects.order_by("pk").values()) == old_events
    assert not NonconformanceCapaDecision.objects.exists()
    assert not CapaSettings.objects.exists()
    with pytest.raises(ValidationError, match="Record whether a CAPA is needed"):
        services.close(actor=lead, nc=waiting, expected_revision=waiting.revision, note="Reviewed")
    capa_services.record_no_capa(
        actor=agent, nc=waiting, expected_revision=waiting.revision, note="An isolated deviation."
    )
    waiting.refresh_from_db()
    closed_again = services.close(
        actor=lead, nc=waiting, expected_revision=waiting.revision, note="Reviewed"
    )
    assert closed_again.status == "closed" and closed_again.pk == waiting.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("remaining", ["capa", "decision", "settings"])
def test_each_kind_of_remaining_record_blocks_reversal(module_on, lead, agent, remaining):
    if remaining == "capa":
        saved = capa_services.raise_capa(
            actor=lead, title="Review", problem="A delay", origin="trend"
        )
    elif remaining == "decision":
        nc = make_nc(SimpleNamespace(lead=lead, agent=agent))
        saved = capa_services.record_no_capa(
            actor=agent, nc=nc, expected_revision=nc.revision, note="Isolated incident."
        )
    else:
        saved = capa_services.save_settings(
            reason="Align the lists with the revised procedure.",
            actor=lead,
            expected_revision=1,
            risk_levels="Minor",
            root_cause_methods="Timeline",
        )
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(DatabaseError, match="CAPA records exist"):
            MigrationExecutor(connection).migrate([("nonconformance", "0003_links_and_relations")])
    finally:
        # Reversing 0005 committed before 0004 refused: bring the schema forward again.
        MigrationExecutor(connection).migrate(leaves)
    assert ("nonconformance", "0004_capa") in MigrationExecutor(
        connection
    ).loader.applied_migrations
    assert type(saved).objects.filter(pk=saved.pk).exists()


def test_revision_with_another_capas_intact_signature_fails_the_record_check(module_on, lead):
    first, second = [
        capa_services.raise_capa(actor=lead, title=title, problem="A delay", origin="trend")
        for title in ("North route", "South route")
    ]
    signature = signoffs.sign(
        signer=lead,
        meaning="approved",
        record_type="nonconformance.capa",
        record_id=first.pk,
        facts={"capa": {"id": first.pk, "number": first.number}, "plan_revision": 1, "actions": []},
    )
    assert signoffs.intact(signature)
    # The revision points to a sign-off by numeric id. Model a stored cross-reference error.
    PlanApproval.objects.create(capa=second, number=1, sign_off_id=signature.pk)
    [revision] = capa_selectors.approvals(second)
    assert not revision.intact
    assert not revision.signed


@pytest.mark.parametrize("incomplete", ["effectiveness", "completion", "closing"])
def test_database_requires_the_evidence_for_a_recorded_state(module_on, lead, agent, incomplete):
    capa = capa_services.raise_capa(
        actor=lead, title="Review", problem="A delay", origin="trend", owner=agent
    )
    if incomplete == "effectiveness":
        with pytest.raises(IntegrityError), transaction.atomic():
            Capa.objects.filter(pk=capa.pk).update(
                effectiveness="effective",
                effectiveness_checked_by=lead,
                effectiveness_checked_at=None,
                effectiveness_note="Checked all three runs.",
            )
    elif incomplete == "completion":
        action = capa_services.add_action(
            reason="Address the cause found in the review.",
            actor=lead,
            capa=capa,
            expected_revision=capa.revision,
            kind="corrective",
            owner=agent,
            description="Update the route.",
            due_on=timezone.localdate(),
            done_when="New route recorded.",
        )
        with pytest.raises(IntegrityError), transaction.atomic():
            CapaAction.objects.filter(pk=action.pk).update(
                state="done",
                approved_in=1,
                finished_by=agent,
                finished_at=timezone.now(),
                finish_note="",
            )
    else:
        with pytest.raises(IntegrityError), transaction.atomic():
            Capa.objects.filter(pk=capa.pk).update(
                status="closed", closed_by=lead, closed_at=timezone.now(), closure_note=""
            )


@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_demonstration_capas_survive_a_second_seed_and_reset_restores_their_history(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", stdout=StringIO())
    tracked = (
        Capa,
        CapaAction,
        CapaActionExtension,
        CapaLink,
        PlanApproval,
        CapaSettings,
        NonconformanceCapaDecision,
        SignOff,
        AuditEvent,
    )

    def state():
        return [list(model.objects.order_by("pk").values()) for model in tracked]

    original = state()
    call_command("seed_demo", stdout=StringIO())
    assert state() == original

    def check_story():
        pairs = CapaLink.objects.filter(removed_at__isnull=True).values_list(
            "capa__number", "nonconformance__number"
        )
        # The third: the recurrence story's closed CAPA and its record (seed_recurrence).
        assert set(pairs) == {
            ("CAPA-000001", "NC-000002"),
            ("CAPA-000002", "NC-000001"),
            ("CAPA-000003", "NC-000005"),
        }
        courier = Capa.objects.get(number="CAPA-000001")
        [approval] = capa_selectors.approvals(courier)
        assert approval.intact and approval.sign_off.signer_username == "demo_supervisor"
        assert approval.signed["record"]["plan_revision"] == courier.approved_revision == 1
        assert sorted(courier.actions.values_list("state", flat=True)) == [
            "open",
            "open",
            "verified",
        ]
        assert sorted(
            CapaActionExtension.objects.filter(action__capa=courier).values_list("state", flat=True)
        ) == ["asked", "granted"]
        assert Capa.objects.get(number="CAPA-000002").status == "investigating"
        assert NonconformanceCapaDecision.objects.get(nonconformance__number="NC-000003").note
        assert CapaSettings.objects.get().risk_levels == ["Low", "Medium", "High"]
        return courier

    courier = check_story()
    capa_services.unlink_nonconformance(
        actor=courier.raised_by,
        capa=courier,
        expected_revision=courier.revision,
        link=courier.nonconformance_links.get(),
        reason="Review reset example.",
    )
    call_command("reset_demo", interactive=False, stdout=StringIO())
    check_story()
    assert not AuditEvent.objects.filter(reason="Review reset example.").exists()


def test_link_change_histories_show_the_other_record_and_keep_both_event_payloads(
    module_on, lead, agent, client
):
    from django.urls import reverse

    nc = make_nc(SimpleNamespace(lead=lead, agent=agent))
    capa = capa_services.raise_capa(
        actor=lead, title="Route", problem="Repeated delay", origin="trend", owner=agent
    )
    no_capa_reason = "Single delivery discrepancy."
    capa_services.record_no_capa(
        actor=agent, nc=nc, expected_revision=nc.revision, note=no_capa_reason
    )
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        nc=nc,
    )
    capa.refresh_from_db()
    reason = "The investigation covers another route."
    capa_services.unlink_nonconformance(
        actor=agent, capa=capa, expected_revision=capa.revision, link=link, reason=reason
    )
    nc.refresh_from_db()
    assert nc.capa_decision.decision == ""
    payload = {"nonconformance_id": nc.pk, "capa_id": capa.pk, "capa_link_id": link.pk}
    events = AuditEvent.objects.filter(actor=agent).order_by("occurred_at", "pk")
    for linked, removed in (
        ("capa.nonconformance_linked", "capa.nonconformance_unlinked"),
        ("nonconformance.capa_linked", "nonconformance.capa_unlinked"),
    ):
        addition = events.get(action=linked)
        removal = events.get(action=removed)
        assert (addition.before, addition.after) == ({}, payload)
        assert (removal.before, removal.after, removal.reason) == (payload, {}, reason)
    decisions = events.filter(
        action__in=["nonconformance.capa_decision_recorded", "nonconformance.capa_decision_cleared"]
    )
    assert list(decisions.values_list("before", "after", "reason")) == [
        ({"capa_decision": ""}, {"capa_decision": "not_needed"}, no_capa_reason),
        (
            {"capa_decision": "not_needed"},
            {"capa_decision": "needed"},
            "The plan addresses this incident.",
        ),
        ({"capa_decision": "needed"}, {"capa_decision": ""}, reason),
    ]
    client.force_login(lead)
    for route, item, expected_number in (
        ("detail", nc, capa.number),
        ("capa-detail", capa, nc.number),
    ):
        response = client.get(reverse(f"nonconformance:{route}", args=[item.pk]))
        assert response.status_code == 200
        linked_events = [
            row for row in response.context["history"] if row["detail"] == expected_number
        ]
        assert [row["reason"] for row in linked_events] == [
            "The plan addresses this incident.",
            reason,
        ]
        assert all(row["actor"] == agent for row in linked_events)
        assert reason.encode() in response.content


def test_postgres_history_guards_reject_the_mutation_and_preserve_stored_rows(
    module_on, lead, agent, admin
):
    from nonconformance.tests.test_capa_services import to_implementing

    capa = capa_services.raise_capa(
        actor=admin, owner=agent, title="Route", problem="A recurring delay.", origin="trend"
    )
    users = SimpleNamespace(capa=capa, lead=lead, agent=agent, tech=agent)
    nc = make_nc(users)
    linked = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=lead,
        nc=nc,
        capa=capa,
        expected_revision=capa.revision,
    )
    live = CapaLink.objects.filter(pk=linked.pk)
    original = live.values().get()
    with pytest.raises(DatabaseError, match="cannot be deleted"), transaction.atomic():
        live.delete()
    with pytest.raises(DatabaseError, match="only be removed once"), transaction.atomic():
        live.update(
            added_by=agent,
            removed_by=lead,
            removed_at=timezone.now(),
            removal_reason="Wrong route.",
        )
    assert live.values().get() == original
    capa.refresh_from_db()
    capa_services.unlink_nonconformance(
        actor=lead, capa=capa, expected_revision=capa.revision, link=linked, reason="Wrong route."
    )
    removed = live.values().get()
    with pytest.raises(DatabaseError, match="only be removed once"), transaction.atomic():
        live.update(removal_reason="Different route.")
    assert live.values().get() == removed

    to_implementing(users)
    saved = PlanApproval.objects.filter(capa=capa)
    original = saved.values().get()
    with (
        pytest.raises(DatabaseError, match="Approved plan revisions cannot be changed or deleted"),
        transaction.atomic(),
    ):
        saved.update(number=2)
    with (
        pytest.raises(DatabaseError, match="Approved plan revisions cannot be changed or deleted"),
        transaction.atomic(),
    ):
        saved.delete()
    assert saved.values().get() == original


# Overlapping PostgreSQL transactions


@pytest.fixture
def tx_ctx(module_on, agent, lead, lead2, tech, make_user):
    capa = capa_services.raise_capa(
        actor=make_user("creator", "supervisor"),
        title="Labels",
        problem="Repeat a label check.",
        origin="trend",
        owner=agent,
    )
    return SimpleNamespace(capa=capa, agent=agent, lead=lead, lead2=lead2, tech=tech)


def _commit_while_waiting(first, second):
    """Commit the first change only once PostgreSQL sees the second connection waiting on it."""
    backends = Queue()

    def run_second():
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '12s'")
                cursor.execute("SELECT pg_backend_pid()")
                backends.put(cursor.fetchone()[0])
                return second()
        except ValidationError as error:
            return error
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            first()
            future = pool.submit(run_second)
            pid = backends.get(timeout=10)
            deadline = monotonic() + 10
            while monotonic() < deadline:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                assert not future.done(), "The second operation finished before the first commit."
                sleep(0.01)
            else:
                pytest.fail("PostgreSQL did not observe the two operations waiting on each other.")
        return future.result(timeout=15)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("finishes_first", [True, False])
def test_approval_and_finishing_an_action_use_one_plan_revision(tx_ctx, finishes_first):
    c = tx_ctx
    capa_cases.to_implementing(c)
    waiting = capa_cases.add(c, description="Observe a second shift.")
    submitted = capa_cases.submit(c)

    def approve():
        return capa_services.approve_plan(
            reason="The proposed actions address the cause.",
            actor=c.lead,
            capa=submitted,
            expected_revision=submitted.revision,
        )

    def finish():
        return capa_services.finish_action(
            actor=c.tech,
            capa=submitted,
            expected_revision=submitted.revision,
            action=c.action,
            note="First shift checked.",
        )

    first, second = (finish, approve) if finishes_first else (approve, finish)
    refused = _commit_while_waiting(first, second)
    assert isinstance(refused, ValidationError) and refused.messages == [capa_services.STALE]
    approvals = PlanApproval.objects.filter(capa=c.capa).order_by("number")
    current = capa_cases.fresh(c.capa)
    assert current.revision == submitted.revision + 1
    if finishes_first:
        assert list(approvals.values_list("number", flat=True)) == [1]
        assert current.status == "plan_approval" and current.approved_revision == 1
        assert capa_cases.fresh(c.action).state == "done"
        assert capa_cases.fresh(waiting).state == "planned"
    else:
        assert list(approvals.values_list("number", flat=True)) == [1, 2]
        signature = SignOff.objects.get(pk=approvals.last().sign_off_id)
        assert signoffs.intact(signature)
        facts = signoffs.signed(signature)["record"]
        assert {row["id"]: row["state"] for row in facts["actions"]} == {
            c.action.pk: "open",
            waiting.pk: "planned",
        }
        assert current.status == "implementing" and current.approved_revision == 2
        assert capa_cases.fresh(c.action).state == capa_cases.fresh(waiting).state == "open"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("nc_change", ["close", "no_capa"])
@pytest.mark.parametrize("link_first", [True, False])
def test_capa_link_overlaps_a_nonconformance_change(tx_ctx, nc_change, link_first):
    c = tx_ctx
    nc = capa_cases.ready_nc(c)
    if nc_change == "close":
        capa_cases.no_capa(c, nc)
        nc.refresh_from_db()
    drawn_revision = nc.revision

    def link():
        return capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=c.lead,
            capa=c.capa,
            expected_revision=c.capa.revision,
            nc=nc,
        )

    def change():
        if nc_change == "close":
            return services.close(
                actor=c.lead2, nc=nc, expected_revision=drawn_revision, note="Reviewed."
            )
        return capa_services.record_no_capa(
            actor=c.agent, nc=nc, expected_revision=drawn_revision, note="Isolated occurrence."
        )

    first, second = (link, change) if link_first else (change, link)
    outcome = _commit_while_waiting(first, second)
    nc.refresh_from_db()
    assert CapaLink.objects.filter(capa=c.capa, nonconformance=nc, removed_at=None).count() == 1
    assert capa_cases.fresh(c.capa).revision == c.capa.revision + 1
    if link_first:
        assert isinstance(outcome, ValidationError) and outcome.messages == [services.STALE]
        assert nc.revision == drawn_revision + 1
        assert nc.status == "verification" and capa_cases.decision(nc) == "needed"
    else:
        assert isinstance(outcome, CapaLink)
        assert nc.revision == drawn_revision + 2
        if nc_change == "close":
            assert nc.status == "closed" and capa_cases.decision(nc) == "not_needed"
        else:
            assert nc.status == "verification" and capa_cases.decision(nc) == "needed"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("unlink_first", [True, False])
def test_removing_the_last_link_overlaps_nonconformance_closure(tx_ctx, unlink_first):
    c = tx_ctx
    nc = capa_cases.ready_nc(c)
    link = capa_cases.link_nc(c, nc)
    capa = capa_cases.fresh(c.capa)
    nc.refresh_from_db()
    drawn_revision = nc.revision

    def close():
        return services.close(
            actor=c.lead2, nc=nc, expected_revision=drawn_revision, note="Reviewed."
        )

    def remove():
        return capa_services.unlink_nonconformance(
            actor=c.lead,
            capa=capa,
            expected_revision=capa.revision,
            link=link,
            reason="Wrong trend.",
        )

    first, second = (remove, close) if unlink_first else (close, remove)
    outcome = _commit_while_waiting(first, second)
    assert capa_cases.fresh(link).removed_by_id == c.lead.pk
    assert capa_cases.fresh(capa).revision == capa.revision + 1
    nc.refresh_from_db()
    if unlink_first:
        assert isinstance(outcome, ValidationError) and outcome.messages == [services.STALE]
        assert nc.status == "verification" and capa_cases.decision(nc) == ""
        assert nc.revision == drawn_revision + 1
    else:
        assert isinstance(outcome, CapaLink)
        assert nc.status == "closed" and capa_cases.decision(nc) == "needed"
        assert nc.revision == drawn_revision + 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("from_nc", [True, False])
def test_two_capas_linking_one_open_nonconformance_serialize(tx_ctx, from_nc):
    c = tx_ctx
    nc = capa_cases.make_nc(c)
    other = capa_services.raise_capa(
        actor=c.lead2, title="New check", problem="Evaluate time on bench.", origin="preventive"
    )

    def link_first():
        return capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=c.lead,
            capa=c.capa,
            expected_revision=c.capa.revision,
            nc=nc,
        )

    def link_other():
        if from_nc:
            return capa_services.link_from_nonconformance(
                reason="The plan addresses this incident.",
                actor=c.agent,
                nc=nc,
                expected_revision=nc.revision,
                capa=other,
            )
        return capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=c.lead2,
            capa=other,
            expected_revision=other.revision,
            nc=nc,
        )

    outcome = _commit_while_waiting(link_first, link_other)
    links = set(
        CapaLink.objects.filter(nonconformance=nc, removed_at=None).values_list(
            "capa_id", flat=True
        )
    )
    assert capa_cases.decision(nc) == "needed"
    assert (
        AuditEvent.objects.filter(
            action="nonconformance.capa_decision_recorded", object_id=str(nc.pk)
        ).count()
        == 1
    )
    if from_nc:
        assert isinstance(outcome, ValidationError) and outcome.messages == [services.STALE]
        assert links == {c.capa.pk}
        assert capa_cases.fresh(other).revision == other.revision
        assert capa_cases.fresh(nc).revision == nc.revision + 1
    else:
        assert isinstance(outcome, CapaLink)
        assert links == {c.capa.pk, other.pk}
        assert capa_cases.fresh(other).revision == other.revision + 1
        assert capa_cases.fresh(nc).revision == nc.revision + 2


def test_both_link_entry_points_and_removal_lock_the_existing_capa_before_the_nc(tx_ctx):
    c = tx_ctx
    nc = capa_cases.make_nc(c)
    capa_table = connection.ops.quote_name(c.capa._meta.db_table)
    nc_table = connection.ops.quote_name(nc._meta.db_table)
    locked = []

    def record_row_locks(execute, sql, params, many, query_info):
        if "FOR UPDATE" in sql:
            for table in (capa_table, nc_table):
                if f"FROM {table} " in sql:
                    locked.append(table)
        return execute(sql, params, many, query_info)

    with connection.execute_wrapper(record_row_locks):
        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=c.lead,
            capa=c.capa,
            expected_revision=c.capa.revision,
            nc=nc,
        )
        assert locked == [capa_table, nc_table]
        locked.clear()
        capa_services.unlink_nonconformance(
            actor=c.lead,
            capa=c.capa,
            expected_revision=capa_cases.rev(c),
            link=link,
            reason="First entry checked.",
        )
        assert locked == [capa_table, nc_table]
        locked.clear()
        nc.refresh_from_db()
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=c.agent,
            nc=nc,
            expected_revision=nc.revision,
            capa=c.capa,
        )
        assert locked == [capa_table, nc_table]


# Staff audiences, route methods and record identity


@pytest.fixture
def route_records(module_on, lead, agent, tech, make_user):
    nc_owner = make_user("intake", "account_manager")
    creator = make_user("creator", "supervisor")

    def record(owner):
        n = services.raise_nonconformance(
            actor=agent,
            title="Example finding",
            description="A tray label faded.",
            source="other",
            severity="minor",
        )
        return services.set_owner(
            reason="Assign someone to investigate.",
            actor=lead,
            nc=n,
            expected_revision=n.revision,
            owner=owner,
        )

    def plan(title, stage):
        c = capa_services.raise_capa(
            actor=creator, title=title, problem="Tray labels fade.", origin="trend", owner=agent
        )
        investigate(c, agent)
        a = add(c, agent, owner=tech)
        plan_check_for(agent, c)
        if stage != "draft":
            capa_services.submit_plan(
                note="The proposed plan is ready for review.",
                actor=agent,
                capa=c,
                expected_revision=fresh(c).revision,
            )
        if stage in ("working", "check", "closed"):
            capa_services.approve_plan(
                reason="The proposed actions address the cause.",
                actor=lead,
                capa=c,
                expected_revision=fresh(c).revision,
            )
        if stage in ("check", "closed"):
            capa_services.finish_action(
                actor=tech,
                capa=c,
                expected_revision=fresh(c).revision,
                action=a,
                note="Bench log complete.",
            )
            capa_services.verify_action(
                note="The evidence confirms completion.",
                actor=agent,
                capa=c,
                expected_revision=fresh(c).revision,
                action=a,
                result="verified",
            )
            capa_services.change_status(
                reason="Move to the next stage of the investigation.",
                actor=agent,
                capa=c,
                expected_revision=fresh(c).revision,
                status="effectiveness_check",
            )
            capa_services.record_effectiveness(
                actor=agent,
                capa=c,
                expected_revision=fresh(c).revision,
                result="effective",
                note="Labels remained legible.",
            )
        if stage == "closed":
            capa_services.close(
                actor=lead, capa=c, expected_revision=fresh(c).revision, note="Checks complete."
            )
        return fresh(c), fresh(a)

    draft, planned = plan("Draft", "draft")
    pending, _ = plan("Awaiting approval", "pending")
    working, opened = plan("Approved", "working")
    check, _ = plan("Checked", "check")
    closed, _ = plan("Closed", "closed")
    linked, target, source = record(agent), record(agent), record(nc_owner)
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=lead,
        capa=draft,
        expected_revision=draft.revision,
        nc=linked,
    )
    draft.refresh_from_db()
    return nc_owner, draft, planned, pending, working, opened, check, closed, target, source, link


def route_cases(records, agent, tech):
    nc_owner, draft, planned, pending, working, opened, check, closed, target, source, link = (
        records
    )
    read = {"owner", "person", "nc_owner", "lead", "admin", "reader"}
    supervisor = {"lead", "admin"}
    writer = supervisor | {"owner"}
    nc_writer = supervisor | {"nc_owner"}
    task = dict(
        kind="correction",
        description="Revise the label test.",
        owner=tech.pk,
        due_on=(timezone.localdate() + timedelta(days=2)).isoformat(),
        done_when="Review recorded.",
    )
    cases = []

    def form(name, roles, row=None, child=None, **data):
        args = [row.pk] if row else []
        if child:
            args.append(child.pk)
        if row:
            data["expected_revision"] = row.revision
        url = reverse(f"nonconformance:capa-{name}", args=args)
        cases.append((name, url, roles, data))

    form("list", read)
    form("detail", read, draft)
    form("action-list", read)
    form(
        "settings", read, expected_revision=1, risk_levels="Minimal", root_cause_methods="Interview"
    )
    form(
        "create",
        supervisor,
        title="Tray label change",
        problem="A printed character fades.",
        origin="preventive",
        owner=agent.pk,
    )
    form(
        "from-nc",
        nc_writer,
        source,
        reason="The issue recurred.",
        title="Tray label change",
        problem="A printed character fades.",
    )
    form("decision", nc_writer, source, decision="not_needed", note="The label has been replaced.")
    form(
        "edit",
        writer,
        draft,
        title="Draft revised",
        problem=draft.problem,
        origin=draft.origin,
        reason="Correct the heading.",
    )
    form("owner", supervisor, draft, owner=tech.pk, reason="Transfer to the bench.")
    form("status", writer, draft, status="investigating", reason="Review started.")
    form(
        "investigation",
        writer,
        draft,
        reason="Document the printer review.",
        extent="The tray label printer.",
        root_cause="Ink faded.",
    )
    form("link", writer, draft, number=target.number, reason="Both labels faded.")
    # Adapted (coordinator): the removal form also carries the nonconformance's revision.
    form(
        "unlink",
        writer,
        draft,
        link,
        reason="The issue was unrelated.",
        nc_revision=link.nonconformance.revision,
    )
    form("action-add", writer, draft, reason="Prevent fading.", **task)
    form("action-edit", writer, draft, planned, **task, reason="Revise description.")
    form("action-remove", writer, draft, planned, reason="Duplicate task.")
    form("action-done", writer | {"person"}, working, opened, note="Tray label replaced.")
    form(
        "check-plan",
        writer,
        draft,
        check_plan="Read the label printer log for two weeks.",
        reason="Confirm the new labels remain legible.",
        check_from=(timezone.localdate() + timedelta(days=3)).isoformat(),
    )
    form("submit", writer, draft, note="Ready for review.")
    form("return", writer, pending, reason="Revise the evidence.")
    # Adapted (coordinator): the approval form carries the checksum of what the page shows, the
    # signer included: added per signer in the test below (approval_payload).
    form(
        "approve",
        supervisor,
        pending,
        confirm_password=PASSWORD,
        reason="The proposed actions address fading.",
    )
    form("reject", supervisor, pending, note="Please amend the proposed date.")
    form("effectiveness", writer, check, result="not_effective", note="One label failed.")
    # Adapted (coordinator): the closing form carries the checksum of what its page shows to the
    # signer and the password: added per signer in the test below (closing_payload).
    form("close", supervisor, check, note="Closed after inspection.")
    form("reopen", supervisor, closed, reason="A label faded again.")
    return cases


def approval_payload(pending, signer, payload):
    """Adapted (coordinator): the approval form's checksum of what its page shows to `signer`."""
    pending.refresh_from_db()
    facts = capa_services.signed_facts(
        pending, capa_services.plan_actions(pending), pending.approved_revision + 1
    )
    from tests.signing_helpers import signing_data

    return {
        **payload,
        **signing_data(signer, PASSWORD),
        "shown_digest": capa_services.facts_digest(facts, signer),
    }


def closing_payload(check, signer, payload):
    """Adapted (coordinator): the closing form's checksum of what its page shows to `signer`, and
    the password entered to sign."""
    check.refresh_from_db()
    digest = signing.facts_digest(capa_services.closing_facts(check), signer)
    from tests.signing_helpers import signing_data

    return {
        **payload,
        **signing_data(signer, PASSWORD),
        "shown_digest": digest,
        "confirm_password": PASSWORD,
    }


def route_snapshot():
    return (
        list(Capa.objects.order_by("pk").values_list("pk", "revision")),
        list(Nonconformance.objects.order_by("pk").values_list("pk", "revision")),
        list(CapaAction.objects.order_by("pk").values_list("pk", "state")),
        list(CapaLink.objects.order_by("pk").values_list("pk", "removed_at")),
        PlanApproval.objects.count(),
        capa_services.current_settings().revision,
        AuditEvent.objects.filter(object_type__startswith="nonconformance.").count(),
    )


@pytest.mark.parametrize("disabled", [False, True], ids=["enabled", "disabled"])
@pytest.mark.parametrize(
    "audience",
    [
        "anonymous",
        "no_role",
        "portal",
        "inactive",
        "jobs",
        "owner",
        "person",
        "nc_owner",
        "reader",
        "lead",
        "admin",
    ],
)
def test_every_capa_address_checks_role_and_method(
    client, route_records, audience, disabled, agent, tech, lead, admin, no_role, portal, make_user
):
    people = dict(
        owner=agent,
        person=tech,
        nc_owner=route_records[0],
        reader=make_user("read-only", "client_services"),
        lead=lead,
        admin=admin,
        no_role=no_role,
        portal=portal,
        inactive=make_user("inactive-person", "supervisor", is_active=False),
        jobs=system_account(),
    )
    if audience in people:
        client.force_login(people[audience])
    if disabled:
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    before = route_snapshot()
    problems = []
    for name, url, roles, payload in route_cases(route_records, agent, tech):
        if name in ("approve", "reject") and audience in people:
            payload = approval_payload(route_records[3], people[audience], payload)
        if name == "close" and audience in people:
            payload = closing_payload(route_records[6], people[audience], payload)
        for method in ("get", "head", "post"):
            allowed = audience in roles
            if name == "settings" and method == "post":
                allowed = audience in ("lead", "admin")
            if disabled:
                expected = 404
            elif audience in ("anonymous", "inactive", "jobs"):
                expected = 302
            elif not allowed:
                expected = 403
            elif method == "post" and name not in ("list", "detail", "action-list"):
                expected = 302
            else:
                expected = 200
            # Each successful save runs through its normal service and is rolled back so the
            # next request tests exactly the original record and revision.
            with transaction.atomic():
                resp = (
                    getattr(client, method)(url, payload)
                    if method == "post"
                    else getattr(client, method)(url)
                )
                if method == "get" and name in ("approve", "reject", "close") and expected == 200:
                    payload["history_boundary"] = resp.context["form"]["history_boundary"].value()
                if resp.status_code != expected:
                    detail = (
                        resp.context["form"].errors.as_text()
                        if resp.context
                        and "form" in resp.context
                        and resp.context["form"] is not None
                        else ""
                    )
                    problems.append((method, name, resp.status_code, expected, detail))
                elif (
                    not disabled
                    and audience in ("anonymous", "inactive", "jobs")
                    and "login" not in resp.url
                ):
                    problems.append((method, name, resp.url))
                if method == "post" and (not allowed or disabled):
                    assert route_snapshot() == before, (audience, name)
                transaction.set_rollback(True)
    assert not problems, problems


def test_record_and_child_addresses_resolve_only_the_named_record(
    client, route_records, agent, lead, tech
):
    _, draft, planned, _, working, opened, _, _, target, _, link = route_records
    client.force_login(lead)
    before = route_snapshot()
    missing = 899999
    cases = route_cases(route_records, agent, tech)
    no_parent = {"list", "action-list", "settings", "create"}
    child_routes = {"action-edit", "action-remove", "action-done", "unlink"}
    for name, _, _, payload in cases:
        if name in no_parent:
            continue
        children = [planned.pk] if name in child_routes else []
        invalid_ids = [[missing, *children]]
        if name in child_routes:
            invalid_ids.extend(
                [
                    [draft.pk, missing],
                    [working.pk, link.pk] if name == "unlink" else [draft.pk, opened.pk],
                ]
            )
        for ids in invalid_ids:
            url = reverse(f"nonconformance:capa-{name}", args=ids)
            for method in ("get", "head", "post"):
                response = (
                    getattr(client, method)(url, payload)
                    if method == "post"
                    else getattr(client, method)(url)
                )
                assert response.status_code == 404, (method, url)
    assert route_snapshot() == before


def test_removed_actions_and_links_cannot_be_worked_again(client, route_records, agent, tech, lead):
    _, draft, planned, _, _, _, _, _, _, _, link = route_records
    capa_services.remove_action(
        actor=lead,
        capa=draft,
        expected_revision=draft.revision,
        action=planned,
        reason="Retired step.",
    )
    capa_services.unlink_nonconformance(
        actor=lead,
        capa=draft,
        expected_revision=fresh(draft).revision,
        link=link,
        reason="Different investigation.",
    )
    draft.refresh_from_db()
    before = route_snapshot()
    client.force_login(lead)
    for name, item in (
        ("action-edit", planned),
        ("action-remove", planned),
        ("action-done", planned),
        ("unlink", link),
    ):
        url = reverse(f"nonconformance:capa-{name}", args=[draft.pk, item.pk])
        for method in ("get", "head"):
            response = getattr(client, method)(url)
            assert response.status_code == 302 and response.url == reverse(
                "nonconformance:capa-detail", args=[draft.pk]
            )
        payload = {
            "expected_revision": draft.revision,
            "reason": "Tidy the plan.",
            "note": "Checked.",
            "description": "Changed.",
            "kind": "corrective",
            "owner": tech.pk,
            "due_on": timezone.localdate().isoformat(),
            "done_when": "Complete.",
        }
        response = client.post(url, payload)
        assert response.status_code in (200, 404) and route_snapshot() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("other_change", ["return", "investigation"])
@pytest.mark.parametrize("approval_first", [True, False])
def test_approval_and_a_change_to_the_submitted_plan_serialize(
    tx_ctx, other_change, approval_first
):
    submitted = capa_cases.to_plan_approval(tx_ctx)
    revision = submitted.revision

    def approve():
        return capa_services.approve_plan(
            reason="The proposed actions address the cause.",
            actor=tx_ctx.lead,
            capa=submitted,
            expected_revision=revision,
        )

    def revise():
        if other_change == "return":
            return capa_services.return_plan(
                actor=tx_ctx.agent,
                capa=submitted,
                expected_revision=revision,
                reason="Review the scope before signing.",
            )
        return capa_services.record_investigation(
            reason="Record the findings of the review.",
            actor=tx_ctx.agent,
            capa=submitted,
            expected_revision=revision,
            extent="Checked all shifts.",
            risk_level="",
            risk_reasoning="",
            root_cause="Change in the handover procedure.",
            root_cause_method="",
        )

    first, second = (approve, revise) if approval_first else (revise, approve)
    refused = _commit_while_waiting(first, second)
    assert isinstance(refused, ValidationError) and refused.messages == [capa_services.STALE]
    current = capa_cases.fresh(submitted)
    assert current.revision == revision + 1
    if approval_first:
        signed = _signoff_for_revision(current, 1)
        assert signoffs.intact(signed)
        assert signoffs.signed(signed)["record"]["capa"]["root_cause"] == submitted.root_cause
        assert current.status == "implementing"
    else:
        assert not PlanApproval.objects.filter(capa=current).exists()
        if other_change == "return":
            assert current.status == "investigating"
        else:
            assert current.status == "plan_approval"
            assert current.root_cause == "Change in the handover procedure."


def test_overdue_lists_use_open_actions_and_a_strictly_past_due_date(
    client, review_capa, lead, agent, tech, monkeypatch
):
    today = timezone.localdate()
    yesterday = today - timedelta(days=1)
    capa_pages.investigate(review_capa, agent)
    with monkeypatch.context() as earlier:
        earlier.setattr(timezone, "localdate", lambda: yesterday)
        overdue = capa_pages.add(review_capa, agent, owner=tech, due_on=yesterday)
        due_today = capa_pages.add(review_capa, agent, owner=tech, due_on=today)
        pending = _submit_for_signature(review_capa, agent)
        current = capa_services.approve_plan(
            reason="The proposed actions address the cause.",
            actor=lead,
            capa=pending,
            expected_revision=pending.revision,
        )
        planned = capa_pages.add(current, agent, owner=tech, due_on=yesterday)
    client.force_login(tech)

    def ids(route, show):
        response = client.get(reverse(f"nonconformance:{route}"), {"show": show})
        return {row.pk for row in response.context["page_obj"]}

    assert ids("capa-action-list", "overdue") == {overdue.pk}
    assert ids("capa-list", "overdue") == {current.pk}
    assert ids("capa-action-list", "mine") == {overdue.pk, due_today.pk, planned.pk}
    current.refresh_from_db()
    capa_services.finish_action(
        actor=tech,
        capa=current,
        expected_revision=current.revision,
        action=overdue,
        note="Checked.",
    )
    assert not ids("capa-action-list", "overdue")
    assert not ids("capa-list", "overdue")
    assert ids("capa-action-list", "mine") == {due_today.pk, planned.pk}
    assert ids("capa-list", "mine") == {current.pk}


def test_the_pending_plan_offers_approval_to_the_supervisor_and_return_to_the_owner(
    client, review_capa, agent, lead
):
    capa_pages.investigate(review_capa, agent)
    capa_pages.add(review_capa, agent)
    capa = _submit_for_signature(review_capa, agent)
    detail = reverse("nonconformance:capa-detail", args=[capa.pk])
    approval = reverse("nonconformance:capa-approve", args=[capa.pk])
    return_plan = reverse("nonconformance:capa-return", args=[capa.pk])
    client.force_login(lead)
    owner_client = _second_client(agent)
    supervisor_html = client.get(detail).text
    owner_html = owner_client.get(detail).text
    assert f'href="{approval}"' in supervisor_html
    assert f'href="{approval}"' not in owner_html
    assert f'href="{return_plan}"' in owner_html
    assert owner_client.get(approval).status_code == 403


def test_product_retention_description_accounts_for_a_restored_capa_draft(
    client, review_capa, agent
):
    from pathlib import Path

    from django.conf import settings

    url = reverse("nonconformance:capa-investigation", args=[review_capa.pk])
    client.force_login(agent)
    nc_controls.keep_page(client, agent, client.get(url), {"extent": "Check the afternoon shift."})
    restored = nc_controls.PostedControls(client.get(url))
    assert restored.values["extent"] == "Check the afternoon shift."

    product = (Path(settings.BASE_DIR) / "docs/product.md").read_text()
    session_section = product.partition("Pages warn 2 minutes")[2].partition("\n\n")[0]
    if "typing in any other form are not kept" in session_section:
        assert "CAPA" in session_section, "The exhaustive retention list omits the CAPA form."


def test_nc_close_help_accounts_for_links_added_to_a_closed_record(
    client, review_capa, lead, lead2, agent
):
    import json
    from pathlib import Path

    from django.conf import settings

    actors = SimpleNamespace(lead=lead, lead2=lead2, agent=agent)
    nc = capa_cases.ready_nc(actors)
    capa_cases.no_capa(actors, nc)
    closed = capa_cases.close_nc(actors, nc)
    client.force_login(lead)
    url = reverse("nonconformance:capa-link", args=[review_capa.pk])
    _save_in_window(
        client, url, number=closed.number, reason="This incident shares the same cause."
    )
    closed.refresh_from_db()
    assert closed.status == "closed" and capa_cases.decision(closed) == "not_needed"
    assert CapaLink.objects.filter(
        capa=review_capa, nonconformance=closed, removed_at__isnull=True
    ).exists()

    guide = Path(settings.BASE_DIR) / "docs/pages/nonconformance/close.json"
    tips = json.loads(guide.read_text())["good_to_know"]
    for tip in tips:
        if tip.startswith("A closed record does not change, except"):
            assert "CAPA" in tip, "The list of exceptions omits the link just added."
