"""Route contracts for synthetic audits whose actions are currently available."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import resolve, reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import AUDIT_CAPABILITY
from attachments.inspection import inspect_bytes
from core import modules
from core.models import AuditEvent
from internal_audits import assessment_links, assessment_services, services
from internal_audits.models import Audit, ExternalAssessment, FindingLink
from internal_audits.tests.conftest import fresh, go, grant_audit, prepare_and_sign
from internal_audits.tests.test_assessment_pages import record_visit
from internal_audits.tests.test_pages import (
    all_routes,
    assessment_routes,
    programme_routes,
    record,
    url,
)
from internal_audits.urls import urlpatterns
from nonconformance import capa_services
from nonconformance import services as nc_services
from nonconformance.models import Capa, Nonconformance

pytestmark = pytest.mark.django_db

READ = {
    "list",
    "finding-list",
    "detail",
    "classes",
    "nc-detail",
    "capa-detail",
    "file-download",
    "programme-list",
    "programme-detail",
    "programme-revision",
    "summary",
    "assessment-list",
    "assessment-detail",
}
PLAN = {
    "create",
    "plan",
    "manager",
    "questions-add",
    "question-edit",
    "question-remove",
    # The audit programme: audit staff keep it (supervisors approve it, below).
    "programme-create",
    "programme-edit",
    "programme-item-add",
    "programme-item-edit",
    "programme-item-remove",
}
FOLLOW = {"finding-link", "finding-unlink", "finding-nc"}
MANAGE_ASSESSMENTS = {
    "assessment-create",
    "assessment-edit",
    "external-finding-add",
    "external-finding-edit",
    "external-finding-complete",
    "external-finding-withdraw",
    "external-finding-nc",
    "external-link-remove",
}
RECORD = {
    "statement",
    "question-answer",
    "finding-add",
    "finding-edit",
    "finding-withdraw",
    "examined-add",
    "examined-record",
    "examined-remove",
    "files-add",
}
# Read by GET only: any other method is refused (405) once signed in, before the role is checked.
GET_ONLY = {"file-download", "file-downloads"}
# Read by GET and HEAD only: a POST is refused (405) once signed in, before the role is checked.
SAFE_ONLY = {"summary", "assessment-list", "assessment-detail"}
AUDITOR = READ | PLAN | FOLLOW | RECORD | MANAGE_ASSESSMENTS | {"finding-close"}
SUPERVISOR = (
    READ
    | PLAN
    | FOLLOW
    | MANAGE_ASSESSMENTS
    | {
        "finding-capa",
        "finding-close",
        "file-downloads",
        "file-withdraw",
        "programme-approve",
        "external-finding-capa",
    }
)
AUDIENCES = {
    "anonymous": set(),
    "inactive": set(),
    "no_role": set(),
    "portal": set(),
    "tech": READ,
    "agent": READ,
    "account_manager": READ,
    "expired": READ,
    "planner": READ | PLAN | FOLLOW | MANAGE_ASSESSMENTS,
    "manager": READ | FOLLOW | {"acknowledge"},
    "aud": AUDITOR,
    "aud2": AUDITOR | {"start", "report-prepare"},
    "sup": SUPERVISOR,
    "admin": SUPERVISOR | {"report"},
}


def method_not_allowed(name, method):
    return (name in GET_ONLY and method != "get") or (name in SAFE_ONLY and method == "post")


def record_external_finding(assessment, actor, *, reference="A.1"):
    return assessment_services.add_finding(
        actor=actor,
        assessment=assessment,
        expected_revision=fresh(assessment).revision,
        reference=reference,
        statement="A second reviewer was needed.",
        due_on=assessment.visited_on,
        owner=actor,
        plan="Assign another reviewer.",
        reason="Record the assessor's finding.",
    )


@pytest.fixture
def account_manager(make_user):
    return make_user("review_manager_elsewhere", "account_manager")


@pytest.fixture
def planner(make_user):
    return grant_audit(make_user("review_planner", "technical"))


@pytest.fixture
def expired(make_user):
    user = grant_audit(make_user("review_expired", "technical"))
    CapabilityEnd.objects.create(
        user=user,
        permission=user.user_permissions.get(codename=AUDIT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )
    return user


@pytest.fixture
def inactive(make_user):
    return make_user("review_inactive", "supervisor", is_active=False)


@pytest.fixture
def addresses(make_audit, aud, aud2, sup, lis):
    """Each route points to a record its authorized operator can open."""
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="", other_classes="Observation"
    )

    def plan():
        return make_audit(lead=aud2, auditors=[aud])

    def start():
        audit = plan()
        for auditor in (aud, aud2):
            go(
                services.state_independence,
                auditor,
                audit,
                reason="The work selected is outside my responsibilities.",
            )
        go(services.start, aud2, audit, reason="The audit team is ready to begin.")
        return audit

    planned = plan()
    (editable,) = go(
        services.add_questions,
        sup,
        planned,
        questions="Is the rota current?",
        reason="Cover the planned checks.",
    )
    running = start()
    (answered,) = go(
        services.add_questions,
        sup,
        running,
        questions="Is a rota available?",
        reason="Cover the planned checks.",
    )
    go(
        services.answer_question,
        aud,
        running,
        question=answered,
        answer="conforming",
        reason="Record the outcome of the inspection.",
    )
    finding = record(running, aud)
    nc = nc_services.raise_nonconformance(
        actor=sup,
        title="Inspection",
        description="Review example",
        source="audit",
        severity="minor",
    )
    capa = capa_services.raise_capa(actor=sup, title="Follow-up", problem="Review", origin="audit")
    link = go(
        services.link_record,
        aud,
        running,
        finding=finding,
        number=nc.number,
        reason="Track follow-up work.",
    )
    go(
        services.link_record,
        aud,
        running,
        finding=finding,
        number=capa.number,
        reason="Track follow-up work.",
    )
    reported = start()
    reported_finding = record(reported, aud)
    prepare_and_sign(aud2, reported, summary="Review of rota complete.")
    examined = go(
        services.add_examined,
        aud,
        running,
        kind="quality",
        number=nc.number,
        note="",
        reason="Support the audit conclusions.",
    )
    (audit_file,) = go(
        services.add_files,
        aud,
        running,
        description="Balance log",
        files=[inspect_bytes("balance-log.txt", b"08:00 ok\n")],
        reason="Keep the supporting evidence.",
    )
    go(
        services.prepare_report,
        aud2,
        running,
        summary="Review complete.",
        reason="The team has completed its review.",
    )
    routes = all_routes(running, answered, finding, link, examined, audit_file)
    routes.update(
        {
            "start": url("start", planned.pk),
            "statement": url("statement", planned.pk),
            "question-edit": url("question-edit", planned.pk, editable.pk),
            "question-remove": url("question-remove", planned.pk, editable.pk),
            "manager": url("manager", reported.pk),
            "acknowledge": url("acknowledge", reported.pk),
            "finding-close": url("finding-close", reported.pk, reported_finding.pk),
        }
    )
    routes.update(programme_routes(aud, sup))
    assessment = record_visit(sup)
    external_finding = record_external_finding(assessment, sup)
    assessment_links.open_nonconformance(
        actor=sup,
        assessment=assessment,
        expected_revision=fresh(assessment).revision,
        finding=external_finding,
        title="Review checks",
        description="Review of the approval process.",
        severity="minor",
        reason="Track the follow-up.",
    )
    routes.update(
        assessment_routes(assessment.pk, external_finding.pk, external_finding.links.get().pk)
    )
    assert set(routes) == {route.name for route in urlpatterns}
    routes["nc-detail"] = reverse("nonconformance:detail", args=[nc.pk])
    routes["capa-detail"] = reverse("nonconformance:capa-detail", args=[capa.pk])
    return routes


@pytest.mark.parametrize("audience", AUDIENCES)
def test_route_access_and_cache_policy(client, addresses, request, audience):
    if audience != "anonymous":
        client.force_login(request.getfixturevalue(audience))

    events = AuditEvent.objects.filter(
        object_type__in=(Audit._meta.label_lower, ExternalAssessment._meta.label_lower)
    )
    events_before = events.count()
    for name, address in addresses.items():
        for method in ("get", "head", "post"):
            response = getattr(client, method)(address)
            context = (audience, method, name)
            if audience in {"anonymous", "inactive"}:
                assert response.status_code == 302, context
                assert "login" in response["Location"], context
            elif method_not_allowed(name, method):
                assert response.status_code == 405, context
            else:
                allowed = name in AUDIENCES[audience]
                if name == "classes" and method == "post":
                    allowed = audience in {"sup", "admin"}
                if name == "report" and audience in {"sup", "aud2"}:
                    # Both worked on this audit, so opening the page explains the refusal.
                    assert response.status_code == (200 if method == "post" else 302), context
                else:
                    assert response.status_code == (200 if allowed else 403), context
                if allowed and method == "get" and name in {"nc-detail", "capa-detail"}:
                    assert 'id="audit-findings-heading"' in response.content.decode(), context
            assert "no-store" in response.headers.get("Cache-Control", "").split(", "), context
            if method == "head":
                assert response.content == b"", context

    assert events.count() == events_before


@pytest.mark.parametrize("audience", AUDIENCES)
def test_disabled_modules_have_no_routes(client, addresses, admin, request, audience):
    for module in ("internal_audits", "nonconformance"):
        modules.set_enabled(
            actor=admin, key=module, enabled=False, expected_revision=1, reason="Example pause."
        )
    if audience != "anonymous":
        client.force_login(request.getfixturevalue(audience))
    for name, address in addresses.items():
        for method in ("get", "head", "post"):
            assert getattr(client, method)(address).status_code == 404, (audience, method, name)


def test_switching_audits_off_after_opening_the_question_form(client, addresses, admin):
    client.force_login(admin)
    page = client.get(addresses["questions-add"])
    revision = page.context["form"]["expected_revision"].value()
    audit = page.context["audit"]
    modules.set_enabled(
        actor=admin, key="internal_audits", enabled=False, expected_revision=1, reason="Pause."
    )
    response = client.post(
        addresses["questions-add"], {"expected_revision": revision, "questions": "Another shift?"}
    )
    assert response.status_code == 404
    assert Audit.objects.get(pk=audit.pk).revision == revision
    assert not audit.questions.filter(text="Another shift?").exists()
    for name in ("nc-detail", "capa-detail"):
        response = client.get(addresses[name])
        assert response.status_code == 200
        assert 'id="audit-findings-heading"' not in response.content.decode()


@pytest.mark.parametrize(
    ("route", "fields"),
    [
        ("finding-link", {"number": "NC-000001"}),
        (
            "finding-nc",
            {"title": "Example NC", "description": "Example record.", "severity": "minor"},
        ),
        ("finding-capa", {"title": "Example CAPA", "problem": "Example record."}),
    ],
)
def test_follow_up_form_checks_the_nc_switch_at_save(client, addresses, admin, route, fields):
    client.force_login(admin)
    form_page = client.get(addresses[route])
    revision = form_page.context["form"]["expected_revision"].value()
    audit = form_page.context["audit"]

    def counts():
        return (Nonconformance.objects.count(), Capa.objects.count(), FindingLink.objects.count())

    before = counts()
    modules.set_enabled(
        actor=admin, key="nonconformance", enabled=False, expected_revision=1, reason="Pause."
    )
    response = client.post(
        addresses[route], {"expected_revision": revision, "reason": "Arrange follow-up.", **fields}
    )
    assert response.status_code == 200
    assert services.NC_OFF in response.context["form"].non_field_errors()
    assert counts() == before
    assert Audit.objects.get(pk=audit.pk).revision == revision
    assert client.get(addresses[route])["Location"] == addresses["detail"]


@pytest.mark.parametrize(
    ("name", "arg_count"),
    [
        (str(route.name), len(route.pattern.converters))
        for route in urlpatterns
        if route.pattern.converters
    ],
)
def test_absent_audit_addresses_answer_not_found(client, modules_on, sup, name, arg_count):
    client.force_login(sup)
    assert not Audit.objects.exists()
    assert not ExternalAssessment.objects.exists()
    address = url(name, *([1] * arg_count))
    for method in ("get", "head", "post"):
        response = getattr(client, method)(address)
        assert response.status_code == (405 if method_not_allowed(name, method) else 404)
        assert "no-store" in response.headers.get("Cache-Control", "")


def test_absent_child_of_existing_audit_answers_not_found(client, addresses, sup):
    client.force_login(sup)
    for route in urlpatterns:
        if len(route.pattern.converters) < 2:
            continue
        kwargs = resolve(addresses[route.name]).kwargs
        child_key = next(reversed(kwargs))
        # A valid synthetic parent and, for an unlink, its real finding.
        kwargs[child_key] = 1_000_000_000
        address = reverse(f"internal_audits:{route.name}", kwargs=kwargs)
        for method in ("get", "head", "post"):
            response = getattr(client, method)(address)
            expected = 405 if method_not_allowed(route.name, method) else 404
            assert response.status_code == expected, (method, route.name)
            assert "no-store" in response.headers.get("Cache-Control", "")


def test_planning_fields_list_only_staff_who_can_be_named_auditors(
    client, modules_on, sup, admin, aud, planner, expired, inactive, portal, no_role, make_user
):
    group = Group.objects.create(name="Example audit grant")
    group.permissions.add(aud.user_permissions.get(codename=AUDIT_CAPABILITY))
    grouped = make_user("review_group_holder", "account_manager")
    grouped.groups.add(group)
    client.force_login(sup)
    form = client.get(url("create")).context["form"]
    for field in ("lead", "auditors"):
        listed = set(form.fields[field].queryset)
        assert listed == {sup, admin, aud, planner, grouped}
        assert listed.isdisjoint({expired, inactive, portal, no_role})
