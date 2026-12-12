"""Internal audit pages: the module switch, who reaches which page, the forms of the audit page
(refused for a role without the grant, a stale form drawn again with its input), the signing of the
report and the audit page in each status. Synthetic data only."""

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from attachments.inspection import inspect_bytes
from core.models import LabModule, SignOff
from internal_audits import services
from internal_audits.models import AuditStatus, Finding, FindingLink
from internal_audits.tests.conftest import PASSWORD, fresh, go, prepare_and_sign
from nonconformance import services as nc_services
from nonconformance.signing import SIGNED_CHANGED

pytestmark = pytest.mark.django_db

STAFF_ROLES = ["supervisor", "client_services", "account_manager", "technical", "admin"]


def text(response):
    return response.content.decode()


def main(response):
    page = text(response)
    return page[page.index("<main") : page.index("</main>")]


def form_inputs(response):
    """Use the actual hidden controls and a synthetic reason for the action under test."""
    form = response.context["form"]
    values = {field.name: field.value() for field in form.hidden_fields()}
    if "change_reason" in form.fields:
        values["change_reason"] = "Revise coverage after the risk review."
    elif "reason" in form.fields and "audits_due" not in form.fields:
        values["reason"] = "Follow up the review of the receiving area."
    return values


def url(name, *args):
    return reverse(f"internal_audits:{name}", args=args)


# --- fixtures -----------------------------------------------------------------------------------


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
    return make_audit(auditors=[aud])


@pytest.fixture
def running(make_audit, aud, sup, classes):
    audit = make_audit(auditors=[aud])
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(
        services.state_independence,
        aud,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    return go(services.start, sup, audit, reason="The audit team is ready to begin.")


def record(audit, actor, **changes):
    values = {
        "statement": "Two tubes unlabelled.",
        "finding_class": "Observation",
        "requirement": "SOP-TEST-001 4.2",
        "evidence": "Tubes T-1 and T-2.",
        **changes,
    }
    return go(
        services.record_finding, actor, audit, **values, reason="Document the inspection evidence."
    )


@pytest.fixture
def with_finding(running, sup):
    """An in-progress audit with one question (answered) and one finding."""
    (question,) = go(
        services.add_questions,
        sup,
        running,
        questions="Is every tube labelled?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        sup,
        running,
        question=question,
        answer="finding",
        note="Two were not.",
        reason="Record the outcome of the inspection.",
    )
    record(running, sup, question=question)
    return fresh(running)


@pytest.fixture
def reported(with_finding, sup):
    return prepare_and_sign(sup, with_finding, summary="Receiving is mostly in order.")


@pytest.fixture
def closed(reported, sup, manager):
    finding = Finding.objects.get(audit=reported)
    go(
        services.close_finding,
        sup,
        reported,
        finding=finding,
        note="Labels checked on site.",
        reason="The correction has been checked.",
    )
    go(services.acknowledge, manager, reported, reason="I have reviewed the approved report.")
    audit = fresh(reported)
    assert audit.status == AuditStatus.CLOSED
    return audit


def all_routes(audit, question, finding, link, examined, audit_file):
    names = {
        "list": (),
        "create": (),
        "finding-list": (),
        "classes": (),
        "summary": (),
        "detail": (audit.pk,),
        "plan": (audit.pk,),
        "manager": (audit.pk,),
        "statement": (audit.pk,),
        "start": (audit.pk,),
        "questions-add": (audit.pk,),
        "question-edit": (audit.pk, question.pk),
        "question-remove": (audit.pk, question.pk),
        "question-answer": (audit.pk, question.pk),
        "finding-add": (audit.pk,),
        "finding-edit": (audit.pk, finding.pk),
        "finding-withdraw": (audit.pk, finding.pk),
        "finding-link": (audit.pk, finding.pk),
        "finding-unlink": (audit.pk, finding.pk, link.pk),
        "finding-nc": (audit.pk, finding.pk),
        "finding-capa": (audit.pk, finding.pk),
        "finding-close": (audit.pk, finding.pk),
        "examined-add": (audit.pk,),
        "examined-record": (audit.pk,),
        "examined-remove": (audit.pk, examined.pk),
        "files-add": (audit.pk,),
        "file-downloads": (audit.pk,),
        "file-download": (audit.pk, audit_file.pk),
        "file-withdraw": (audit.pk, audit_file.pk),
        "report-prepare": (audit.pk,),
        "report": (audit.pk,),
        "acknowledge": (audit.pk,),
    }
    return {name: url(name, *args) for name, args in names.items()}


def programme_routes(keeper, approver):
    """The audit programme's routes, each at a programme where its authorized operator can open
    it: an approved programme with a second item added since (Changed since approval, so it can be
    approved again), its first item and its first revision."""
    from datetime import date

    from internal_audits import programme_services
    from internal_audits.models import Programme

    programme = programme_services.create_programme(
        actor=keeper,
        title="Synthetic programme",
        period_from=date(2026, 1, 1),
        period_to=date(2028, 12, 31),
        approach="Example methods, responsibilities and reporting.",
    )

    def revision():
        return Programme.objects.get(pk=programme.pk).revision

    values = dict(processes="", requirements="", audits_due=2, factors=[], reason="Example.")
    item = programme_services.add_item(
        actor=keeper, programme=programme, expected_revision=revision(), area="Bench", **values
    )
    programme_services.approve(
        actor=approver,
        programme=programme,
        expected_revision=revision(),
        reason="The planned coverage is sufficient.",
    )
    programme_services.add_item(
        actor=keeper, programme=programme, expected_revision=revision(), area="Office", **values
    )
    names = {
        "programme-list": (),
        "programme-create": (),
        "programme-detail": (programme.pk,),
        "programme-edit": (programme.pk,),
        "programme-item-add": (programme.pk,),
        "programme-item-edit": (programme.pk, item.pk),
        "programme-item-remove": (programme.pk, item.pk),
        "programme-approve": (programme.pk,),
        "programme-revision": (programme.pk, 1),
    }
    return {name: url(name, *args) for name, args in names.items()}


def assessment_routes(assessment_pk, finding_pk, link_pk):
    names = {
        "assessment-list": (),
        "assessment-create": (),
        "assessment-detail": (assessment_pk,),
        "assessment-edit": (assessment_pk,),
        "external-finding-add": (assessment_pk,),
        "external-finding-edit": (assessment_pk, finding_pk),
        "external-finding-complete": (assessment_pk, finding_pk),
        "external-finding-withdraw": (assessment_pk, finding_pk),
        "external-finding-nc": (assessment_pk, finding_pk),
        "external-finding-capa": (assessment_pk, finding_pk),
        "external-link-remove": (assessment_pk, finding_pk, link_pk),
    }
    return {name: url(name, *args) for name, args in names.items()}


@pytest.fixture
def routes(with_finding, sup, manager):
    nc = nc_services.raise_nonconformance(
        actor=sup,
        title="Label printer jam",
        description="The printer jammed twice on the receiving bench.",
        source="equipment",
        severity="minor",
    )
    finding = Finding.objects.get(audit=with_finding)
    link = go(
        services.link_record,
        sup,
        with_finding,
        finding=finding,
        number=nc.number,
        reason="Track follow-up work.",
    )
    question = with_finding.questions.get()
    examined = go(
        services.add_examined,
        sup,
        with_finding,
        kind="quality",
        number=nc.number,
        note="",
        reason="Support the audit conclusions.",
    )
    (audit_file,) = go(
        services.add_files,
        sup,
        with_finding,
        description="Balance log",
        files=[inspect_bytes("balance-log.txt", b"08:00 ok\n")],
        reason="Keep the supporting evidence.",
    )
    return {
        **all_routes(with_finding, question, finding, link, examined, audit_file),
        **programme_routes(sup, sup),
        # The switch-off checks use these addresses before resolving any record.
        **assessment_routes(1, 1, 1),
    }


def login(client, user):
    client.force_login(user)
    return client


# --- the module switch --------------------------------------------------------------------------


def test_the_route_table_is_covered(routes):
    """Every named route of the module is in `routes`: a new one must be added to these tests."""
    from internal_audits.urls import urlpatterns

    assert {pattern.name for pattern in urlpatterns} == set(routes)


class TestModuleOff:
    @pytest.fixture(autouse=True)
    def switch_off(self, routes):
        LabModule.objects.filter(key="internal_audits").update(is_enabled=False)

    @pytest.mark.parametrize(
        "who", ["anonymous", "sup", "aud", "tech", "manager", "portal", "no_role"]
    )
    def test_every_route_answers_not_found_for_every_audience_and_method(
        self, client, routes, request, who
    ):
        if who != "anonymous":
            client.force_login(request.getfixturevalue(who))
        for name, address in routes.items():
            assert client.get(address).status_code == 404, f"GET {name}"
            assert client.post(address, {}).status_code == 404, f"POST {name}"

    def test_a_missing_switch_row_is_off_too(self, client, routes, sup):
        LabModule.objects.filter(key="internal_audits").delete()
        client.force_login(sup)
        assert client.get(routes["list"]).status_code == 404

    def test_a_post_is_not_found_before_the_csrf_check(self, routes, sup):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        strict.force_login(sup)
        assert strict.post(routes["start"], {}).status_code == 404


# --- who reaches the pages ----------------------------------------------------------------------


READ_ROUTES = ("list", "finding-list", "classes", "detail")


class TestReading:
    @pytest.mark.parametrize("name", READ_ROUTES)
    def test_anonymous_readers_are_sent_to_sign_in(self, client, routes, name):
        response = client.get(routes[name])
        assert response.status_code == 302 and "login" in response["Location"].lower()

    @pytest.mark.parametrize("who", ["portal", "no_role"])
    @pytest.mark.parametrize("name", ["list", "detail"])
    def test_a_portal_and_a_roleless_account_get_403(self, client, routes, request, who, name):
        client.force_login(request.getfixturevalue(who))
        assert client.get(routes[name]).status_code == 403

    @pytest.mark.parametrize("role", STAFF_ROLES)
    @pytest.mark.parametrize("name", READ_ROUTES)
    def test_every_staff_role_reads(self, client, routes, make_user, role, name):
        client.force_login(make_user(f"reader_{role}", role))
        response = client.get(routes[name])
        assert response.status_code == 200, name

    def test_the_list_and_findings_show_the_audit_and_finding(
        self, client, routes, with_finding, tech
    ):
        client.force_login(tech)
        listing = main(client.get(routes["list"]))
        assert with_finding.number in listing
        findings = main(client.get(routes["finding-list"]))
        assert f"{with_finding.number}-F1" in findings

    def test_the_list_filters_by_status(self, client, routes, planned, with_finding, tech):
        client.force_login(tech)
        response = client.get(routes["list"], {"status": "planned", "show": "any"})
        assert response.status_code == 200
        page = main(response)
        assert planned.number in page and with_finding.number not in page

    def test_pages_are_never_cached(self, client, routes, sup):
        client.force_login(sup)
        assert "no-store" in client.get(routes["detail"])["Cache-Control"]


# --- forms --------------------------------------------------------------------------------------


class TestForms:
    @pytest.mark.parametrize(
        "name", ["create", "plan", "manager", "questions-add", "finding-add", "statement"]
    )
    def test_technical_staff_without_the_grant_get_403(self, client, routes, tech, name):
        client.force_login(tech)
        assert client.get(routes[name]).status_code == 403

    @pytest.mark.parametrize(
        "name",
        [
            "question-edit",
            "question-remove",
            "finding-edit",
            "finding-withdraw",
            "finding-close",
            "finding-link",
            "finding-nc",
            "finding-capa",
        ],
    )
    def test_technical_staff_without_the_grant_cannot_use_the_audit_forms(
        self, client, routes, tech, name
    ):
        client.force_login(tech)
        response = client.get(routes[name])
        assert response.status_code in (302, 403)
        assert response.status_code == 403 or "/audits/" in response["Location"]

    def test_technical_posts_change_nothing(self, client, routes, tech, with_finding):
        client.force_login(tech)
        before = fresh(with_finding).revision
        for name in ("plan", "questions-add", "finding-add"):
            response = client.post(
                routes[name], {"expected_revision": before, "questions": "Late?"}
            )
            assert response.status_code == 403, name
        assert fresh(with_finding).revision == before

    def test_the_lead_opens_the_start_form_of_a_planned_audit(self, client, planned, sup):
        client.force_login(sup)
        response = client.get(url("start", planned.pk))
        assert response.status_code == 200
        assert "Start audit" in main(response)

    def test_another_supervisor_cannot_start_it(self, client, planned, sup2):
        client.force_login(sup2)
        assert client.get(url("start", planned.pk)).status_code == 403

    def test_posting_the_start_form_starts_the_audit(self, client, planned, sup):
        go(
            services.state_independence,
            sup,
            planned,
            reason="The work selected is outside my responsibilities.",
        )
        client.force_login(sup)
        drawn = form_inputs(client.get(url("start", planned.pk)))
        response = client.post(url("start", planned.pk), drawn)
        assert response.status_code == 302 and response["Location"] == url("detail", planned.pk)
        assert fresh(planned).status == AuditStatus.IN_PROGRESS

    def test_a_stale_questions_form_is_drawn_again_with_the_input(self, client, planned, sup):
        client.force_login(sup)
        page = client.get(url("questions-add", planned.pk))
        drawn = form_inputs(page)
        go(
            services.add_questions,
            sup,
            planned,
            questions="Someone else's question?",
            reason="Cover the planned checks.",
        )
        revision = fresh(planned).revision
        response = client.post(
            url("questions-add", planned.pk),
            {**drawn, "questions": "My typed question?", "reference": "4.2"},
        )
        assert response.status_code == 200
        body = main(response)
        assert escape(services.STALE) in body
        assert "My typed question?" in body
        assert fresh(planned).revision == revision
        assert planned.questions.count() == 1

    def test_removing_a_question_a_finding_refers_to_is_refused_on_the_form(
        self, client, running, sup
    ):
        (question,) = go(
            services.add_questions,
            sup,
            running,
            questions="Is it labelled?",
            reason="Cover the planned checks.",
        )
        record(running, sup, question=question)
        client.force_login(sup)
        address = url("question-remove", running.pk, question.pk)
        assert client.get(address).status_code == 302  # not offered: back to the audit page
        drawn = {"expected_revision": fresh(running).revision}
        response = client.post(address, drawn)
        assert response.status_code == 200
        assert escape(services.QUESTION_CITED) in main(response)
        assert fresh(question).removed_at is None

    def test_a_current_questions_form_adds_them(self, client, planned, sup):
        client.force_login(sup)
        drawn = form_inputs(client.get(url("questions-add", planned.pk)))
        response = client.post(
            url("questions-add", planned.pk), {**drawn, "questions": "A?\nB?", "reference": ""}
        )
        assert response.status_code == 302
        assert planned.questions.count() == 2

    def test_a_stale_plan_form_is_drawn_again(self, client, planned, sup):
        client.force_login(sup)
        drawn = form_inputs(client.get(url("plan", planned.pk)))
        go(services.add_questions, sup, planned, questions="Q?", reason="Cover the planned checks.")
        response = client.post(url("plan", planned.pk), {**drawn, "title": "Renamed"})
        assert response.status_code == 200
        assert escape(services.STALE) in main(response)
        assert fresh(planned).title != "Renamed"

    def test_a_frozen_plan_is_not_offered_after_the_report(self, client, reported, sup):
        client.force_login(sup)
        response = client.get(url("plan", reported.pk))
        assert response.status_code == 302  # back to the audit page with the reason

    def test_the_finding_form_waits_for_the_class_list(self, client, make_audit, sup, modules_on):
        audit = make_audit()
        go(
            services.state_independence,
            sup,
            audit,
            reason="The work selected is outside my responsibilities.",
        )
        go(services.start, sup, audit, reason="The audit team is ready to begin.")
        client.force_login(sup)
        response = client.get(url("finding-add", audit.pk))
        assert response.status_code == 302

    def test_a_finding_is_recorded_through_the_form(self, client, running, aud):
        client.force_login(aud)
        page = client.get(url("finding-add", running.pk))
        assert page.status_code == 200
        response = client.post(
            url("finding-add", running.pk),
            {
                **form_inputs(page),
                "statement": "A tube was unlabelled.",
                # The form's value names the list the class was chosen from.
                "finding_class": "0:Observation",
                "requirement": "SOP-TEST-001",
                "evidence": "Tube T-3.",
                "respond_by": "",
                "question": "",
            },
        )
        assert response.status_code == 302, text(response)[:0]
        assert Finding.objects.filter(audit=running).get().recorded_by == aud

    def test_the_classes_page_is_kept_by_supervisors(self, client, classes, aud, sup):
        address = url("classes")
        client.force_login(aud)
        response = client.post(
            address, {"expected_revision": 1, "action_classes": "X", "other_classes": ""}
        )
        assert response.status_code == 403
        client.force_login(sup)
        response = client.post(
            address,
            {
                "expected_revision": 1,
                "action_classes": "Major nonconformity\nMinor",
                "reason": "Add a minor class.",
                "other_classes": "Observation",
            },
        )
        assert response.status_code == 302
        assert fresh(classes).revision == 2


# --- signing the report -------------------------------------------------------------------------


class TestReportSigning:
    @pytest.fixture
    def address(self, with_finding, sup):
        go(
            services.prepare_report,
            sup,
            with_finding,
            summary="In order.",
            reason="The team has completed its review.",
        )
        return url("report", with_finding.pk)

    def test_a_wrong_password_is_refused_without_signing(self, client, address, with_finding, sup2):
        client.force_login(sup2)
        drawn = form_inputs(client.get(address))
        response = client.post(
            address,
            {**drawn, "confirm_username": sup2.username, "confirm_password": "wrong-password"},
        )
        assert response.status_code == 200
        assert "Incorrect password." in main(response)
        assert fresh(with_finding).status == AuditStatus.IN_PROGRESS
        assert not SignOff.objects.exists()

    def test_the_right_password_signs(self, client, address, with_finding, sup2):
        client.force_login(sup2)
        drawn = form_inputs(client.get(address))
        response = client.post(
            address, {**drawn, "confirm_username": sup2.username, "confirm_password": PASSWORD}
        )
        assert response.status_code == 302
        audit = fresh(with_finding)
        assert audit.status == AuditStatus.REPORTED and audit.summary == "In order."
        sign_off = SignOff.objects.get(pk=audit.report_sign_off_id)
        assert sign_off.meaning == "approved" and sign_off.record_type == "internal_audits.audit"

    def test_a_different_digest_is_refused_and_the_page_drawn_again(
        self, client, address, with_finding, sup2
    ):
        client.force_login(sup2)
        drawn = form_inputs(client.get(address))
        refused = client.post(
            address,
            {
                **drawn,
                "shown_digest": "0" * 64,
                "confirm_username": sup2.username,
                "confirm_password": PASSWORD,
            },
        )
        assert refused.status_code == 200
        assert escape(SIGNED_CHANGED) in main(refused)
        assert not SignOff.objects.exists()
        assert fresh(with_finding).status == AuditStatus.IN_PROGRESS
        # What was shown is drawn again, and signing that works.
        again = form_inputs(refused)
        assert again["shown_digest"] == drawn["shown_digest"]
        signed = client.post(
            address, {**again, "confirm_username": sup2.username, "confirm_password": PASSWORD}
        )
        assert signed.status_code == 302

    def test_what_changed_since_the_page_was_drawn_is_refused(
        self, client, address, with_finding, sup2, aud
    ):
        client.force_login(sup2)
        drawn = form_inputs(client.get(address))
        aud.first_name, aud.last_name = "Sam", "Rivera"
        aud.save()
        refused = client.post(
            address, {**drawn, "confirm_username": sup2.username, "confirm_password": PASSWORD}
        )
        assert refused.status_code == 200 and escape(SIGNED_CHANGED) in main(refused)
        assert not SignOff.objects.exists()

    def test_only_eligible_staff_can_open_it(self, client, address, aud, manager):
        for who in (aud, manager):
            client.force_login(who)
            assert client.get(address).status_code == 403

    def test_a_stale_form_is_refused_before_the_password_is_checked(
        self, client, address, with_finding, sup2
    ):
        client.force_login(sup2)
        drawn = form_inputs(client.get(address))
        go(
            services.add_questions,
            sup2,
            with_finding,
            questions="Another?",
            reason="Cover the planned checks.",
        )
        response = client.post(
            address, {**drawn, "confirm_username": sup2.username, "confirm_password": "not checked"}
        )
        assert response.status_code == 200
        assert "Incorrect password." not in main(response)
        assert not SignOff.objects.exists()

    def test_a_summary_is_required(self, client, with_finding, sup):
        address = url("report-prepare", with_finding.pk)
        client.force_login(sup)
        drawn = form_inputs(client.get(address))
        response = client.post(address, {**drawn, "summary": ""})
        assert response.status_code == 200 and "summary" in response.context["form"].errors
        assert not SignOff.objects.exists()


class TestAcknowledging:
    def test_the_manager_acknowledges_with_the_password(self, client, reported, manager):
        address = url("acknowledge", reported.pk)
        client.force_login(manager)
        drawn = form_inputs(client.get(address))
        wrong = client.post(
            address, {**drawn, "confirm_username": manager.username, "confirm_password": "nope"}
        )
        assert wrong.status_code == 200 and fresh(reported).acknowledged_at is None
        response = client.post(
            address, {**drawn, "confirm_username": manager.username, "confirm_password": PASSWORD}
        )
        assert response.status_code == 302
        assert fresh(reported).acknowledged_at is not None

    def test_nobody_else_opens_it(self, client, reported, sup, aud):
        for who in (sup, aud):
            client.force_login(who)
            assert client.get(url("acknowledge", reported.pk)).status_code == 403


# --- the audit page in each status --------------------------------------------------------------


class TestAuditPage:
    def test_a_planned_audit(self, client, planned, tech):
        client.force_login(tech)
        response = client.get(url("detail", planned.pk))
        assert response.status_code == 200
        assert planned.number in main(response) and "Planned" in main(response)

    @pytest.mark.parametrize("fixture", ["with_finding", "reported", "closed"])
    def test_the_other_statuses_show_the_finding_code(
        self, client, request, fixture, tech, make_user
    ):
        audit = request.getfixturevalue(fixture)
        label = AuditStatus(fresh(audit).status).label
        for role_user in (tech, make_user("viewer_sup", "supervisor")):
            client.force_login(role_user)
            response = client.get(url("detail", audit.pk))
            assert response.status_code == 200
            body = main(response)
            assert f"{audit.number}-F1" in body
            assert label in body

    def test_each_actor_sees_the_page_in_every_status(
        self, client, request, aud, sup, manager, with_finding
    ):
        for who in (aud, sup, manager):
            client.force_login(who)
            assert client.get(url("detail", with_finding.pk)).status_code == 200

    def test_withdrawn_and_linked_records_are_drawn(self, client, with_finding, sup):
        finding = Finding.objects.get(audit=with_finding)
        extra = record(with_finding, sup, statement="Duplicate observation.")
        go(services.withdraw_finding, sup, with_finding, finding=extra, reason="Duplicate.")
        client.force_login(sup)
        body = main(client.get(url("detail", with_finding.pk)))
        assert f"{with_finding.number}-F1" in body and f"{with_finding.number}-F2" in body
        assert "Duplicate." in body
        assert finding.statement in body

    def test_a_missing_audit_is_not_found(self, client, sup, modules_on):
        client.force_login(sup)
        assert client.get(url("detail", 99999)).status_code == 404

    def test_the_page_names_the_module_off_message_for_follow_up(self, client, with_finding, sup):
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
        client.force_login(sup)
        assert client.get(url("detail", with_finding.pk)).status_code == 200
        finding = Finding.objects.get(audit=with_finding)
        address = url("finding-link", with_finding.pk, finding.pk)
        # The form is not offered (the reader is sent back with the reason); a post is refused
        # on the form with the message, not a 404.
        assert client.get(address).status_code == 302
        drawn = {"expected_revision": fresh(with_finding).revision}
        response = client.post(address, {**drawn, "number": "NC-000001"})
        assert response.status_code == 200
        assert escape(services.NC_OFF) in main(response)
        assert not FindingLink.objects.exists()


# --- the panel on the nonconformance and CAPA pages ---------------------------------------------

PANEL = "audit-findings-heading"


class TestAnsweringPanel:
    @pytest.fixture
    def nc(self, with_finding, sup):
        return nc_services.raise_nonconformance(
            actor=sup,
            title="Label printer jam",
            description="The printer jammed twice on the receiving bench.",
            source="equipment",
            severity="minor",
        )

    @pytest.fixture
    def capa(self, with_finding, sup):
        from nonconformance import capa_services

        return capa_services.raise_capa(
            actor=sup, title="Labelling", problem="Tubes unlabelled at receipt.", origin="audit"
        )

    @pytest.fixture
    def finding(self, with_finding):
        return Finding.objects.get(audit=with_finding)

    def pages(self, nc, capa):
        return {
            "nc": reverse("nonconformance:detail", args=[nc.pk]),
            "capa": reverse("nonconformance:capa-detail", args=[capa.pk]),
        }

    def link_both(self, audit, finding, nc, capa, sup):
        nc_link = go(
            services.link_record,
            sup,
            audit,
            finding=finding,
            number=nc.number,
            reason="Track follow-up work.",
        )
        capa_link = go(
            services.link_record,
            sup,
            audit,
            finding=finding,
            number=capa.number,
            reason="Track follow-up work.",
        )
        return nc_link, capa_link

    @pytest.mark.parametrize("which", ["nc", "capa"])
    def test_the_panel_names_the_finding_and_links_to_it(
        self, client, with_finding, finding, nc, capa, sup, tech, which
    ):
        self.link_both(with_finding, finding, nc, capa, sup)
        client.force_login(tech)
        response = client.get(self.pages(nc, capa)[which])
        assert response.status_code == 200
        body = text(response)
        code = f"{with_finding.number}-F{finding.number}"
        assert PANEL in body and code in body
        assert f"/audits/{with_finding.pk}/#finding-{finding.number}" in body

    @pytest.mark.parametrize("which", ["nc", "capa"])
    def test_nothing_while_the_audit_module_is_off(
        self, client, with_finding, finding, nc, capa, sup, which
    ):
        self.link_both(with_finding, finding, nc, capa, sup)
        LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
        client.force_login(sup)
        response = client.get(self.pages(nc, capa)[which])
        assert response.status_code == 200
        assert PANEL not in text(response)
        assert with_finding.number not in main(response)

    @pytest.mark.parametrize("which", ["nc", "capa"])
    def test_nothing_for_a_removed_link(self, client, with_finding, finding, nc, capa, sup, which):
        links = self.link_both(with_finding, finding, nc, capa, sup)
        # The database allows a link to be removed once, with who and why.
        FindingLink.objects.filter(pk__in=[link.pk for link in links]).update(
            removed_at=timezone.now(), removed_by=sup, removal_reason="Wrong record."
        )
        client.force_login(sup)
        response = client.get(self.pages(nc, capa)[which])
        assert response.status_code == 200
        assert PANEL not in text(response)
        assert with_finding.number not in main(response)

    @pytest.mark.parametrize("which", ["nc", "capa"])
    def test_nothing_for_a_record_no_finding_uses(self, client, nc, capa, sup, which):
        client.force_login(sup)
        assert PANEL not in text(client.get(self.pages(nc, capa)[which]))

    def test_each_record_shows_only_its_own_links(
        self, client, with_finding, finding, nc, capa, sup
    ):
        go(
            services.link_record,
            sup,
            with_finding,
            finding=finding,
            number=nc.number,
            reason="Track follow-up work.",
        )
        client.force_login(sup)
        assert PANEL in text(client.get(self.pages(nc, capa)["nc"]))
        assert PANEL not in text(client.get(self.pages(nc, capa)["capa"]))

    def test_the_panel_lists_every_live_finding_oldest_first(
        self, client, with_finding, finding, nc, sup
    ):
        second = record(with_finding, sup, statement="A second finding.")
        go(
            services.link_record,
            sup,
            with_finding,
            finding=finding,
            number=nc.number,
            reason="Track follow-up work.",
        )
        go(
            services.link_record,
            sup,
            with_finding,
            finding=second,
            number=nc.number,
            reason="Track follow-up work.",
        )
        client.force_login(sup)
        body = main(client.get(reverse("nonconformance:detail", args=[nc.pk])))
        first_code, second_code = (f"{with_finding.number}-F{n}" for n in (1, 2))
        assert body.index(first_code) < body.index(second_code)
