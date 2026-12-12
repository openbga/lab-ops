"""Verification regressions for the CAPA approval, history and form changes."""

import json
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils.html import strip_tags

from accounts.tests.test_confirm_identity import account_change
from core import signoffs
from nonconformance import capa_forms, capa_selectors, capa_services, services
from nonconformance.models import (
    CapaActionState,
    CapaLink,
    NonconformanceCapaDecision,
    PlanApproval,
)
from nonconformance.tests import conftest as nc_fixtures
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_services as cases
from nonconformance.tests import test_review_kept_typing_nonconformance as drafts
from nonconformance.tests.conftest import PASSWORD, plan_check_for
from tests import test_review_capa_records as adopted
from tests.test_demo_seed import SHARED

pytestmark = pytest.mark.django_db
agent = nc_fixtures.agent
lead = nc_fixtures.lead
lead2 = nc_fixtures.lead2
module_on = nc_fixtures.module_on
make_user = nc_fixtures.make_user
plain_static_storage = nc_fixtures.plain_static_storage
quick_password_hasher = nc_fixtures.quick_password_hasher
capa = pages.capa


def waiting_form(client, capa, owner, signer):
    pages.investigate(capa, owner)
    pages.add(capa, owner)
    capa.refresh_from_db()
    plan_check_for(owner, capa)
    capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=owner,
        capa=capa,
        expected_revision=capa.revision,
    )
    client.force_login(signer)
    url = reverse("nonconformance:capa-approve", args=[capa.pk])
    response = client.get(url)
    assert response.status_code == 200
    return url, response


def change_account_name(user, administrator, first_name):
    other_window = Client()
    other_window.force_login(administrator)
    response = account_change(other_window, user, first_name=first_name)
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.first_name == first_name


def test_signature_checks_the_signer_name_shown_on_the_form(client, capa, lead, agent, make_user):
    admin = make_user("profile-admin", "admin", is_staff=True, is_superuser=True)
    lead.first_name = "Robin"
    lead.save(update_fields=["first_name"])
    url, drawn = waiting_form(client, capa, agent, lead)
    assert "Robin" in pages.main(drawn).split("<legend>Sign-off</legend>")[1]
    change_account_name(lead, admin, "Rowan")

    response = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(drawn),
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    signatures = signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk)
    actual_names = list(signatures.values_list("signer_name", flat=True))
    assert not actual_names, ("Robin", actual_names)
    assert response.status_code == 200
    assert "Rowan" in pages.main(response)


@pytest.mark.parametrize("restore_old_name", [False, True])
def test_password_validation_redraw_can_sign_only_the_facts_it_now_shows(
    client, capa, lead, agent, make_user, restore_old_name
):
    admin = make_user("profile-admin", "admin", is_staff=True, is_superuser=True)
    old_name = agent.first_name
    url, drawn = waiting_form(client, capa, agent, lead)
    change_account_name(agent, admin, "Morgan")
    response = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(drawn),
            "confirm_username": lead.username,
            "confirm_password": "",
        },
    )
    assert response.status_code == 200 and not PlanApproval.objects.exists()
    assert "Morgan" in pages.main(response).split("What you sign")[1]
    if restore_old_name:
        change_account_name(agent, admin, old_name)
    retried = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(response),
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    if restore_old_name:
        signatures = signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk)
        actual_names = [
            signoffs.signed(row)["record"]["actions"][0]["person"]["name"] for row in signatures
        ]
        assert not actual_names, ("Morgan", actual_names)
        assert retried.status_code == 200
        return
    assert retried.status_code == 302, retried.context["refused"]
    assert (
        signoffs.signed(signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk).get())["record"][
            "actions"
        ][0]["person"]["name"]
        == "Morgan"
    )


def test_approved_revision_shows_the_actions_state_at_signing(client, capa, agent, lead):
    capa, action = pages.approved(capa, agent, lead)
    signature = signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk).get()
    state = signoffs.signed(signature)["record"]["actions"][0]["state"]
    assert state == CapaActionState.PLANNED and action.state == CapaActionState.OPEN
    client.force_login(agent)
    detail = pages.main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
    disclosure = detail.split("What was signed:", 1)[1].split("</details>", 1)[0]
    assert action.description in unescape(strip_tags(disclosure))
    assert CapaActionState(state).label.lower() in strip_tags(disclosure).lower()


def test_a_restored_removal_reason_stays_bound_to_the_original_nc_revision(
    client, capa, lead, lead2, agent
):
    nc = cases.ready_nc(SimpleNamespace(lead=lead, agent=agent))
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        nc=nc,
    )
    closed = cases.close_nc(SimpleNamespace(lead2=lead2), nc)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    client.force_login(lead)
    drawn = client.get(url)
    assert drawn.context["link"].nonconformance.is_closed
    reason = "Remove the historical cross-reference."
    original = drafts.keep_page(client, lead, drawn, {"reason": reason})
    services.reopen(
        actor=lead2, nc=closed, expected_revision=closed.revision, reason="New observations."
    )
    restored = client.get(url)
    fields = drafts.PostedControls(restored).values
    # Adapted (coordinator): the removal draft is kept under the nonconformance's revision too, so
    # a copy typed before the nonconformance changed is not given back to this form at all.
    assert fields.get("reason", "") == "" and fields["nc_revision"] != original["nc_revision"]
    assert fields["expected_revision"] == original["expected_revision"]
    result = client.post(url, fields)
    link.refresh_from_db()
    assert (result.status_code, link.removed_at is None, services.capa_decision_of(nc)) == (
        200,
        True,
        "needed",
    ), (original["nc_revision"], fields["nc_revision"])


def test_a_status_draft_with_a_reason_restores_the_original_choice_after_a_status_change(
    client, capa, agent, lead
):
    client.force_login(agent)
    url = reverse("nonconformance:capa-status", args=[capa.pk])
    reason = "The bench review has started."
    original = drafts.keep_page(
        client, agent, client.get(url), {"status": "investigating", "reason": reason}
    )
    capa_services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        status="investigating",
    )
    result = client.get(url)
    restored = drafts.PostedControls(result).values
    assert (
        restored["expected_revision"] == original["expected_revision"]
        and restored["reason"] == reason
    )
    assert restored.get("status") == "investigating"


def test_waiting_notice_does_not_report_the_only_changed_action_as_still_open(
    client, capa, lead, agent
):
    capa, action = pages.approved(capa, agent, lead)
    capa_services.update_action(
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
        action=action,
        kind=action.kind,
        description="Recheck after the evening shift.",
        owner=agent,
        due_on=action.due_on,
        done_when=action.done_when,
        reason="Change the observation period.",
    )
    capa.refresh_from_db()
    plan_check_for(agent, capa)
    capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=agent,
        capa=capa,
        expected_revision=capa.revision,
    )
    assert not capa.actions.filter(state="open").exists()
    client.force_login(lead)
    main = pages.main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
    assert "the actions of revision 1 stay open meanwhile" not in main


@pytest.mark.parametrize(
    "route,empty", [("capa-list", "No CAPAs yet"), ("capa-action-list", "No CAPA actions yet")]
)
def test_empty_laboratory_with_a_search_shows_the_documented_empty_state(
    client, module_on, lead, route, empty
):
    client.force_login(lead)
    response = client.get(reverse(f"nonconformance:{route}"), {"q": "afternoon"})
    assert not response.context["has_any"]
    assert empty in pages.main(response)


def test_approval_help_distinguishes_a_link_change_from_an_edit_to_the_linked_nc(
    client, capa, lead, agent
):
    nc = cases.make_nc(SimpleNamespace(lead=lead, agent=agent))
    capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        nc=nc,
    )
    url, drawn = waiting_form(client, capa, agent, lead)
    nc.refresh_from_db()
    services.update_details(
        actor=agent,
        nc=nc,
        expected_revision=nc.revision,
        title="Afternoon incident",
        description=nc.description,
        source=nc.source,
        severity=nc.severity,
        reason="Specify shift.",
    )
    posted = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(drawn),
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    assert posted.status_code == 302 and PlanApproval.objects.filter(capa=capa).exists()
    guide = json.loads(
        (Path(settings.BASE_DIR) / "docs/pages/nonconformance/capa-approve.json").read_text()
    )
    descriptions = [
        item["description"] for section in guide["sections"] for item in section.get("items", [])
    ]
    assert not any(
        "its linked nonconformances changed after the form was drawn" in text
        for text in descriptions
    )


def test_approval_checks_the_revision_number_inside_the_signature(capa, lead, agent):
    # Model a stored cross-reference error involving the right CAPA and the wrong plan revision.
    pages.add(capa, agent)
    facts = capa_services.signed_facts(capa, capa_services.plan_actions(capa), 2)
    signature = signoffs.sign(
        signer=lead,
        meaning="approved",
        record_type=capa_services.SIGNED_RECORD,
        record_id=capa.pk,
        facts=facts,
    )
    PlanApproval.objects.create(capa=capa, number=1, sign_off_id=signature.pk)
    assert signoffs.intact(signature)
    [stored] = capa_selectors.approvals(capa)
    trusted = capa_services.last_signed_actions(capa)
    assert (stored.intact, bool(trusted)) == (False, False), (stored.number, facts["plan_revision"])


def test_another_capas_digest_is_refused_and_a_fresh_reading_signs(client, capa, lead, agent):
    other = capa_services.raise_capa(
        actor=lead, title=capa.title, problem=capa.problem, origin=capa.origin, owner=agent
    )
    url, shown = waiting_form(client, capa, agent, lead)
    _, other_shown = waiting_form(client, other, agent, lead)
    fields = pages.hidden_fields(shown)
    foreign = pages.hidden_fields(other_shown)["shown_digest"]
    assert foreign != fields["shown_digest"]
    refused = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **fields,
            "shown_digest": foreign,
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    assert refused.context["refused"] == capa_services.SIGNED_CHANGED
    assert not PlanApproval.objects.exists()
    retried = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(refused),
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    assert retried.status_code == 302 and PlanApproval.objects.get().capa_id == capa.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("return_plan", [False, True])
def test_service_stale_refusal_redraws_from_one_current_reading(
    client, capa, agent, lead, monkeypatch, return_plan
):
    url, drawn = waiting_form(client, capa, agent, lead)
    fields = pages.hidden_fields(drawn)
    original_check = capa_forms.ApprovePlanForm.check_signing

    def another_save():
        try:
            args = dict(actor=agent, capa=capa, expected_revision=int(fields["expected_revision"]))
            if return_plan:
                capa_services.return_plan(**args, reason="Review another shift.")
            else:
                capa_services.update_details(
                    **args,
                    title="Evening observations",
                    problem=capa.problem,
                    origin=capa.origin,
                    reason="Specify time of day.",
                )
        finally:
            connection.close()

    def save_after_password_check(form):
        valid = original_check(form)
        assert valid
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(another_save).result(timeout=10)
        return valid

    with monkeypatch.context() as patch:
        patch.setattr(capa_forms.ApprovePlanForm, "check_signing", save_after_password_check)
        refused = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **fields,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
    assert refused.context["refused"] == capa_services.STALE
    assert not PlanApproval.objects.exists()
    fresh_fields = pages.hidden_fields(refused)
    assert int(fresh_fields["expected_revision"]) == int(fields["expected_revision"]) + 1
    if return_plan:
        assert refused.context["unavailable"]
        assert 'name="confirm_password"' not in pages.main(refused)
    else:
        assert "Evening observations" in pages.main(refused)
        assert fresh_fields["shown_digest"] != fields["shown_digest"]
        retry = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **fresh_fields,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert retry.status_code == 302
        signature = adopted._signoff_for_revision(capa, 1)
        assert signoffs.signed(signature)["record"]["capa"]["title"] == "Evening observations"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("unlink", [False, True])
@pytest.mark.parametrize("reopen_first", [False, True])
def test_reopen_serializes_with_capa_link_changes(capa, agent, lead, lead2, reopen_first, unlink):
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead, lead2=lead2)
    nc = cases.ready_nc(c)
    if unlink:
        link = cases.link_nc(c, nc)
    else:
        cases.no_capa(c, nc)
    closed = cases.close_nc(c, nc)
    capa.refresh_from_db()

    def reopen():
        return services.reopen(
            actor=lead2, nc=closed, expected_revision=closed.revision, reason="Review the shift."
        )

    def change_link():
        args = dict(actor=lead, capa=capa, expected_revision=capa.revision)
        if unlink:
            return capa_services.unlink_nonconformance(
                **args,
                link=link,
                expected_nc_revision=closed.revision,
                reason="Separate incidents.",
            )
        return capa_services.link_nonconformance(
            reason="The plan addresses this incident.", **args, nc=closed
        )

    first, second = (reopen, change_link) if reopen_first else (change_link, reopen)
    result = adopted._commit_while_waiting(first, second)
    if not reopen_first:
        assert isinstance(result, ValidationError) and result.messages == [services.STALE]
        assert cases.fresh(nc).is_closed
        assert cases.decision(nc) == ("needed" if unlink else "not_needed")
        closed.refresh_from_db()
        reopen()
    elif unlink:
        assert isinstance(result, ValidationError) and nc.number in result.messages[0]
    else:
        assert isinstance(result, CapaLink)
    assert cases.fresh(nc).status == "investigating"
    active = CapaLink.objects.filter(nonconformance=nc, removed_at=None).exists()
    assert active == (reopen_first or not unlink)
    assert cases.decision(nc) == ("needed" if active else "")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("link_first", [True, False])
def test_link_from_nc_serializes_with_closure(capa, lead, agent, lead2, link_first):
    c = SimpleNamespace(lead=lead, agent=agent)
    nc = cases.ready_nc(c)
    cases.no_capa(c, nc)
    nc.refresh_from_db()

    def link():
        return capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            capa=capa,
        )

    def close():
        return services.close(actor=lead2, nc=nc, expected_revision=nc.revision, note="Checked.")

    first, second = (link, close) if link_first else (close, link)
    result = adopted._commit_while_waiting(first, second)
    assert isinstance(result, ValidationError) and result.messages == [services.STALE]
    assert CapaLink.objects.filter(nonconformance=nc, removed_at=None).exists() == link_first
    assert cases.fresh(nc).is_closed == (not link_first)
    assert cases.decision(nc) == ("needed" if link_first else "not_needed")


@pytest.mark.parametrize("linked", [True, False])
def test_close_rejects_both_inconsistent_stored_decisions(capa, agent, lead, lead2, linked):
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead)
    nc = cases.ready_nc(c)
    if linked:
        cases.link_nc(c, nc)
        values = {"decision": "not_needed", "note": "Isolated."}
    else:
        cases.no_capa(c, nc)
        values = {"decision": "needed", "note": ""}
    NonconformanceCapaDecision.objects.filter(nonconformance=nc).update(**values)
    nc.refresh_from_db()
    with pytest.raises(ValidationError, match="a CAPA is linked|none is linked"):
        services.close(actor=lead2, nc=nc, expected_revision=nc.revision, note="Checked.")
    assert cases.fresh(nc).status == "verification"


@pytest.mark.parametrize("field", ["expected_revision", "nc_revision"])
def test_unlink_form_requires_both_revisions(client, capa, agent, lead, field):
    c = SimpleNamespace(capa=capa, lead=lead, agent=agent)
    link = cases.link_nc(c)
    client.force_login(lead)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    fields = pages.hidden_fields(client.get(url))
    del fields[field]
    response = client.post(url, {**fields, "reason": "Separate incidents."})
    assert response.status_code == 200 and cases.fresh(link).removed_at is None


def test_removed_wording_tracks_the_latest_of_four_signed_plans(capa, agent, lead):
    c = SimpleNamespace(capa=capa, agent=agent, tech=agent, lead=lead)
    cases.to_implementing(c)
    action = c.action
    original = action.description

    def reword(description):
        capa_services.update_action(
            actor=agent,
            capa=capa,
            expected_revision=cases.rev(c),
            action=action,
            kind=action.kind,
            description=description,
            owner=agent,
            due_on=action.due_on,
            done_when=action.done_when,
            reason="Revise the observation.",
        )

    def sign():
        cases.submit(c)
        cases.approve(c)

    reword("Observation over two shifts.")
    cases.add(c, description="Keep the daily check.")
    sign()
    reword("Unapproved proposal for three shifts.")
    capa_services.remove_action(
        actor=agent, capa=capa, expected_revision=cases.rev(c), action=action, reason="Ended."
    )
    sign()
    cases.add(c, description="A follow-up.")
    sign()

    revisions = [adopted._signoff_for_revision(capa, n) for n in range(1, 5)]
    assert all(signoffs.intact(row) for row in revisions)
    facts = [signoffs.signed(row)["record"] for row in revisions]
    wordings = [
        next(item["description"] for item in row["actions"] if item["id"] == action.pk)
        for row in facts[:2]
    ]
    assert wordings == [original, "Observation over two shifts."]
    assert [row["removed_since_last_approval"] for row in facts] == [
        [],
        [],
        [{"id": action.pk, "description": wordings[1]}],
        [],
    ]


def test_seed_preserves_existing_custom_capa_lists_and_completes(module_on, lead, monkeypatch):
    lists = capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=lead,
        expected_revision=capa_services.current_settings().revision,
        risk_levels="Routine",
        root_cause_methods="Timeline",
    )
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", stdout=StringIO(), stderr=StringIO())
    lists.refresh_from_db()
    assert lists.risk_levels == ["Routine"] and lists.root_cause_methods == ["Timeline"]


@pytest.mark.parametrize("field", ["closure_note", "finish_note", "effectiveness_note"])
def test_stored_evidence_requires_a_note_with_visible_text(capa, lead, lead2, agent, field):
    c = SimpleNamespace(capa=capa, lead=lead, lead2=lead2, agent=agent, tech=agent)
    cases.to_closed(c)
    record = c.action if field == "finish_note" else capa
    assert getattr(cases.fresh(record), field).strip()
    with pytest.raises(IntegrityError), transaction.atomic():
        type(record).objects.filter(pk=record.pk).update(**{field: "   "})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("unlink_first", [False, True])
def test_close_and_unlink_check_the_revisions_from_both_forms(
    capa, agent, lead, lead2, unlink_first
):
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead)
    nc = cases.ready_nc(c)
    link = cases.link_nc(c, nc)
    nc.refresh_from_db()
    capa.refresh_from_db()

    def unlink():
        return capa_services.unlink_nonconformance(
            actor=lead,
            capa=capa,
            expected_revision=capa.revision,
            expected_nc_revision=nc.revision,
            link=link,
            reason="A separate incident.",
        )

    def close():
        return services.close(actor=lead2, nc=nc, expected_revision=nc.revision, note="Checked.")

    first, second = (unlink, close) if unlink_first else (close, unlink)
    refused = adopted._commit_while_waiting(first, second)
    assert isinstance(refused, ValidationError)
    assert cases.fresh(nc).revision == nc.revision + 1
    assert cases.fresh(capa).revision == capa.revision + int(unlink_first)
    assert (cases.fresh(link).removed_at is not None) == unlink_first
    assert cases.decision(nc) == ("" if unlink_first else "needed")
    assert cases.fresh(nc).is_closed == (not unlink_first)


@pytest.mark.django_db(transaction=True)
def test_nc_link_form_opened_before_close_stays_stale_through_a_concurrent_reopen(
    capa, agent, lead, lead2
):
    c = SimpleNamespace(agent=agent, lead=lead, lead2=lead2)
    nc = cases.ready_nc(c)
    cases.no_capa(c, nc)
    nc.refresh_from_db()
    original_revision = nc.revision
    closed = cases.close_nc(c, nc)

    def reopen():
        return services.reopen(
            actor=lead2, nc=closed, expected_revision=closed.revision, reason="New results."
        )

    def link():
        return capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=agent,
            nc=nc,
            expected_revision=original_revision,
            capa=capa,
        )

    result = adopted._commit_while_waiting(reopen, link)
    assert isinstance(result, ValidationError) and result.messages == [services.STALE]
    assert cases.fresh(nc).status == "investigating" and cases.decision(nc) == "not_needed"
    assert not CapaLink.objects.filter(nonconformance=nc).exists()


def test_unlink_refuses_when_only_the_capa_revision_changes(client, capa, agent, lead):
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead)
    link = cases.link_nc(c)
    client.force_login(lead)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    fields = pages.hidden_fields(client.get(url))
    capa_services.update_details(
        actor=agent,
        capa=capa,
        expected_revision=int(fields["expected_revision"]),
        title="Evening shift",
        problem=capa.problem,
        origin=capa.origin,
        reason="Specify the shift.",
    )
    assert int(fields["nc_revision"]) == cases.fresh(c.nc).revision
    refused = client.post(url, {**fields, "reason": "A separate incident."})
    assert refused.status_code == 200 and capa_services.STALE in pages.main(refused)
    assert cases.fresh(link).removed_at is None


def test_database_requires_the_note_of_an_otherwise_complete_check(capa, agent, lead):
    c = SimpleNamespace(capa=capa, tech=agent, agent=agent, lead=lead)
    cases.to_checked(c)
    with pytest.raises(IntegrityError), transaction.atomic():
        type(capa).objects.filter(pk=capa.pk).update(effectiveness_note="")
