"""Confirmation of the CAPA fixes with real form submissions and synthetic PostgreSQL records."""

from concurrent.futures import ThreadPoolExecutor
from html import unescape
from io import StringIO
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.tests.test_confirm_identity import account_change, sign_in_failures
from core import signoffs
from core.models import SigningAttempts
from nonconformance import capa_forms, capa_selectors, capa_services, services
from nonconformance.models import Capa, CapaLink, CapaSettings, PlanApproval
from nonconformance.tests import conftest as fixtures
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_services as cases
from nonconformance.tests import test_review_kept_typing_nonconformance as drafts
from nonconformance.tests.conftest import PASSWORD, plan_check_for
from tests import test_review_capa_records_verify as previous
from tests.test_demo_seed import SHARED

pytestmark = pytest.mark.django_db
module_on = fixtures.module_on
quick_password_hasher = fixtures.quick_password_hasher
plain_static_storage = fixtures.plain_static_storage
make_user = fixtures.make_user
lead = fixtures.lead
lead2 = fixtures.lead2
agent = fixtures.agent
capa = pages.capa


def displayed_fields(response):
    return drafts.PostedControls(response).values


def test_a_refused_unlink_draft_cannot_adopt_the_reopened_nc_revision(
    client, capa, agent, lead, lead2
):
    c = SimpleNamespace(capa=capa, lead=lead, lead2=lead2, agent=agent)
    nc = cases.ready_nc(c)
    link = cases.link_nc(c, nc)
    closed = cases.close_nc(c, nc)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    client.force_login(lead)
    original = displayed_fields(client.get(url))
    reason = "Remove the historical reference from the closed incident."
    services.reopen(actor=lead2, nc=closed, expected_revision=closed.revision, reason="Follow-up.")
    refused = client.post(url, {**original, "reason": reason})
    assert refused.status_code == 200 and cases.fresh(link).removed_at is None
    assert f"{nc.number} changed after you opened this page" in pages.main(refused)
    assert displayed_fields(refused)["nc_revision"] == original["nc_revision"]
    assert "data-vr-kept-bound" in pages.main(refused)
    drafts.keep_page(client, lead, refused, {})
    restored = displayed_fields(client.get(url))
    result = client.post(url, restored)
    assert (result.status_code, cases.fresh(link).removed_at is None, cases.decision(nc)) == (
        200,
        True,
        "needed",
    ), (restored["reason"], original["nc_revision"], restored["nc_revision"])


def test_the_status_help_describes_the_choices_in_a_restored_stale_form(client, capa, agent, lead):
    url = reverse("nonconformance:capa-status", args=[capa.pk])
    client.force_login(agent)
    reason = "A follow-up check is under way."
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
    restored = client.get(url)
    fields = displayed_fields(restored)
    assert fields["status"] == "investigating" and fields["reason"] == reason
    assert fields["expected_revision"] == original["expected_revision"]
    submitted = client.post(url, fields)
    assert submitted.status_code == 200 and capa_services.STALE in pages.main(submitted)
    assert displayed_fields(submitted)["status"] == fields["status"]
    choices = {v for v, _ in restored.context["form"].fields["status"].choices}
    guide = (Path(settings.BASE_DIR) / "docs/pages/nonconformance/capa-status.json").read_text()
    assert (
        choices <= {"open", fields["status"]}
        or "Offers only the moves allowed from the status shown" not in guide
    ), choices


def test_the_waiting_plan_notice_allows_for_an_open_action_being_finished(
    client, capa, agent, lead
):
    capa, action = pages.approved(capa, agent, lead)
    pages.add(capa, agent, description="Check the next shift.")
    plan_check_for(agent, capa)
    capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=agent,
        capa=capa,
        expected_revision=cases.fresh(capa).revision,
    )
    client.force_login(lead)
    detail = reverse("nonconformance:capa-detail", args=[capa.pk])
    before = pages.main(client.get(detail))
    assert cases.fresh(action).state == "open"
    capa_services.finish_action(
        actor=agent,
        capa=capa,
        expected_revision=cases.fresh(capa).revision,
        action=action,
        note="Log checked.",
    )
    assert cases.fresh(capa).status == "plan_approval" and cases.fresh(action).state == "done"
    assert "its open actions stay open meanwhile" not in pages.main(client.get(detail))
    assert "its open actions stay open meanwhile. It does not change until" not in before


def test_the_product_rule_for_stale_links_accounts_for_both_record_versions(
    client, capa, agent, lead
):
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead)
    nc = cases.make_nc(c)
    client.force_login(agent)
    decision_url = reverse("nonconformance:capa-decision", args=[nc.pk])
    drawn = displayed_fields(client.get(decision_url))
    capa_services.update_details(
        actor=lead,
        capa=capa,
        expected_revision=capa.revision,
        title="Shift observations",
        problem=capa.problem,
        origin=capa.origin,
        reason="Specify shift.",
    )
    linked = client.post(
        decision_url,
        {**drawn, "note": "The plan covers this case.", "number": capa.number, "decision": "link"},
    )
    assert linked.status_code == 302
    link = CapaLink.objects.get(capa=capa, nonconformance=nc)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    original = displayed_fields(client.get(url))
    nc.refresh_from_db()
    services.update_details(
        actor=agent,
        nc=nc,
        expected_revision=nc.revision,
        title="Late shift",
        description=nc.description,
        source=nc.source,
        severity=nc.severity,
        reason="Specify the shift.",
    )
    assert cases.fresh(capa).revision == int(original["expected_revision"])
    refused = client.post(url, {**original, "reason": "Unrelated work."})
    assert f"{nc.number} changed after you opened this page" in pages.main(refused)
    assert cases.fresh(link).removed_at is None
    product = " ".join((Path(settings.BASE_DIR) / "docs/product.md").read_text().split())
    assert (
        "Each change to a CAPA, its actions or its links is refused when the CAPA, its actions or "
        "its links changed after the form was opened (an edit of a linked nonconformance itself "
        "does not count)" not in product
    )


@pytest.mark.django_db(transaction=True)
def test_the_release_note_describes_what_reset_does_to_saved_capa_lists(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("reset_demo", interactive=False, stdout=StringIO())
    original = CapaSettings.objects.get()
    lead = User.objects.get(username="demo_supervisor")
    capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=lead,
        expected_revision=original.revision,
        risk_levels="Routine",
        root_cause_methods="Timeline",
    )
    call_command("seed_demo", stdout=StringIO())
    assert CapaSettings.objects.get().risk_levels == ["Routine"]
    call_command("reset_demo", interactive=False, stdout=StringIO())
    after = CapaSettings.objects.get()
    assert (
        after.risk_levels == original.risk_levels
        and after.root_cause_methods == original.root_cause_methods
    )
    release = (Path(settings.BASE_DIR) / "changelog.d/2026-12-02-capa-records.md").read_text()
    assert (
        "At its next reset the demonstration seed adds example CAPA lists "
        "(unless the laboratory saved its own)" not in release
    )


@pytest.mark.parametrize(
    "meaning,number",
    [("approved", True), ("reviewed", 1)],
    ids=["boolean-revision", "review-signature"],
)
def test_history_only_identifies_an_approval_with_its_numeric_revision(
    capa, lead, agent, meaning, number
):
    pages.add(capa, agent)
    facts = capa_services.signed_facts(capa, capa_services.plan_actions(capa), 1)
    facts["plan_revision"] = number
    signature = signoffs.sign(
        signer=lead,
        meaning=meaning,
        record_type=capa_services.SIGNED_RECORD,
        record_id=capa.pk,
        facts=facts,
    )
    PlanApproval.objects.create(capa=capa, number=1, sign_off_id=signature.pk)
    assert signoffs.intact(signature)
    [approval] = capa_selectors.approvals(capa)
    assert (approval.intact, bool(capa_services.last_signed_actions(capa))) == (False, False)


@pytest.mark.parametrize(
    "evidence",
    ["close", "effectiveness", "completion", "action-removal", "link-removal", "no-capa"],
)
@pytest.mark.parametrize("blank", [" \t\n", "\u0085"], ids=["ascii-whitespace", "next-line"])
def test_evidence_constraints_reject_whitespace_the_forms_treat_as_blank(
    capa, agent, lead, lead2, evidence, blank
):
    assert blank.isspace() and not blank.strip()
    c = SimpleNamespace(capa=capa, agent=agent, lead=lead, lead2=lead2, tech=agent)
    if evidence in {"close", "effectiveness", "completion"}:
        cases.to_closed(c)
        record, values = {
            "close": (capa, {"closure_note": blank}),
            "effectiveness": (capa, {"effectiveness_note": blank}),
            "completion": (c.action, {"finish_note": blank}),
        }[evidence]
    elif evidence == "action-removal":
        action = pages.add(capa, agent)
        record = capa_services.remove_action(
            actor=agent,
            capa=capa,
            expected_revision=cases.fresh(capa).revision,
            action=action,
            reason="Wrong shift.",
        )
        values = {"removal_reason": blank}
    elif evidence == "link-removal":
        record = cases.link_nc(c)
        values = {"removed_at": timezone.now(), "removed_by": lead, "removal_reason": blank}
    else:
        record = cases.no_capa(c, cases.make_nc(c))
        values = {"note": blank}
    with pytest.raises(IntegrityError), transaction.atomic():
        type(record).objects.filter(pk=record.pk).update(**values)


def assert_signing_refusal(user, *, failures=0):
    assert sign_in_failures(user) == [("signing_refused", "")]
    attempts = SigningAttempts.objects.filter(user=user)
    assert sum(attempts.values_list("failures", flat=True)) == failures


def test_two_supervisors_with_the_same_name_sign_only_their_own_reading(
    client, capa, agent, lead, lead2
):
    for person in [lead, lead2]:
        person.first_name = "Robin"
        person.save(update_fields=["first_name"])
    url, first = previous.waiting_form(client, capa, agent, lead)
    other = Client()
    other.force_login(lead2)
    second = other.get(url)
    first_fields, second_fields = pages.hidden_fields(first), pages.hidden_fields(second)
    assert first_fields["shown_digest"] != second_fields["shown_digest"]
    refused = other.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **first_fields,
            "confirm_username": lead2.username,
            "confirm_password": "mistyped",
        },
    )
    assert refused.context["refused"] == capa_services.SIGNED_CHANGED
    assert_signing_refusal(lead2)
    assert not PlanApproval.objects.exists()
    assert pages.hidden_fields(refused)["shown_digest"] == second_fields["shown_digest"]
    signed = other.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(refused),
            "confirm_username": lead2.username,
            "confirm_password": PASSWORD,
        },
    )
    assert signed.status_code == 302
    stale = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **first_fields,
            "confirm_username": lead.username,
            "confirm_password": "mistyped",
        },
    )
    assert stale.context["refused"] == capa_services.STALE
    assert_signing_refusal(lead)
    assert 'name="confirm_password"' not in pages.main(stale)
    sig = signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk).get()
    assert sig.signed_by_id == lead2.pk and signoffs.intact(sig)


def test_wrong_password_error_retries_from_the_displayed_reading(client, capa, agent, lead):
    url, shown = previous.waiting_form(client, capa, agent, lead)
    fields = pages.hidden_fields(shown)
    wrong = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **fields,
            "confirm_username": lead.username,
            "confirm_password": "mistyped",
        },
    )
    assert "Incorrect password." in pages.main(wrong)
    assert_signing_refusal(lead, failures=1)
    assert not PlanApproval.objects.exists()
    retry = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(wrong),
            "confirm_username": lead.username,
            "confirm_password": PASSWORD,
        },
    )
    assert retry.status_code == 302 and PlanApproval.objects.filter(capa=capa).count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["rename", "add-role", "lose-supervisor"])
def test_account_change_during_password_check_uses_the_current_signer(
    client, capa, agent, lead, make_user, monkeypatch, change
):
    administrator = make_user("account-admin", "admin", is_staff=True, is_superuser=True)
    admin_client = Client()
    admin_client.force_login(administrator)
    url, drawn = previous.waiting_form(client, capa, agent, lead)
    fields = pages.hidden_fields(drawn)
    original_check = capa_forms.ApprovePlanForm.check_signing
    technical = Group.objects.get_or_create(name="technical")[0]
    supervisor = lead.groups.get(name="supervisor")

    def save_account():
        try:
            if change == "rename":
                edits = {"first_name": "Rowan"}
            else:
                edits = {
                    "groups": [technical.pk, supervisor.pk]
                    if change == "add-role"
                    else [technical.pk]
                }
            response = account_change(admin_client, lead, **edits)
            assert response.status_code == 302
        finally:
            connection.close()

    def concurrent_change(form):
        assert original_check(form)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(save_account).result(timeout=15)
        return True

    with monkeypatch.context() as patch:
        patch.setattr(capa_forms.ApprovePlanForm, "check_signing", concurrent_change)
        posted = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **fields,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )

    if change == "add-role":
        assert posted.status_code == 302
        signature = signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk).get()
        assert signature.signer_roles == signoffs.roles_label(cases.fresh(lead))
        assert "Technical" in signature.signer_roles
    elif change == "rename":
        assert posted.context["refused"] == capa_services.SIGNED_CHANGED
        assert "Rowan" in pages.main(posted) and not PlanApproval.objects.exists()
        retry = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **displayed_fields(posted),
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert retry.status_code == 302
        assert (
            signoffs.for_record(capa_services.SIGNED_RECORD, capa.pk).get().signer_name == "Rowan"
        )
    else:
        assert not PlanApproval.objects.exists()
        if posted.status_code != 403:
            rendered = unescape(pages.main(posted))
            assert capa_services.APPROVER in rendered
            assert client.get(url).status_code == 403
            assert (
                'name="confirm_password"' in rendered,
                ">Sign approval</button>" in rendered,
            ) == (False, False)


def test_seed_keeps_custom_lists_and_uses_only_offered_example_values(module_on, lead, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=lead,
        expected_revision=capa_services.current_settings().revision,
        risk_levels="Medium\nRoutine",
        root_cause_methods="Timeline\nCause and effect (fishbone) diagram",
    )
    call_command("seed_demo", stdout=StringIO(), stderr=StringIO())
    lists = CapaSettings.objects.get()
    assert lists.risk_levels == ["Medium", "Routine"]
    assert lists.root_cause_methods == ["Timeline", "Cause and effect (fishbone) diagram"]
    [approval] = PlanApproval.objects.all()
    signed = signoffs.for_record(capa_services.SIGNED_RECORD, approval.capa_id).get()
    assert signoffs.intact(signed)
    signed_capa = signoffs.signed(signed)["record"]["capa"]
    assert (signed_capa["risk_level"], signed_capa["root_cause_method"]) == ("Medium", "")
    other = Capa.objects.exclude(pk=approval.capa_id).get()
    assert (other.risk_level, other.root_cause_method) == (
        "",
        "Cause and effect (fishbone) diagram",
    )


def test_removal_draft_keeps_its_old_capa_revision_when_only_the_capa_changes(
    client, capa, agent, lead
):
    c = SimpleNamespace(capa=capa, lead=lead, agent=agent)
    link = cases.link_nc(c)
    client.force_login(lead)
    url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
    reason = "Reviewed after the late shift."
    original = drafts.keep_page(client, lead, client.get(url), {"reason": reason})
    capa_services.update_details(
        actor=agent,
        capa=capa,
        expected_revision=cases.fresh(capa).revision,
        title="Report for the late shift",
        problem=capa.problem,
        origin=capa.origin,
        reason="Specify shift.",
    )
    recovered = displayed_fields(client.get(url))
    assert recovered["reason"] == reason
    assert (recovered["expected_revision"], recovered["nc_revision"]) == (
        original["expected_revision"],
        original["nc_revision"],
    )
    result = client.post(url, recovered)
    assert result.status_code == 200 and capa_services.STALE in pages.main(result)
    assert cases.fresh(link).removed_at is None


def test_unavailable_approval_refuses_the_stale_post_before_its_password(client, capa, agent, lead):
    url, shown = previous.waiting_form(client, capa, agent, lead)
    current = cases.fresh(capa)
    capa_services.record_investigation(
        reason="Record the findings of the review.",
        actor=agent,
        capa=capa,
        expected_revision=current.revision,
        root_cause="",
        risk_level=current.risk_level,
        risk_reasoning=current.risk_reasoning,
        extent=current.extent,
        root_cause_method=current.root_cause_method,
    )
    refused = client.post(
        url,
        {
            "reason": "I reviewed the proposed actions.",
            **pages.hidden_fields(shown),
            "confirm_username": lead.username,
            "confirm_password": "mistyped",
        },
    )
    assert (
        refused.context["refused"] == capa_services.STALE
        and "root cause" in refused.context["unavailable"]
    )
    assert 'name="confirm_password"' not in pages.main(refused)
    assert_signing_refusal(lead)
    assert not PlanApproval.objects.exists()


def test_a_service_refuses_next_line_as_the_whole_no_capa_reason(agent, lead, module_on):
    c = SimpleNamespace(lead=lead, agent=agent)
    nc = cases.make_nc(c)
    with pytest.raises(ValidationError) as refused:
        cases.no_capa(c, nc, note="\u0085")
    assert "note" in refused.value.message_dict and cases.decision(nc) == ""


@pytest.mark.django_db(transaction=True)
def test_two_supervisors_confirming_together_create_one_signed_revision(
    client, capa, agent, lead, lead2, monkeypatch
):
    url, drawn = previous.waiting_form(client, capa, agent, lead)
    other = Client()
    other.force_login(lead2)
    second = other.get(url)
    barrier = Barrier(2)
    check = capa_forms.ApprovePlanForm.check_signing

    def checked_together(form):
        assert check(form)
        barrier.wait(timeout=15)
        return True

    def submit(http, fields):
        try:
            result = http.post(
                url,
                {
                    "reason": "I reviewed the proposed actions.",
                    **fields,
                    "confirm_username": (lead if http is client else lead2).username,
                    "confirm_password": PASSWORD,
                },
            )
            return result.status_code, pages.main(result) if result.status_code == 200 else ""
        finally:
            connection.close()

    monkeypatch.setattr(capa_forms.ApprovePlanForm, "check_signing", checked_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_save = pool.submit(submit, client, pages.hidden_fields(drawn))
        second_save = pool.submit(submit, other, pages.hidden_fields(second))
        a, b = first_save.result(timeout=25), second_save.result(timeout=25)
    assert sorted([a[0], b[0]]) == [200, 302]
    refused = a if a[0] == 200 else b
    assert capa_services.STALE in refused[1] and 'name="confirm_password"' not in refused[1]
    [revision] = capa_selectors.approvals(capa)
    assert revision.intact and revision.number == 1
    assert revision.sign_off.signed_by_id == (lead.pk if a[0] == 302 else lead2.pk)


def test_stale_status_choice_survives_a_second_timeout_even_if_the_plan_now_waits_for_approval(
    client, capa, agent, lead
):
    url = reverse("nonconformance:capa-status", args=[capa.pk])
    client.force_login(agent)
    reason = "Start the investigation after the shift."
    original = drafts.keep_page(
        client, agent, client.get(url), {"status": "investigating", "reason": reason}
    )
    pages.investigate(capa, lead)
    pages.add(capa, lead)
    plan_check_for(lead, capa)
    capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=lead,
        capa=capa,
        expected_revision=cases.fresh(capa).revision,
    )
    first = client.get(url)
    assert displayed_fields(first)["status"] == "investigating"
    drafts.keep_page(client, agent, first, {})
    second = displayed_fields(client.get(url))
    assert second["expected_revision"] == original["expected_revision"]
    assert second["status"] == "investigating" and second["reason"] == reason
    refused = client.post(url, second)
    assert refused.status_code == 200 and capa_services.STALE in pages.main(refused)
    assert cases.fresh(capa).status == "plan_approval"
