"""Public route contracts for the audit programme and the audit plan, with synthetic records."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils.html import escape

from accounts.models import CapabilityEnd
from accounts.roles import AUDIT_CAPABILITY
from core.models import AuditEvent, LabModule, SignOff
from internal_audits import services
from internal_audits.models import Audit, Programme, ProgrammeItem
from internal_audits.tests.conftest import PASSWORD, fresh, grant_audit
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_programme_services import add, approve, item_values, write

pytestmark = pytest.mark.django_db

READ = {"programme-list", "programme-detail", "programme-revision", "list", "detail"}
WRITE_EVENTS = {
    "programme-create": "audit_programme.created",
    "programme-edit": "audit_programme.updated",
    "programme-item-add": "audit_programme.item_added",
    "programme-item-edit": "audit_programme.item_updated",
    "programme-item-remove": "audit_programme.item_removed",
    "programme-approve": "audit_programme.approved",
    "create": "internal_audit.created",
    "plan": "internal_audit.plan_updated",
}
AUDIENCES = {
    "anonymous": "login",
    "inactive": "login",
    "no_role": "denied",
    "portal": "denied",
    "tech": "reader",
    "manager": "reader",
    "agent": "reader",
    "ended": "reader",
    "aud": "writer",
    "group_holder": "writer",
    "sup": "supervisor",
    "admin": "supervisor",
}


@pytest.fixture
def ended(make_user):
    user = grant_audit(make_user("former-auditor", "technical"))
    CapabilityEnd.objects.create(
        user=user,
        permission=user.user_permissions.get(codename=AUDIT_CAPABILITY),
        ends_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    return user


@pytest.fixture
def group_holder(make_user):
    user = make_user("group-auditor", "technical")
    group = Group.objects.create(name="audit operators")
    group.permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename=AUDIT_CAPABILITY)
    )
    user.groups.add(group)
    return user


@pytest.fixture
def inactive(make_user):
    return make_user("inactive-supervisor", "supervisor", is_active=False)


@pytest.fixture
def records(make_audit, sup):
    today = services.laboratory_today()
    programme = write(sup, period_from=today, period_to=today + timedelta(days=90))
    first = add(programme, sup, area="First synthetic area")
    approve(programme, sup)
    second = add(programme, sup, area="Another synthetic area")
    audit = make_audit(items=[first])
    return fresh(programme), first, second, audit


def routes(records):
    programme, item, _, audit = records
    pk = programme.pk
    return {
        "programme-list": url("programme-list"),
        "programme-detail": url("programme-detail", pk),
        "programme-revision": url("programme-revision", pk, 1),
        "programme-create": url("programme-create"),
        "programme-edit": url("programme-edit", pk),
        "programme-item-add": url("programme-item-add", pk),
        "programme-item-edit": url("programme-item-edit", pk, item.pk),
        "programme-item-remove": url("programme-item-remove", pk, item.pk),
        "programme-approve": url("programme-approve", pk),
        "list": url("list"),
        "detail": url("detail", audit.pk),
        "create": url("create") + f"?item={item.pk}",
        "plan": url("plan", audit.pk),
    }


def audience(client, request, who):
    if who != "anonymous":
        user = request.getfixturevalue(who)
        client.force_login(user)
        return user


def filled_forms(records, signer):
    programme, approved, _, audit = records
    pages = routes(records)
    drawing = Client()
    drawing.force_login(signer)
    approval = form_inputs(drawing.get(pages["programme-approve"]))
    details = {
        "title": "Changed programme",
        "approach": "Synthetic quality office coordinates the review.",
        "period_from": date(2027, 1, 1),
        "period_to": date(2027, 11, 30),
    }
    plan = {**drawing.get(pages["plan"]).context["form"].initial, "title": "Changed plan"}
    plan["laboratory"] = plan["laboratory"] or ""
    revision = {"expected_revision": programme.revision}
    return {
        "programme-create": details,
        "programme-edit": {**details, **revision, "reason": "Period changed."},
        "programme-item-add": {**item_values(area="New scope"), **revision},
        "programme-item-edit": {
            **item_values(area="Revised scope"),
            **revision,
            "change_reason": "Scope clarified.",
        },
        "programme-item-remove": {**revision, "reason": "No longer used."},
        "programme-approve": {
            **approval,
            "confirm_username": signer.username,
            "confirm_password": PASSWORD,
        },
        "create": {**plan, "items": [approved.pk]},
        "plan": {**plan, "items": [], "reason": "Remove this item."},
    }


def expected_status(who, page, method):
    level = AUDIENCES[who]
    if level == "login":
        return 302
    if level == "denied":
        return 403
    if page in READ:
        return 200
    if level == "reader" or (page == "programme-approve" and level != "supervisor"):
        return 403
    return 302 if method == "post" else 200


@pytest.mark.parametrize("who", AUDIENCES)
@pytest.mark.parametrize("method", ["get", "head", "post"])
def test_audiences_at_programme_and_audit_addresses(client, request, records, sup, who, method):
    user = audience(client, request, who)
    signer = user if AUDIENCES[who] == "supervisor" else sup
    data = filled_forms(records, signer) if method == "post" else {}
    for page, address in routes(records).items():
        # Each POST starts from the same programme, revision and plan.
        with transaction.atomic():
            before = AuditEvent.objects.count()
            response = getattr(client, method)(address, data.get(page, {}))
            expected = expected_status(who, page, method)
            assert response.status_code == expected, (page, who, method)
            if AUDIENCES[who] == "login":
                assert "/login" in response["Location"], (page, who)
            if method == "head":
                assert response.content == b""
            assert "no-store" in response["Cache-Control"], (page, who)
            if method == "post" and expected == 302 and AUDIENCES[who] != "login":
                assert AuditEvent.objects.filter(action=WRITE_EVENTS[page], actor=user).exists()
                assert AuditEvent.objects.count() > before
            elif (
                page == "programme-approve"
                and method == "post"
                and AUDIENCES[who] in {"reader", "writer"}
            ):
                assert AuditEvent.objects.count() == before + 1
                assert AuditEvent.objects.filter(action="signing.refused", actor=user).exists()
            else:
                assert AuditEvent.objects.count() == before
            transaction.set_rollback(True)


@pytest.mark.parametrize("who", AUDIENCES)
def test_module_off_at_each_address_for_all_methods(client, request, records, who):
    audience(client, request, who)
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    for address in routes(records).values():
        for method in ("get", "head", "post"):
            response = getattr(client, method)(address)
            assert response.status_code == 404, (address, who, method)


@pytest.mark.parametrize("method", ["get", "head", "post"])
def test_programme_owns_its_items_and_revision_numbers(client, records, sup, method):
    programme, first, _, audit = records
    other = write(sup, title="Separate programme")
    foreign = add(other, sup, area="Separate item")
    approve(other, sup)
    add(other, sup)
    approve(other, sup)
    client.force_login(sup)
    # Both programmes have a real revision 1. Revision 2 only exists on the second.
    for obj in [programme, other]:
        response = getattr(client, method)(url("programme-revision", obj.pk, 1))
        assert response.status_code == 200
        assert response.context["facts"]["programme"]["id"] == obj.pk
    missing = 999_999
    for name, args in [
        ("programme-detail", [missing]),
        ("programme-edit", [missing]),
        ("programme-approve", [missing]),
        ("programme-item-add", [missing]),
        ("programme-item-edit", [programme.pk, foreign.pk]),
        ("programme-item-remove", [other.pk, first.pk]),
        ("programme-item-edit", [programme.pk, missing]),
        ("programme-item-remove", [programme.pk, missing]),
        ("programme-revision", [programme.pk, 2]),
        ("programme-revision", [missing, 1]),
        ("detail", [audit.pk + missing]),
        ("plan", [audit.pk + missing]),
    ]:
        assert getattr(client, method)(url(name, *args)).status_code == 404, (name, args, method)
    assert fresh(foreign).removed_at is None and fresh(first).removed_at is None


@pytest.mark.parametrize("change", ["module_off", "role_removed", "grant_removed"])
def test_open_forms_recheck_module_or_permission_on_save(client, records, admin, sup, aud, change):
    operator = sup if change != "grant_removed" else aud
    client.force_login(operator)
    pages = routes(records)
    data = filled_forms(records, sup)
    forms = list(WRITE_EVENTS)
    if change == "grant_removed":
        forms.remove("programme-approve")
    for name in forms:
        assert client.get(pages[name]).status_code == 200
    if change == "module_off":
        administrator = Client()
        administrator.force_login(admin)
        switch = reverse("lab-module", args=["internal_audits"])
        state = administrator.get(switch).context["form"].initial
        assert administrator.post(switch, {**state, "reason": "Pause audits."}).status_code == 302
        expected = 404
    elif change == "role_removed":
        sup.groups.clear()
        expected = 403
    else:
        aud.user_permissions.remove(aud.user_permissions.get(codename=AUDIT_CAPABILITY))
        expected = 403

    counts = [
        (model, model.objects.count())
        for model in (AuditEvent, Programme, ProgrammeItem, Audit, SignOff)
    ]
    for name in forms:
        assert client.post(pages[name], data[name]).status_code == expected, (name, change)
    for model, count in counts:
        assert model.objects.count() == count
    assert fresh(records[0]).revision == records[0].revision
    assert fresh(records[3]).revision == records[3].revision


@pytest.mark.parametrize("screen", ["create", "plan"])
def test_plan_displays_the_reason_when_its_only_offered_item_is_removed(
    client, records, make_audit, aud, sup, screen
):
    programme, item, _, _ = records
    audit = make_audit()
    address = url("plan", audit.pk) if screen == "plan" else url("create") + f"?item={item.pk}"
    client.force_login(aud)
    form = client.get(address).context["form"]
    assert list(form.fields["items"].queryset) == [item]
    # The new audit needs its people and dates filled in. Both forms name the one offered item.
    data = {**client.get(url("plan", audit.pk)).context["form"].initial, **form.initial}
    data.update(
        title="Audit with selected item",
        laboratory=data["laboratory"] or "",
        items=[item.pk],
        reason="Check the approved area.",
    )
    colleague = Client()
    colleague.force_login(sup)
    remove = url("programme-item-remove", programme.pk, item.pk)
    removal = colleague.get(remove).context["form"].initial
    assert colleague.post(remove, {**removal, "reason": "Scope retired."}).status_code == 302

    before = Audit.objects.count()
    response = client.post(address, data)
    assert response.status_code == 200
    assert Audit.objects.count() == before and fresh(audit).revision == audit.revision
    assert response.context["form"]["title"].value() == "Audit with selected item"
    (error,) = response.context["form"]["items"].errors
    shown = escape(error) in main(response)
    assert shown, f"Programme items validation message absent from the rendered form: {error}"


def test_every_staff_audience_reads_the_programme_and_plan_changes(client, request, records, aud):
    programme, item, _, audit = records
    pages = routes(records)
    client.force_login(aud)
    edit = client.get(pages["programme-item-edit"]).context["form"].initial
    reason = "Clarify the scope for the next review."
    edit.update(
        area="Revised synthetic area", laboratory=edit["laboratory"] or "", change_reason=reason
    )
    assert client.post(pages["programme-item-edit"], edit).status_code == 302
    plan = client.get(pages["plan"]).context["form"].initial
    plan["laboratory"] = plan["laboratory"] or ""
    assert (
        client.post(pages["plan"], {**plan, "items": [], "reason": "Remove this item."}).status_code
        == 302
    )
    for who, access in AUDIENCES.items():
        if access in {"login", "denied"}:
            continue
        reader = Client()
        audience(reader, request, who)
        history = main(reader.get(pages["programme-detail"])).split('id="history-heading"')[1]
        assert reason in history and f"Item {item.number}" in history, who
        assert item.area not in history and edit["area"] not in history, who
        assert "Revision 1" in history and "Programme approved" in history, who
        detail = reader.get(pages["detail"])
        change = next(
            entry for entry in detail.context["history"] if entry["title"] == "Plan changed"
        )
        code = f"{programme.number} item {item.number}"
        assert ("Programme items", code, "None") in change["changes"], who
        assert code in main(detail).split('id="history-heading"')[1], (audit.number, who)
