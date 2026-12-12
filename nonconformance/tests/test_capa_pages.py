"""The CAPA pages: who reaches them, the module switch, the whole flow through the forms (open,
investigate, plan, send for approval, approve with a signature, do the actions, check, close), a
form drawn from an earlier reading refused with the input kept, and a nonconformance's CAPA panel
and decision. Synthetic data only."""

import hashlib
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from core import signoffs
from core.models import AuditEvent, LabModule
from links.models import ExternalRecordLink
from links.tests.conftest import lis as lis
from nonconformance import capa_services, services
from nonconformance.models import (
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaActionState,
    CapaDecision,
    CapaEvidenceFile,
    CapaEvidenceFileBlob,
    CapaEvidenceLink,
    CapaLink,
    CapaStatus,
    NonconformanceCapaDecision,
    PlanApproval,
    Status,
)
from nonconformance.tests.conftest import PASSWORD, plan_check_for

pytestmark = pytest.mark.django_db


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def text(response):
    return response.content.decode()


def main(response):
    page = text(response)
    return page[page.index("<main") : page.index("</main>")]


@pytest.fixture
def nc(module_on, agent):
    return services.raise_nonconformance(
        actor=agent,
        title="Freezer alarm not answered",
        description="The alarm on freezer F-TEST-02 sounded overnight; nobody answered.",
        source="equipment",
        severity="major",
    )


@pytest.fixture
def owned_nc(nc, lead, agent):
    return services.set_owner(
        reason="Assign someone to investigate.",
        actor=lead,
        nc=nc,
        expected_revision=nc.revision,
        owner=agent,
    )


@pytest.fixture
def capa(module_on, make_user, agent):
    return capa_services.raise_capa(
        actor=make_user("alarm-intake", "supervisor"),
        title="Alarm response",
        problem="Alarms out of hours are not answered within the procedure's time.",
        origin="trend",
        owner=agent,
    )


def hidden_fields(response):
    """The hidden fields of the page's form, as drawn (revision, checksum of what is shown)."""
    return {field.name: field.value() for field in response.context["form"].hidden_fields()}


def tomorrow():
    return timezone.localdate() + timedelta(days=1)


def capa_urls(capa, action=None, link=None):
    pk = capa.pk
    urls = [
        reverse("nonconformance:capa-list"),
        reverse("nonconformance:capa-action-list"),
        reverse("nonconformance:capa-settings"),
        reverse("nonconformance:capa-detail", args=[pk]),
        reverse("nonconformance:capa-edit", args=[pk]),
        reverse("nonconformance:capa-status", args=[pk]),
        reverse("nonconformance:capa-investigation", args=[pk]),
        reverse("nonconformance:capa-link", args=[pk]),
        reverse("nonconformance:capa-action-add", args=[pk]),
        reverse("nonconformance:capa-submit", args=[pk]),
    ]
    if action is not None:
        urls += [
            reverse("nonconformance:capa-action-edit", args=[pk, action.pk]),
            reverse("nonconformance:capa-action-remove", args=[pk, action.pk]),
        ]
    if link is not None:
        urls.append(reverse("nonconformance:capa-unlink", args=[pk, link.pk]))
    return urls


def add(capa, actor, **extra):
    values = {
        "kind": "corrective",
        "description": "Add the on-call phone to the alarm's call list.",
        "owner": actor,
        "due_on": tomorrow(),
        "done_when": "The call list shows the on-call phone.",
        **extra,
    }
    return capa_services.add_action(
        reason="Address the cause found in the review.",
        actor=actor,
        capa=capa,
        expected_revision=fresh(capa).revision,
        **values,
    )


def investigate(capa, actor):
    return capa_services.record_investigation(
        reason="Record the findings of the review.",
        actor=actor,
        capa=capa,
        expected_revision=fresh(capa).revision,
        extent="Checked every alarm in the last three months.",
        risk_level="",
        risk_reasoning="",
        root_cause="The call list had no out-of-hours number.",
        root_cause_method="",
    )


def verified(capa, action, actor):
    """Verify a done action as `actor`, who is neither its person nor whoever marked it done."""
    return capa_services.verify_action(
        note="The evidence confirms completion.",
        actor=actor,
        capa=fresh(capa),
        expected_revision=fresh(capa).revision,
        action=action,
        result="verified",
    )


def approved(capa, owner, supervisor):
    """The CAPA with an investigation, one action and an approved plan (revision 1)."""
    investigate(capa, owner)
    action = add(capa, owner)
    plan_check_for(owner, capa)
    capa_services.submit_plan(
        note="The proposed plan is ready for review.",
        actor=owner,
        capa=capa,
        expected_revision=fresh(capa).revision,
    )
    capa_services.approve_plan(
        reason="The proposed actions address the cause.",
        actor=supervisor,
        capa=capa,
        expected_revision=fresh(capa).revision,
    )
    return fresh(capa), fresh(action)


class TestAccess:
    def test_every_staff_role_reads_every_page(self, client, capa, agent, tech, lead):
        action = add(capa, agent)
        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=lead,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=services.raise_nonconformance(
                actor=agent, title="Example", description="x", source="other", severity="minor"
            ),
        )
        client.force_login(tech)
        for url in capa_urls(capa)[:4]:
            assert client.get(url).status_code == 200, url
        client.force_login(agent)  # the owner
        for url in capa_urls(fresh(capa), action, link):
            assert client.get(url).status_code in (200, 302), url

    def test_staff_without_work_on_it_get_403_on_its_forms(self, client, capa, tech):
        client.force_login(tech)
        for name in ("capa-edit", "capa-status", "capa-investigation", "capa-action-add"):
            url = reverse(f"nonconformance:{name}", args=[capa.pk])
            assert client.get(url).status_code == 403, url
        for name in ("capa-owner", "capa-close", "capa-approve"):
            url = reverse(f"nonconformance:{name}", args=[capa.pk])
            assert client.get(url).status_code == 403, url
        assert client.get(reverse("nonconformance:capa-create")).status_code == 403

    @pytest.mark.parametrize("who", ["no_role", "portal"])
    def test_accounts_without_a_staff_role_are_refused(self, client, capa, request, who):
        client.force_login(request.getfixturevalue(who))
        for url in capa_urls(capa):
            assert client.get(url).status_code == 403, url
        assert client.post(reverse("nonconformance:capa-create"), {"title": "x"}).status_code == 403
        assert Capa.objects.count() == 1

    def test_module_off_every_address_is_not_found(self, client, capa, lead):
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        client.force_login(lead)
        for url in capa_urls(capa) + [reverse("nonconformance:capa-create")]:
            assert client.get(url).status_code == 404, url
            assert client.post(url, {}).status_code == 404, url


class TestFlow:
    def test_open_plan_approve_do_check_and_close_through_the_forms(
        self, client, module_on, lead, lead2, agent, tech, admin
    ):
        client.force_login(admin)
        response = client.post(
            reverse("nonconformance:capa-create"),
            {
                "title": "Sample labels smudge",
                "problem": "Labels printed on the bench printer smudge in the freezer.",
                "origin": "preventive",
                "owner": agent.pk,
            },
        )
        capa = Capa.objects.get()
        assert response.status_code == 302
        assert response["Location"] == reverse("nonconformance:capa-detail", args=[capa.pk])
        assert capa.number == f"CAPA-{capa.pk:06d}" and capa.owner == agent

        client.force_login(agent)
        detail = reverse("nonconformance:capa-detail", args=[capa.pk])
        url = reverse("nonconformance:capa-investigation", args=[capa.pk])
        response = client.post(
            url,
            {
                "reason": "Record what the investigation established.",
                "expected_revision": capa.revision,
                "extent": "Every freezer rack using bench labels.",
                "risk_level": "",
                "risk_reasoning": "Unreadable labels could mix up samples.",
                "root_cause": "The bench printer's ribbon is not rated for freezing.",
                "root_cause_method": "",
            },
        )
        assert response.status_code == 302 and response["Location"] == detail
        url = reverse("nonconformance:capa-action-add", args=[capa.pk])
        response = client.post(
            url,
            {
                "reason": "Prevent another occurrence.",
                "expected_revision": fresh(capa).revision,
                "kind": "preventive",
                "description": "Switch the bench printer to freezer-rated ribbon.",
                "owner": tech.pk,
                "due_on": tomorrow().isoformat(),
                "done_when": "The printer log shows the freezer-rated ribbon fitted.",
            },
        )
        assert response.status_code == 302
        action = CapaAction.objects.get()
        assert action.state == CapaActionState.PLANNED
        page = main(client.get(detail))
        assert "Waiting for approval" in page and "Plan effectiveness check" in page
        url = reverse("nonconformance:capa-check-plan", args=[capa.pk])
        response = client.post(
            url,
            {
                "reason": "Confirm the planned actions will work.",
                "expected_revision": fresh(capa).revision,
                "check_plan": "A month of freezer racks, read for smudged labels.",
                "check_from": timezone.localdate().isoformat(),
            },
        )
        assert response.status_code == 302 and response["Location"] == detail
        page = main(client.get(detail))
        assert "Send plan for approval" in page and "A month of freezer racks" in page

        url = reverse("nonconformance:capa-submit", args=[capa.pk])
        assert (
            client.post(
                url, {"note": "Ready for review.", "expected_revision": fresh(capa).revision}
            ).status_code
            == 302
        )
        assert fresh(capa).status == CapaStatus.PLAN_APPROVAL

        # The owner is no supervisor: approving is not theirs.
        approve = reverse("nonconformance:capa-approve", args=[capa.pk])
        assert client.get(approve).status_code == 403
        client.force_login(lead)
        page = main(client.get(approve))
        assert "What you sign" in page and "Switch the bench printer" in page
        hidden = hidden_fields(client.get(approve))
        wrong = client.post(
            approve,
            {
                "reason": "I reviewed the proposed actions.",
                **hidden,
                "confirm_username": lead.username,
                "confirm_password": "wrong",
            },
        )
        assert wrong.status_code == 200 and "Incorrect password." in main(wrong)
        assert not PlanApproval.objects.exists()
        response = client.post(
            approve,
            {
                "reason": "I reviewed the proposed actions.",
                **hidden,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 302, text(response)
        capa = fresh(capa)
        approval = PlanApproval.objects.get(capa=capa)
        sign_off = signoffs.SignOff.objects.get(pk=approval.sign_off_id)
        assert signoffs.intact(sign_off) and sign_off.signed_by_id == lead.pk
        assert capa.status == CapaStatus.IMPLEMENTING and fresh(action).state == "open"
        assert "Revision 1" in main(client.get(detail))

        # The action's own person marks it done, though they do not work the CAPA.
        client.force_login(tech)
        done = reverse("nonconformance:capa-action-done", args=[capa.pk, action.pk])
        response = client.post(
            done, {"expected_revision": capa.revision, "note": "Ribbon fitted on 2 December."}
        )
        assert response.status_code == 302 and fresh(action).state == CapaActionState.DONE

        # Not the person, not whoever marked it done: the owner verifies it before the check.
        client.force_login(agent)
        verify = reverse("nonconformance:capa-action-verify", args=[capa.pk, action.pk])
        assert "Switch the bench printer" in main(client.get(verify))
        response = client.post(
            verify,
            {
                "result": "verified",
                "note": "Checked the fitted ribbon.",
                **hidden_fields(client.get(verify)),
                "confirm_username": agent.username,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 302 and fresh(action).state == CapaActionState.VERIFIED
        status = reverse("nonconformance:capa-status", args=[capa.pk])
        response = client.post(
            status,
            {
                "reason": "Proceed with the investigation.",
                "expected_revision": fresh(capa).revision,
                "status": "effectiveness_check",
            },
        )
        assert response.status_code == 302
        check = reverse("nonconformance:capa-effectiveness", args=[capa.pk])
        response = client.post(
            check,
            {
                "expected_revision": fresh(capa).revision,
                "result": "effective",
                "note": "No smudged labels in four weeks of checks.",
            },
        )
        assert response.status_code == 302

        # The owner cannot close; another supervisor can.
        close = reverse("nonconformance:capa-close", args=[capa.pk])
        assert client.get(close).status_code == 403
        client.force_login(lead2)
        response = client.post(
            close,
            {
                **hidden_fields(client.get(close)),
                "note": "Checked and effective.",
                "confirm_username": lead2.username,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 302
        assert fresh(capa).status == CapaStatus.CLOSED

    def test_a_form_drawn_before_a_change_is_refused_with_the_input_kept(self, client, capa, agent):
        client.force_login(agent)
        url = reverse("nonconformance:capa-action-add", args=[capa.pk])
        drawn = capa.revision
        investigate(capa, agent)  # someone else's change meanwhile
        response = client.post(
            url,
            {
                "reason": "Prevent another occurrence.",
                "expected_revision": drawn,
                "kind": "correction",
                "description": "Typed while the CAPA changed.",
                "owner": agent.pk,
                "due_on": tomorrow().isoformat(),
                "done_when": "Checked.",
            },
        )
        assert response.status_code == 200
        assert capa_services.STALE in text(response)
        assert "Typed while the CAPA changed." in text(response)
        assert not CapaAction.objects.exists()

    def test_the_plan_form_is_not_offered_while_waiting_for_approval(self, client, capa, agent):
        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        client.force_login(agent)
        url = reverse("nonconformance:capa-action-add", args=[capa.pk])
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"] == reverse("nonconformance:capa-detail", args=[capa.pk])

    def test_a_stale_signing_is_refused_before_the_password_is_checked(
        self, client, capa, agent, lead
    ):
        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        drawn = fresh(capa).revision
        capa_services.return_plan(
            actor=agent, capa=capa, expected_revision=drawn, reason="One more action."
        )
        client.force_login(lead)
        response = client.post(
            reverse("nonconformance:capa-approve", args=[capa.pk]),
            {
                "reason": "I reviewed the proposed actions.",
                "expected_revision": drawn,
                "confirm_username": lead.username,
                "confirm_password": "not checked",
            },
        )
        assert response.status_code == 200
        assert capa_services.STALE in main(response)
        assert "Incorrect password." not in main(response)
        assert not PlanApproval.objects.exists()


class TestNonconformanceSide:
    def test_open_a_capa_from_a_nonconformance_links_it_and_records_the_decision(
        self, client, owned_nc, agent
    ):
        client.force_login(agent)
        url = reverse("nonconformance:capa-from-nc", args=[owned_nc.pk])
        response = client.post(
            url,
            {
                "reason": "Address the recurring problem.",
                "expected_revision": owned_nc.revision,
                "title": "Answer freezer alarms",
                "problem": "Freezer alarms were not answered overnight.",
            },
        )
        capa = Capa.objects.get()
        assert response.status_code == 302
        assert response["Location"] == reverse("nonconformance:capa-detail", args=[capa.pk])
        assert capa.owner is None  # only a supervisor chooses the owner
        assert CapaLink.objects.filter(capa=capa, nonconformance=owned_nc).exists()
        decision = NonconformanceCapaDecision.objects.get(nonconformance=owned_nc)
        assert decision.decision == CapaDecision.NEEDED
        page = main(client.get(reverse("nonconformance:detail", args=[owned_nc.pk])))
        assert capa.number in page and "CAPA needed" in page

    def test_record_no_capa_needed_and_link_an_existing_capa(self, client, owned_nc, agent, capa):
        client.force_login(agent)
        url = reverse("nonconformance:capa-decision", args=[owned_nc.pk])
        response = client.post(
            url, {"expected_revision": owned_nc.revision, "decision": "not_needed"}
        )
        assert response.status_code == 200 and "Say why no CAPA is needed." in text(response)
        response = client.post(
            url,
            {
                "expected_revision": owned_nc.revision,
                "decision": "not_needed",
                "note": "A one-off error, corrected at once.",
            },
        )
        assert response.status_code == 302
        assert services.capa_decision_of(owned_nc) == CapaDecision.NOT_NEEDED
        response = client.post(
            url,
            {
                "note": "The plan covers this case.",
                "expected_revision": fresh(owned_nc).revision,
                "decision": "link",
                "number": "CAPA-9",
            },
        )
        assert response.status_code == 200 and "No CAPA with that number." in text(response)
        response = client.post(
            url,
            {
                "note": "The plan covers this case.",
                "expected_revision": fresh(owned_nc).revision,
                "decision": "link",
                "number": capa.number.lower(),
            },
        )
        assert response.status_code == 302
        assert services.capa_decision_of(owned_nc) == CapaDecision.NEEDED
        assert fresh(capa).revision == capa.revision + 1

    def test_closing_a_nonconformance_waits_for_its_capa_decision(
        self, client, owned_nc, agent, lead
    ):
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=owned_nc,
            expected_revision=owned_nc.revision,
            status="verification",
        )
        nc = services.record_impact(
            reason="Document the results review.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            impact="not_applicable",
            impact_assessment="No results involved.",
        )
        nc = services.record_effectiveness(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            result="no_action_needed",
            note="Nothing to check.",
        )
        client.force_login(lead)
        close = reverse("nonconformance:close", args=[nc.pk])
        response = client.get(close)
        assert response.status_code == 302  # not offered: the reason is shown on the record
        page = main(client.get(reverse("nonconformance:detail", args=[nc.pk])))
        assert "Record whether a CAPA is needed first." in page
        capa_services.record_no_capa(
            actor=agent, nc=nc, expected_revision=fresh(nc).revision, note="One-off."
        )
        response = client.post(
            close,
            {
                **hidden_fields(client.get(close)),
                "note": "Checked and closed.",
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 302 and fresh(nc).status == Status.CLOSED


class TestSettings:
    def test_supervisors_keep_the_lists_and_others_read_them(self, client, module_on, lead, tech):
        url = reverse("nonconformance:capa-settings")
        client.force_login(lead)
        response = client.post(
            url,
            {
                "reason": "Use the revised risk procedure.",
                "expected_revision": 1,
                "risk_levels": "Low\nMedium\nHigh",
                "root_cause_methods": "Five whys\nFishbone diagram",
            },
        )
        assert response.status_code == 302
        assert capa_services.current_settings().risk_levels == ["Low", "Medium", "High"]
        client.force_login(tech)
        page = main(client.get(url))
        assert "Fishbone diagram" in page and "<textarea" not in page
        response = client.post(
            url,
            {
                "reason": "Use the revised risk procedure.",
                "expected_revision": 2,
                "risk_levels": "Only",
                "root_cause_methods": "",
            },
        )
        assert response.status_code == 403
        assert capa_services.current_settings().risk_levels == ["Low", "Medium", "High"]

    def test_investigation_offers_the_lists(self, client, capa, lead, agent):
        capa_services.save_settings(
            reason="Align the lists with the revised procedure.",
            actor=lead,
            expected_revision=1,
            risk_levels="Low\nHigh",
            root_cause_methods="5 whys",
        )
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:capa-investigation", args=[capa.pk])))
        assert '<option value="High"' in page
        assert '<option value="5 whys"' in page


# ------------------------------------------------------------------------------ direct addresses

AUDIENCES = ("admin", "lead", "agent", "tech", "other", "no_role", "portal", "anonymous")
STAFF = set(AUDIENCES[:5])
SUPERVISORS = {"admin", "lead"}
WORKERS = SUPERVISORS | {"agent"}  # agent owns the CAPA and the nonconformance


@pytest.fixture
def other(make_user):
    return make_user("elsewhere", "account_manager")


# Downloads and the list of downloads answer GET only (405 to any other method, once signed in).
GET_ONLY = {"capa-evidence-download", "capa-evidence-downloads"}


def capa_routes(capa, action, link, nc, extension, evidence_file, evidence_link):
    """Every CAPA route: (args, who may GET, who may POST, GET answers a redirect because the
    CAPA's state does not offer the form now)."""
    one, rows = (capa.pk,), {}
    for name in ("capa-list", "capa-action-list"):
        rows[name] = ((), STAFF, STAFF, False)
    rows["capa-settings"] = ((), STAFF, SUPERVISORS, False)
    rows["capa-create"] = ((), SUPERVISORS, SUPERVISORS, False)
    rows["capa-detail"] = (one, STAFF, STAFF, False)
    for name in ("capa-edit", "capa-status", "capa-investigation", "capa-link", "capa-action-add"):
        rows[name] = (one, WORKERS, WORKERS, False)
    rows["capa-check-plan"] = (one, WORKERS, WORKERS, False)
    for name in ("capa-submit", "capa-return", "capa-effectiveness"):
        rows[name] = (one, WORKERS, WORKERS, True)
    rows["capa-owner"] = (one, SUPERVISORS, SUPERVISORS, False)
    for name in ("capa-close", "capa-reopen", "capa-approve", "capa-reject"):
        rows[name] = (one, SUPERVISORS, SUPERVISORS, True)
    rows["capa-unlink"] = ((capa.pk, link.pk), WORKERS, WORKERS, False)
    for name in ("capa-action-edit", "capa-action-remove"):
        rows[name] = ((capa.pk, action.pk), WORKERS, WORKERS, False)
    # The action is tech's own, but it waits for approval: marking it done is not offered yet.
    rows["capa-action-done"] = ((capa.pk, action.pk), WORKERS | {"tech"}, WORKERS | {"tech"}, True)
    # Verifying (the CAPA's owner or a supervisor) and asking for more time (the action's person
    # too) are not offered for an action that waits for approval; deciding (any supervisor, here
    # neither the asker nor the action's person) is offered on a waiting request.
    rows["capa-action-verify"] = ((capa.pk, action.pk), WORKERS, WORKERS, True)
    rows["capa-action-extend"] = (
        (capa.pk, action.pk),
        WORKERS | {"tech"},
        WORKERS | {"tech"},
        True,
    )
    rows["capa-extension-decide"] = ((capa.pk, extension.pk), SUPERVISORS, SUPERVISORS, False)
    # Evidence: added by the action's person, the CAPA's owner or a supervisor, while the action
    # is open or waiting for verification: this one waits for approval, so the forms that add or
    # remove are not offered yet. Every staff role downloads; a supervisor withdraws, and reads
    # who downloaded.
    for name in ("capa-evidence-add", "capa-evidence-link"):
        rows[name] = ((capa.pk, action.pk), WORKERS | {"tech"}, WORKERS | {"tech"}, True)
    rows["capa-evidence-unlink"] = (
        (capa.pk, evidence_link.pk),
        WORKERS | {"tech"},
        WORKERS | {"tech"},
        True,
    )
    rows["capa-evidence-download"] = ((capa.pk, evidence_file.pk), STAFF, STAFF, False)
    rows["capa-evidence-withdraw"] = (
        (capa.pk, evidence_file.pk),
        SUPERVISORS,
        SUPERVISORS,
        False,
    )
    rows["capa-evidence-downloads"] = ((capa.pk,), SUPERVISORS, SUPERVISORS, False)
    for name in ("capa-from-nc", "capa-decision"):
        rows[name] = ((nc.pk,), WORKERS, WORKERS, False)
    from nonconformance.urls import urlpatterns

    assert set(rows) == {route.name for route in urlpatterns if route.name.startswith("capa-")}
    return rows


@pytest.mark.parametrize("who", AUDIENCES)
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_direct_capa_pages(client, request, who, enabled, owned_nc, capa, agent, tech, lead, lis):
    """Every CAPA address for every audience, with the module on and off: GET and a POST that no
    form accepts (a probe), which changes nothing."""
    from core.models import AuditEvent

    action = add(capa, agent, owner=tech)
    link = capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=agent,
        capa=capa,
        expected_revision=fresh(capa).revision,
        nc=owned_nc,
    )
    extension = CapaActionExtension.objects.create(
        action=action,
        due_on_before=action.due_on,
        new_due_on=action.due_on + timedelta(days=3),
        reason="Waiting for the ribbon to arrive.",
        asked_by=agent,
    )
    training_sheet = b"log"
    evidence_file = CapaEvidenceFile.objects.create(
        action=action,
        description="Signed training sheet",
        original_name="training-sheet.txt",
        extension="txt",
        content_type="text/plain",
        size=len(training_sheet),
        sha256=hashlib.sha256(training_sheet).hexdigest(),
        added_by=agent,
    )
    CapaEvidenceFileBlob.objects.create(file=evidence_file, data=training_sheet)
    evidence_link = CapaEvidenceLink.objects.create(
        action=action,
        link=ExternalRecordLink.objects.create(
            system=lis,
            record_type="shipment",
            identifier="SHP-SYN-000042",
            display_label="Pickup shipment 42",
            created_by=agent,
        ),
        added_by=agent,
    )
    capa, nc = fresh(capa), fresh(owned_nc)
    if who != "anonymous":
        client.force_login(request.getfixturevalue(who))
    if not enabled:
        LabModule.objects.update(is_enabled=False)
    # Probing a signature form records the refusal against the account.
    changes = AuditEvent.objects.exclude(action="signing.refused", object_type="accounts.user")
    before = (capa.revision, nc.revision, changes.count())
    wrong = []
    for name, (args, readers, posters, redirects) in capa_routes(
        capa, action, link, nc, extension, evidence_file, evidence_link
    ).items():
        url = reverse(f"nonconformance:{name}", args=args)
        revision = nc.revision if name in ("capa-from-nc", "capa-decision") else capa.revision
        for method, allowed in (("get", readers), ("post", posters)):
            if not enabled:
                expected = 404
            elif who == "anonymous":
                expected = 302
            elif method == "post" and name in GET_ONLY:
                expected = 405
            elif who not in allowed:
                expected = 403
            elif method == "get" and redirects:
                expected = 302
            else:
                expected = 200
            response = (
                client.get(url)
                if method == "get"
                else client.post(url, {"expected_revision": revision, "review_probe": "synthetic"})
            )
            if response.status_code != expected:
                wrong.append((method, name, expected, response.status_code))
            elif who == "anonymous" and enabled:
                assert response["Location"].startswith(reverse("account_login"))
    assert before == (fresh(capa).revision, fresh(nc).revision, changes.count())
    assert not wrong, wrong


# ------------------------------------------------------------------------------ review of the docs


class TestApprovalRechecks:
    def test_a_root_cause_cleared_while_waiting_is_refused_at_approval(self, capa, agent, lead):
        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        capa_services.record_investigation(
            reason="Record the findings of the review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            extent="",
            risk_level="",
            risk_reasoning="",
            root_cause="",
            root_cause_method="",
        )
        with pytest.raises(ValidationError, match="root cause is no longer recorded"):
            capa_services.approve_plan(
                reason="The proposed actions address the cause.",
                actor=lead,
                capa=capa,
                expected_revision=fresh(capa).revision,
            )
        assert not PlanApproval.objects.exists()

    def test_after_a_stale_refusal_the_page_signs_what_it_now_shows(
        self, client, capa, agent, lead
    ):
        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        drawn = fresh(capa).revision
        capa_services.update_details(
            actor=agent,
            capa=capa,
            expected_revision=drawn,
            title="Alarm response out of hours",
            problem=fresh(capa).problem,
            origin=fresh(capa).origin,
            reason="Clearer title.",
        )
        client.force_login(lead)
        url = reverse("nonconformance:capa-approve", args=[capa.pk])
        response = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                "expected_revision": drawn,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        page = text(response)
        assert response.status_code == 200 and capa_services.STALE in page
        assert "Alarm response out of hours" in page
        assert f'name="expected_revision" value="{fresh(capa).revision}"' in page
        response = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **hidden_fields(response),
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 302
        sign_off = signoffs.SignOff.objects.get(pk=PlanApproval.objects.get().sign_off_id)
        assert signoffs.signed(sign_off)["record"]["capa"]["title"] == "Alarm response out of hours"


class TestOpenNonconformanceLinks:
    @pytest.fixture
    def tech_nc(self, module_on, tech, lead):
        nc = services.raise_nonconformance(
            actor=tech, title="Seal worn", description="x", source="equipment", severity="minor"
        )
        return services.set_owner(
            reason="Assign someone to investigate.",
            actor=lead,
            nc=nc,
            expected_revision=nc.revision,
            owner=tech,
        )

    def test_a_capa_owner_links_an_open_record_only_when_they_work_it(
        self, capa, agent, lead, tech_nc
    ):
        with pytest.raises(ValidationError, match="its owner or a supervisor links it"):
            capa_services.link_nonconformance(
                reason="The plan addresses this incident.",
                actor=agent,
                capa=capa,
                expected_revision=fresh(capa).revision,
                nc=tech_nc,
            )
        assert not CapaLink.objects.exists()
        assert services.capa_decision_of(tech_nc) == ""
        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=lead,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=tech_nc,
        )
        with pytest.raises(ValidationError, match="its owner or a supervisor removes its CAPAs"):
            capa_services.unlink_nonconformance(
                actor=agent,
                capa=capa,
                expected_revision=fresh(capa).revision,
                link=link,
                reason="Not ours.",
            )
        assert fresh(link).removed_at is None
        assert services.capa_decision_of(tech_nc) == CapaDecision.NEEDED

    def test_a_closed_record_is_linked_and_unlinked_by_whoever_works_the_capa(
        self, capa, agent, lead, lead2, tech, tech_nc
    ):
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=tech,
            nc=tech_nc,
            expected_revision=tech_nc.revision,
            status="verification",
        )
        nc = services.record_impact(
            reason="Document the results review.",
            actor=tech,
            nc=nc,
            expected_revision=nc.revision,
            impact="not_applicable",
            impact_assessment="None.",
        )
        nc = services.record_effectiveness(
            actor=tech,
            nc=nc,
            expected_revision=nc.revision,
            result="no_action_needed",
            note="None.",
        )
        capa_services.record_no_capa(
            actor=tech, nc=nc, expected_revision=fresh(nc).revision, note="One-off."
        )
        services.close(actor=lead, nc=nc, expected_revision=fresh(nc).revision, note="Done.")
        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=nc,
        )
        assert services.capa_decision_of(nc) == CapaDecision.NOT_NEEDED
        capa_services.unlink_nonconformance(
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            link=link,
            reason="Trend reviewed again.",
        )
        assert fresh(link).removed_at is not None

    def test_the_form_shows_the_refusal_on_the_number(self, client, capa, agent, tech_nc):
        client.force_login(agent)
        response = client.post(
            reverse("nonconformance:capa-link", args=[capa.pk]),
            {
                "reason": "Link the incident and follow-up plan.",
                "expected_revision": capa.revision,
                "number": tech_nc.number,
            },
        )
        assert response.status_code == 200
        assert "its owner or a supervisor links it to a CAPA" in text(response)
        assert tech_nc.number in text(response)


class TestRevisionsAndHistory:
    def test_only_actions_of_the_last_approved_revision_are_listed_as_removed(
        self, capa, agent, lead
    ):
        capa, first = approved(capa, agent, lead)
        added = add(capa, agent, description="A step added after revision 1.")
        for action in (added, first):
            capa_services.remove_action(
                actor=agent,
                capa=capa,
                expected_revision=fresh(capa).revision,
                action=action,
                reason="Not needed.",
            )
        add(capa, agent, description="The replacement step.")
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        capa_services.approve_plan(
            reason="The proposed actions address the cause.",
            actor=lead,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        second = PlanApproval.objects.get(capa=capa, number=2)
        signed = signoffs.signed(signoffs.SignOff.objects.get(pk=second.sign_off_id))["record"]
        assert [item["id"] for item in signed["removed_since_last_approval"]] == [first.pk]
        assert [item["description"] for item in signed["actions"]] == ["The replacement step."]

    def test_an_actions_person_is_named_person_in_the_history(self, client, capa, agent, tech):
        action = add(capa, agent)
        capa_services.update_action(
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            action=action,
            kind=action.kind,
            description=action.description,
            owner=tech,
            due_on=action.due_on,
            done_when=action.done_when,
            reason="Assign this to the trained technician.",
        )
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
        history = page[page.index('id="history-heading"') :]
        assert "Person:" in history
        assert history.count("Owner:") == 0


# ------------------------------------------------------------------------------ review round 1


class TestReviewRound1:
    """Neighbours of the first review's findings (.local/review-history/capa-records-round-1.md)."""

    @pytest.fixture
    def closable(self, owned_nc, agent):
        nc = services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=agent,
            nc=owned_nc,
            expected_revision=owned_nc.revision,
            status="verification",
        )
        nc = services.record_impact(
            reason="Document the results review.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            impact="not_applicable",
            impact_assessment="None.",
        )
        return services.record_effectiveness(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            result="no_action_needed",
            note="None.",
        )

    def close_nc(self, nc, lead):
        return services.close(actor=lead, nc=nc, expected_revision=fresh(nc).revision, note="x")

    def reopen_nc(self, nc, lead):
        return services.reopen(
            actor=lead, nc=nc, expected_revision=fresh(nc).revision, reason="Again."
        )

    def test_reopening_with_a_capa_linked_records_that_one_is_needed(
        self, closable, capa, agent, lead2
    ):
        capa_services.record_no_capa(
            actor=agent, nc=closable, expected_revision=fresh(closable).revision, note="None."
        )
        closed = self.close_nc(closable, lead2)
        capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=lead2,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=closed,
        )
        assert services.capa_decision_of(closed) == CapaDecision.NOT_NEEDED
        self.reopen_nc(closed, lead2)
        assert services.capa_decision_of(closed) == CapaDecision.NEEDED

    def test_reopening_keeps_a_decision_that_still_fits(self, closable, capa, agent, lead2):
        capa_services.record_no_capa(
            actor=agent, nc=closable, expected_revision=fresh(closable).revision, note="None."
        )
        self.reopen_nc(self.close_nc(closable, lead2), lead2)
        assert services.capa_decision_of(closable) == CapaDecision.NOT_NEEDED
        decision_events = AuditEvent.objects.filter(
            action__startswith="nonconformance.capa_decision", object_id=str(closable.pk)
        )
        assert decision_events.count() == 1  # the recording only

    def test_reopening_with_the_last_capa_removed_asks_for_the_decision_again(
        self, closable, capa, agent, lead2
    ):
        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=closable,
        )
        closed = self.close_nc(closable, lead2)
        capa_services.unlink_nonconformance(
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            link=link,
            reason="Not this one.",
        )
        reopened = self.reopen_nc(closed, lead2)
        assert services.capa_decision_of(reopened) == ""
        assert (
            "Record whether a CAPA is needed first." == services.close_refusal(lead2, reopened, 0)
            or reopened.status != "verification"
        )

    def test_a_removal_form_drawn_before_the_nonconformance_changed_is_refused(
        self, client, capa, agent, owned_nc
    ):
        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=owned_nc,
        )
        client.force_login(agent)
        url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
        drawn = hidden_fields(client.get(url))
        nc = fresh(owned_nc)
        services.update_details(
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            title="Freezer alarm not answered overnight",
            description=nc.description,
            source=nc.source,
            severity=nc.severity,
            reason="Clearer title.",
        )
        response = client.post(url, {**drawn, "reason": "Not related."})
        assert response.status_code == 200
        assert f"{nc.number} changed after you opened this page" in main(response)
        assert fresh(link).removed_at is None

    def test_a_signing_refused_for_what_changed_is_drawn_again_and_then_signs(
        self, client, capa, agent, lead, tech
    ):
        investigate(capa, agent)
        add(capa, agent, owner=tech)
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        client.force_login(lead)
        url = reverse("nonconformance:capa-approve", args=[capa.pk])
        drawn = hidden_fields(client.get(url))
        tech.first_name, tech.last_name = "Sam", "Rivera"
        tech.save()
        refused = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **drawn,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert refused.status_code == 200
        assert escape(capa_services.SIGNED_CHANGED) in main(refused)
        assert "Sam Rivera" in main(refused)
        assert not PlanApproval.objects.exists()
        signed = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **hidden_fields(refused),
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert signed.status_code == 302
        sign_off = signoffs.SignOff.objects.get(pk=PlanApproval.objects.get().sign_off_id)
        assert signoffs.signed(sign_off)["record"]["actions"][0]["person"]["name"] == "Sam Rivera"

    def test_a_crafted_signing_without_the_checksum_is_refused(self, client, capa, agent, lead):
        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(agent, capa)
        capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )
        client.force_login(lead)
        url = reverse("nonconformance:capa-approve", args=[capa.pk])
        response = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                "expected_revision": fresh(capa).revision,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert response.status_code == 200 and not PlanApproval.objects.exists()

    def test_every_capa_form_names_its_capa(self, client, capa, agent):
        client.force_login(agent)
        for name in ("capa-edit", "capa-status", "capa-investigation", "capa-link"):
            page = main(client.get(reverse(f"nonconformance:{name}", args=[capa.pk])))
            assert capa.number in page and capa.title in page, name

    def test_the_status_form_offers_only_the_moves_from_the_shown_status(self, client, capa, agent):
        client.force_login(agent)
        url = reverse("nonconformance:capa-status", args=[capa.pk])
        refused = client.post(
            url,
            {
                "reason": "Proceed with the investigation.",
                "expected_revision": capa.revision,
                "status": "implementing",
            },
        )
        assert refused.status_code == 200
        choices = {value for value, _ in refused.context["form"].fields["status"].choices}
        assert choices == {"investigating", "implementing"}  # its move, and the one posted

    def test_the_lists_say_when_the_default_view_hides_every_record(self, client, capa, agent):
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:capa-action-list")))
        assert "No CAPA actions yet" in page  # none at all
        add(capa, agent)
        page = main(client.get(reverse("nonconformance:capa-action-list")))
        assert "No actions match" in page and "No CAPA actions yet" not in page


class TestVerifyRound:
    """Neighbours of the verification round's findings (capa-records-verify.md)."""

    def pending(self, capa, agent):
        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(agent, capa)
        return capa_services.submit_plan(
            note="The proposed plan is ready for review.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
        )

    def test_a_password_error_keeps_the_page_and_then_signs_it(self, client, capa, agent, lead):
        self.pending(capa, agent)
        client.force_login(lead)
        url = reverse("nonconformance:capa-approve", args=[capa.pk])
        drawn = hidden_fields(client.get(url))
        blank = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **drawn,
                "confirm_username": lead.username,
                "confirm_password": "",
            },
        )
        again = {name: str(value) for name, value in hidden_fields(blank).items()}
        assert blank.status_code == 200
        assert again == {name: str(value) for name, value in drawn.items()}
        signed = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **hidden_fields(blank),
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert signed.status_code == 302 and PlanApproval.objects.count() == 1

    def test_a_mismatched_checksum_is_refused_without_checking_the_password(
        self, client, capa, agent, lead, monkeypatch
    ):
        from nonconformance.capa_forms import ApprovePlanForm

        self.pending(capa, agent)
        checked = []
        monkeypatch.setattr(
            ApprovePlanForm,
            "check_signing",
            lambda form: checked.append(form),
        )
        client.force_login(lead)
        url = reverse("nonconformance:capa-approve", args=[capa.pk])
        drawn = hidden_fields(client.get(url))
        refused = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **drawn,
                "shown_digest": "0" * 64,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert refused.status_code == 200 and not checked
        assert escape(capa_services.SIGNED_CHANGED) in main(refused)
        assert hidden_fields(refused)["shown_digest"] == drawn["shown_digest"]
        assert not PlanApproval.objects.exists()

    def test_a_removal_draft_comes_back_while_nothing_changed(self, client, capa, agent, owned_nc):
        from nonconformance.tests import test_review_kept_typing_nonconformance as typing

        link = capa_services.link_nonconformance(
            reason="The plan addresses this incident.",
            actor=agent,
            capa=capa,
            expected_revision=fresh(capa).revision,
            nc=owned_nc,
        )
        client.force_login(agent)
        url = reverse("nonconformance:capa-unlink", args=[capa.pk, link.pk])
        typing.keep_page(client, agent, client.get(url), {"reason": "Raised twice by mistake."})
        restored = typing.PostedControls(client.get(url)).values
        assert restored["reason"] == "Raised twice by mistake."
        assert int(restored["nc_revision"]) == fresh(owned_nc).revision
        assert client.post(url, restored).status_code == 302
        assert fresh(link).removed_at is not None

    def test_an_approved_revision_shows_each_actions_status_when_signed(
        self, client, capa, agent, lead
    ):
        capa, _action = approved(capa, agent, lead)
        client.force_login(agent)
        page = main(client.get(reverse("nonconformance:capa-detail", args=[capa.pk])))
        section = page.split('aria-labelledby="revision-1"', 1)[1].split("</section>", 1)[0]
        assert "waiting for approval when signed" in section


class TestConfirmRound:
    """Neighbours of the confirmation round's findings (capa-records-confirm.md)."""

    @pytest.mark.parametrize("blank", [" ", "　 ", "  "])
    def test_the_database_refuses_a_note_of_any_whitespace(self, capa, agent, lead, blank):
        from django.db import IntegrityError, transaction

        capa, action = approved(capa, agent, lead)
        with pytest.raises(IntegrityError), transaction.atomic():
            CapaAction.objects.filter(pk=action.pk).update(
                state="done", finished_by=agent, finished_at=timezone.now(), finish_note=blank
            )

    def test_a_stored_approval_must_be_an_approval(self, capa, agent, lead):
        capa, _action = approved(capa, agent, lead)
        approval = PlanApproval.objects.get(capa=capa)
        sign_off = signoffs.SignOff.objects.get(pk=approval.sign_off_id)
        assert capa_selectors_approvals(capa)[0].intact
        reviewed = signoffs.sign(
            signer=lead,
            meaning="reviewed",
            record_type="nonconformance.capa",
            record_id=capa.pk,
            facts=signoffs.signed(sign_off)["record"],
        )
        other = capa_services.raise_capa(
            actor=lead, title="Other", problem="Other.", origin="trend"
        )
        PlanApproval.objects.create(capa=other, number=1, sign_off_id=reviewed.pk)
        assert not capa_selectors_approvals(other)[0].intact

    def test_signing_is_not_offered_after_the_role_is_lost_during_the_check(
        self, client, capa, agent, lead, monkeypatch
    ):
        from django.contrib.auth.models import Group

        investigate(capa, agent)
        add(capa, agent)
        plan_check_for(
            agent,
            capa,
        )
        capa_services.submit_plan(
            note="Ready for review.", actor=agent, capa=capa, expected_revision=fresh(capa).revision
        )
        client.force_login(lead)
        url = reverse("nonconformance:capa-approve", args=[capa.pk])
        drawn = hidden_fields(client.get(url))
        original = capa_services.approve_plan

        def demoted(**kwargs):
            lead.groups.set([Group.objects.get_or_create(name="technical")[0]])
            return original(**kwargs)

        monkeypatch.setattr(capa_services, "approve_plan", demoted)
        refused = client.post(
            url,
            {
                "reason": "I reviewed the proposed actions.",
                **drawn,
                "confirm_username": lead.username,
                "confirm_password": PASSWORD,
            },
        )
        assert refused.status_code == 200
        assert "Sign approval" not in main(refused) and "confirm_password" not in main(refused)
        assert not PlanApproval.objects.exists()


def capa_selectors_approvals(capa):
    from nonconformance import capa_selectors

    return capa_selectors.approvals(capa)
