# ruff: noqa: F811
"""Audit programme pages: every route for every audience, the module switch, stale and forged
posts, the approval page, a revision whose sign-off does not hold, "Plan an audit" from an item,
the plan form's items and the history's content. Synthetic data only."""

from datetime import date

import pytest
from django.db import connection
from django.urls import reverse
from django.utils.html import escape

from core.models import LabModule, SignOff
from internal_audits import programme_services as ps
from internal_audits import services
from internal_audits.models import AuditCoverage, Programme, ProgrammeApproval, ProgrammeItem
from internal_audits.tests.conftest import PASSWORD, fresh
from internal_audits.tests.test_pages import main
from internal_audits.tests.test_programme_services import (  # noqa: F401  (fixtures and helpers)
    add,
    approve,
    edit,
    programme,
    remove,
    update,
    write,
)
from nonconformance.signing import SIGNED_CHANGED

pytestmark = pytest.mark.django_db

STAFF = ["sup", "aud", "aud2", "tech", "agent", "manager", "admin"]
KEEPERS = ["sup", "aud", "aud2", "admin"]
NOT_KEEPERS = ["tech", "agent", "manager"]


def url(name, *args):
    return reverse(f"internal_audits:{name}", args=args)


def text(response):
    return response.content.decode()


@pytest.fixture
def pages(programme, aud, sup):  # noqa: F811
    """Programme with item 1 approved (revision 1) and item 2 added since: Changed since approval,
    ready to approve again. Returns the route table."""
    first = add(programme, aud, area="Receiving", audits_due=4)
    approve(programme, sup)
    second = add(programme, aud, area="Reporting", audits_due=1)
    pk = programme.pk
    return {
        "programme-list": url("programme-list"),
        "programme-create": url("programme-create"),
        "programme-detail": url("programme-detail", pk),
        "programme-edit": url("programme-edit", pk),
        "programme-item-add": url("programme-item-add", pk),
        "programme-item-edit": url("programme-item-edit", pk, second.pk),
        "programme-item-remove": url("programme-item-remove", pk, second.pk),
        "programme-approve": url("programme-approve", pk),
        "programme-revision": url("programme-revision", pk, 1),
        "first": first,
        "second": second,
    }


READS = ["programme-list", "programme-detail", "programme-revision"]
FORMS = [
    "programme-create",
    "programme-edit",
    "programme-item-add",
    "programme-item-edit",
    "programme-item-remove",
]
ROUTES = [*READS, *FORMS, "programme-approve"]


# ------------------------------------------------------------------------------ audiences


@pytest.mark.parametrize("route", ROUTES)
def test_anonymous_goes_to_sign_in(client, pages, route):
    for response in (client.get(pages[route]), client.post(pages[route], {})):
        assert response.status_code == 302 and "/login" in response["Location"].lower()


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("who", ["portal", "no_role"])
def test_portal_and_no_role_are_refused(client, pages, route, who, request):
    client.force_login(request.getfixturevalue(who))
    assert client.get(pages[route]).status_code == 403
    assert client.post(pages[route], {}).status_code == 403


@pytest.mark.parametrize("route", READS)
@pytest.mark.parametrize("who", STAFF)
def test_every_staff_role_reads(client, pages, route, who, request):
    client.force_login(request.getfixturevalue(who))
    assert client.get(pages[route]).status_code == 200


@pytest.mark.parametrize("route", FORMS)
@pytest.mark.parametrize("who", KEEPERS)
def test_audit_staff_open_the_forms(client, pages, route, who, request):
    client.force_login(request.getfixturevalue(who))
    assert client.get(pages[route]).status_code == 200


@pytest.mark.parametrize("route", FORMS)
@pytest.mark.parametrize("who", NOT_KEEPERS)
def test_staff_without_the_audit_grant_are_refused_the_forms(client, pages, route, who, request):
    client.force_login(request.getfixturevalue(who))
    assert client.get(pages[route]).status_code == 403
    assert client.post(pages[route], {}).status_code == 403


@pytest.mark.parametrize("who", ["sup", "admin"])
def test_supervisors_open_the_approval(client, pages, who, request):
    client.force_login(request.getfixturevalue(who))
    page = client.get(pages["programme-approve"])
    assert page.status_code == 200
    assert "Reporting" in text(page), "The page shows what is signed."


@pytest.mark.parametrize("who", ["aud", "aud2", *NOT_KEEPERS])
def test_only_supervisors_approve(client, pages, who, programme, request):
    client.force_login(request.getfixturevalue(who))
    assert client.get(pages["programme-approve"]).status_code == 403
    response = client.post(
        pages["programme-approve"],
        {"expected_revision": fresh(programme).revision, "confirm_password": PASSWORD},
    )
    assert response.status_code == 403
    assert fresh(programme).approved_revision == 1


def test_buttons_follow_the_reader(client, pages, programme, aud, tech, sup):
    detail = pages["programme-detail"]
    client.force_login(tech)
    body = text(client.get(detail))
    assert pages["programme-edit"] not in body and pages["programme-approve"] not in body
    client.force_login(aud)
    body = text(client.get(detail))
    assert pages["programme-edit"] in body and pages["programme-approve"] not in body
    client.force_login(sup)
    assert pages["programme-approve"] in text(client.get(detail))


def test_unknown_programme_item_and_revision_are_404(client, pages, programme, sup):
    client.force_login(sup)
    assert client.get(url("programme-detail", 999_999)).status_code == 404
    assert client.get(url("programme-revision", programme.pk, 7)).status_code == 404
    other = write(sup)
    assert client.get(url("programme-item-edit", other.pk, pages["second"].pk)).status_code == 404


# ------------------------------------------------------------------------------ module off


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("who", ["sup", "aud", "tech", "portal", "no_role"])
def test_module_off_is_404_for_every_route_and_method(client, pages, route, who, request):
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    client.force_login(request.getfixturevalue(who))
    assert client.get(pages[route]).status_code == 404
    assert client.post(pages[route], {}).status_code == 404


@pytest.mark.parametrize("route", ROUTES)
def test_module_off_is_404_before_sign_in_too(client, pages, route):
    LabModule.objects.filter(key="internal_audits").update(is_enabled=False)
    assert client.get(pages[route]).status_code == 404


# ------------------------------------------------------------------------------ forms


def test_write_a_programme(client, modules_on, aud):
    client.force_login(aud)
    response = client.post(
        url("programme-create"),
        {
            "title": "Programme 2028",
            "period_from": "2028-01-01",
            "period_to": "2028-12-31",
            "approach": "Quality lead plans; director receives the reports.",
        },
    )
    made = Programme.objects.get()
    assert response.status_code == 302 and response["Location"] == url("programme-detail", made.pk)
    assert made.created_by == aud


def test_the_form_refuses_an_end_before_the_start(client, modules_on, aud):
    client.force_login(aud)
    response = client.post(
        url("programme-create"),
        {"title": "T", "period_from": "2028-02-01", "period_to": "2028-01-01", "approach": "A"},
    )
    assert response.status_code == 200 and not Programme.objects.exists()


def test_edit_once_approved_asks_for_a_reason(client, pages, programme, aud):
    client.force_login(aud)
    page = client.get(pages["programme-edit"])
    assert page.context["form"].fields["reason"].required
    data = {**page.context["form"].initial, "title": "Retitled"}
    refused = client.post(pages["programme-edit"], data)
    assert refused.status_code == 200 and fresh(programme).title == "Programme 2027"
    done = client.post(pages["programme-edit"], {**data, "reason": "Scope widened."})
    assert done.status_code == 302 and fresh(programme).title == "Retitled"


def test_item_edit_asks_for_a_reason_even_before_approval(client, pages, aud):
    client.force_login(aud)
    waiting = client.get(pages["programme-item-edit"])
    assert waiting.context["form"].fields["change_reason"].required
    approved_url = url("programme-item-edit", pages["first"].programme_id, pages["first"].pk)
    approved = client.get(approved_url)
    assert approved.context["form"].fields["change_reason"].required


def test_remove_an_item_with_a_reason(client, pages, aud, programme):
    client.force_login(aud)
    page = client.get(pages["programme-item-remove"])
    data = {"expected_revision": page.context["form"].initial["expected_revision"]}
    assert client.post(pages["programme-item-remove"], data).status_code == 200
    done = client.post(pages["programme-item-remove"], {**data, "reason": "Out of scope."})
    assert done.status_code == 302
    assert fresh(pages["second"]).removal_reason == "Out of scope."
    assert client.get(pages["programme-item-edit"]).status_code in (200, 302)


@pytest.mark.parametrize("route", ["programme-edit", "programme-item-add"])
def test_a_stale_post_shows_the_message_and_keeps_the_input(client, pages, programme, aud, route):
    client.force_login(aud)
    page = client.get(pages[route])
    stale = page.context["form"].initial["expected_revision"]
    add(programme, aud, area="Added meanwhile")  # the programme moves on
    typed = {
        "expected_revision": stale,
        "title": "Typed title KEEPME",
        "period_from": "2027-01-01",
        "period_to": "2027-12-31",
        "approach": "Typed approach KEEPME",
        "reason": "Typed reason KEEPME",
        "area": "Typed area KEEPME",
        "processes": "",
        "requirements": "",
        "audits_due": "2",
        "factors": ["importance"],
    }
    response = client.post(pages[route], typed)
    body = text(response)
    assert response.status_code == 200
    assert ps.STALE in body and "KEEPME" in body
    assert fresh(programme).title == "Programme 2027"
    assert not ProgrammeItem.objects.filter(area="Typed area KEEPME").exists()


def test_a_stale_item_post_is_refused(client, pages, programme, aud):
    client.force_login(aud)
    page = client.get(pages["programme-item-edit"])
    stale = page.context["form"].initial["expected_revision"]
    add(programme, aud, area="Added meanwhile")
    data = {**page.context["form"].initial, "expected_revision": stale, "area": "Typed KEEPME"}
    data["laboratory"] = data["laboratory"] or ""
    data["factors"] = ["importance"]
    data["change_reason"] = "Revise the risk assessment."
    response = client.post(pages["programme-item-edit"], data)
    assert response.status_code == 200 and ps.STALE in text(response)
    assert "Typed KEEPME" in text(response)
    assert fresh(pages["second"]).area == "Reporting"


# ------------------------------------------------------------------------------ the approval


def drawn(client, pages):
    page = client.get(pages["programme-approve"])
    form = page.context["form"]
    return {
        "expected_revision": form.initial["expected_revision"],
        "shown_digest": form.initial["shown_digest"],
        "signing_policy_revision": form["signing_policy_revision"].value(),
        "history_boundary": form["history_boundary"].value(),
        "reason": "The programme covers the required areas.",
        "confirm_username": page.wsgi_request.user.username,
        "confirm_password": PASSWORD,
    }


def test_approving_through_the_page(client, pages, programme, sup):
    client.force_login(sup)
    response = client.post(pages["programme-approve"], drawn(client, pages))
    assert response.status_code == 302 and response["Location"] == url(
        "programme-detail", programme.pk
    )
    assert fresh(programme).approved_revision == 2
    assert fresh(pages["second"]).approved_in == 2
    assert ProgrammeApproval.objects.filter(programme=programme).count() == 2


def test_a_wrong_password_does_not_approve(client, pages, programme, sup):
    client.force_login(sup)
    data = {**drawn(client, pages), "confirm_password": "not-the-password"}
    assert client.post(pages["programme-approve"], data).status_code == 200
    assert fresh(programme).approved_revision == 1


def test_a_programme_changed_after_the_page_was_drawn_is_not_signed(
    client, pages, programme, aud, sup
):
    client.force_login(sup)
    data = drawn(client, pages)
    add(programme, aud, area="Added after the page was drawn")
    response = client.post(pages["programme-approve"], data)
    assert response.status_code == 200
    assert ps.STALE in text(response)
    assert fresh(programme).approved_revision == 1
    assert ProgrammeApproval.objects.filter(programme=programme).count() == 1
    # The page drawn again shows the new item; signing it then works.
    assert "Added after the page was drawn" in text(client.get(pages["programme-approve"]))
    assert client.post(pages["programme-approve"], drawn(client, pages)).status_code == 302


def test_a_digest_that_does_not_match_what_is_shown_is_not_signed(client, pages, programme, sup):
    client.force_login(sup)
    sign_offs = SignOff.objects.count()
    data = {**drawn(client, pages), "shown_digest": "0" * 64}
    response = client.post(pages["programme-approve"], data)
    assert response.status_code == 200 and escape(SIGNED_CHANGED) in text(response)
    assert fresh(programme).approved_revision == 1 and SignOff.objects.count() == sign_offs


def test_nothing_to_approve_sends_back_with_the_reason(client, pages, programme, aud, sup):
    approve(programme, sup)
    client.force_login(sup)
    response = client.get(pages["programme-approve"], follow=True)
    assert response.redirect_chain == [(url("programme-detail", programme.pk), 302)]
    assert escape(ps.APPROVED_ALREADY) in text(response)


# ------------------------------------------------------------------------------ revision pages


def tamper(sign_off_id, **columns):
    """Change a stored sign-off the way only a database administrator could."""
    sets = ", ".join(f"{name} = %s" for name in columns)
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            f"UPDATE {SignOff._meta.db_table} SET {sets} WHERE id = %s",
            [*columns.values(), sign_off_id],
        )


def test_a_revision_shows_what_was_signed(client, pages, programme, sup):
    client.force_login(sup)
    page = client.get(pages["programme-revision"])
    body = main(page)
    assert "Signed by" in body and "Receiving" in body
    assert "Does not match what was signed" not in body
    assert page.context["facts"]["revision"] == 1


@pytest.mark.parametrize(
    "columns",
    [{"checksum": "0" * 64}, {"meaning": "reviewed"}, {"record_id": 987654}],
)
def test_a_sign_off_that_does_not_hold_is_not_shown_as_signed(
    client, pages, programme, sup, columns
):
    approval = ProgrammeApproval.objects.get(programme=programme, number=1)
    tamper(approval.sign_off_id, **columns)
    client.force_login(sup)
    page = client.get(pages["programme-revision"])
    body = main(page)
    assert page.status_code == 200
    assert "Does not match what was signed" in body
    assert "Signed by" not in body and "What was approved" not in body
    assert "Receiving" not in body and "Horizontal and vertical" not in body
    assert "Does not match what was signed" in main(client.get(pages["programme-detail"]))


def test_a_revision_signed_for_another_programme_is_not_shown(client, pages, programme, sup, aud):
    other = write(aud)
    add(other, aud, area="Other area")
    approve(other, sup)
    mine = ProgrammeApproval.objects.get(programme=programme, number=1)
    theirs = ProgrammeApproval.objects.get(programme=other, number=1)
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            "UPDATE internal_audits_programmeapproval SET sign_off_id = %s WHERE id = %s",
            [theirs.sign_off_id + 1000, mine.pk],
        )
        cursor.execute(
            "UPDATE internal_audits_programmeapproval SET sign_off_id = %s WHERE id = %s",
            [mine.sign_off_id, theirs.pk],
        )
        cursor.execute(
            "UPDATE internal_audits_programmeapproval SET sign_off_id = %s WHERE id = %s",
            [theirs.sign_off_id, mine.pk],
        )
    client.force_login(sup)
    body = main(client.get(pages["programme-revision"]))
    assert "Does not match what was signed" in body and "Other area" not in body


# ------------------------------------------------------------------------------ the programme page


def test_the_page_shows_coverage_waiting_and_removed_items(client, pages, programme, aud, sup):
    removed = add(programme, aud, area="Dropped area")
    remove(programme, aud, removed, reason="No longer in scope.")
    client.force_login(sup)
    body = text(client.get(pages["programme-detail"]))
    assert "Waiting for approval" in body
    assert "Removed items" in body and "No longer in scope." in body
    assert "Not yet due" in body or "Due" in body or "Overdue" in body


def test_the_history_holds_coded_values_not_stored_text(client, programme, aud, sup):
    marked = write(aud, title="TITLEMARK programme")
    marked = Programme.objects.get(pk=marked.pk)
    item = add(
        marked,
        aud,
        area="AREAMARK",
        processes="PROCMARK",
        requirements="REQMARK",
        reason="RATEMARK",
    )
    update(marked, aud, title="TITLEMARK programme two", approach="APPROACHMARK")
    approve(marked, sup)
    edit(
        marked,
        sup,
        item,
        area="AREAMARK two",
        processes="PROCMARK",
        requirements="REQMARK",
        reason="RATEMARK",
        change_reason="CHANGEMARK",
    )
    remove(marked, sup, item, reason="REMOVEMARK")
    client.force_login(sup)
    page = client.get(url("programme-detail", marked.pk))
    history = page.context["history"]
    assert [entry["title"] for entry in history] == [
        "Programme written",
        "Item added",
        "Details changed",
        "Programme approved",
        "Item changed",
        "Item removed",
    ]
    values = repr(
        [
            (entry["title"], entry["changes"], entry["detail"], entry["actor"].pk)
            for entry in history
        ]
    )
    for mark in ("TITLE", "AREA", "PROC", "REQ", "RATE", "APPROACH"):
        assert mark not in values
    assert [entry["detail"] for entry in history] == [
        "",
        "Item 1",
        "",
        "Revision 1",
        "Item 1",
        "Item 1",
    ]
    assert history[4]["changes"] == [("Status", "Approved", "Changed since approval")]
    assert history[5]["changes"] == []
    history_html = text(page).split('id="history-heading"', 1)[1]
    assert history[1]["reason"] == "RATEMARK"
    for mark in ("TITLEMARK", "AREAMARK", "PROCMARK", "REQMARK", "APPROACHMARK"):
        assert mark not in history_html.replace("</", "<"), mark
    assert page.status_code == 200


def test_the_history_shows_status_changes(client, programme, aud, sup):
    add(programme, aud)
    approve(programme, sup)
    add(programme, aud, area="Another")
    client.force_login(sup)
    history = client.get(url("programme-detail", programme.pk)).context["history"]
    changes = [entry["changes"] for entry in history if entry["changes"]]
    assert [("Status", "Draft", "Approved")] in changes
    assert [("Status", "Approved", "Changed since approval")] in changes


# ------------------------------------------------------------------------------ plan an audit


@pytest.fixture
def ended(modules_on, aud, sup):
    """An approved programme whose period ended before today (2026-12-06 or later)."""
    old = write(
        aud, title="Programme 2020", period_from=date(2020, 1, 1), period_to=date(2020, 12, 31)
    )
    item = add(old, aud, area="Old area")
    approve(old, sup)
    return fresh(item)


def test_plan_an_audit_preselects_an_approved_live_item(client, pages, aud):
    client.force_login(aud)
    page = client.get(url("create") + f"?item={pages['first'].pk}")
    initial = page.context["form"].initial
    assert initial["items"] == [pages["first"].pk]
    assert initial["areas"] == "Receiving" and initial["processes"] == "Receipt"
    assert initial["requirements"] == "SOP-TEST-001"


def test_plan_an_audit_ignores_any_other_item(client, pages, programme, aud, ended):
    gone = add(programme, aud, area="Dropped")
    remove(programme, aud, gone, reason="Out of scope.")
    client.force_login(aud)
    for value in (pages["second"].pk, gone.pk, ended.pk, 999_999, "abc", "", "-1", "1.5"):
        page = client.get(url("create"), {"item": value})
        assert page.status_code == 200, value
        assert not page.context["form"].initial.get("items"), value
        assert "areas" not in page.context["form"].initial, value
    offered = set(page.context["form"].fields["items"].queryset.values_list("pk", flat=True))
    assert offered == {pages["first"].pk}


def test_the_item_hint_is_not_read_on_a_post(client, pages, aud, make_audit):
    client.force_login(aud)
    page = client.post(url("create") + f"?item={pages['first'].pk}", {})
    assert page.status_code == 200
    assert not page.context["form"].initial.get("items")


def test_create_audit_page_names_the_item(client, pages, aud, sup, team, manager):
    client.force_login(aud)
    data = {
        "title": "Receiving audit",
        "areas": "Receiving",
        "processes": "",
        "requirements": "",
        "criteria": "Own procedures.",
        "planned_from": "2027-02-01",
        "planned_to": "2027-02-03",
        "team": team.pk,
        "manager": manager.pk,
        "lead": sup.pk,
        "auditors": [],
        "items": [pages["first"].pk],
        "items_offered": "True",
    }
    response = client.post(url("create"), data)
    assert response.status_code == 302, text(response)[:1500]
    audit = services.Audit.objects.get()
    assert list(services.live_coverage(audit).values_list("item_id", flat=True)) == [
        pages["first"].pk
    ]
    detail = client.get(url("detail", audit.pk))
    assert "Planned from the programme" in text(detail)
    unapproved = client.post(url("create"), {**data, "items": [pages["second"].pk]})
    assert unapproved.status_code == 200 and services.Audit.objects.count() == 1


def test_the_plan_form_offers_removed_items_only_when_on_the_plan(
    client, pages, programme, aud, sup, make_audit, ended
):
    first, second = pages["first"], pages["second"]
    approve(programme, sup)  # the second item is approved too
    dropped = add(programme, aud, area="Dropped")
    approve(programme, sup)
    waiting = add(programme, aud, area="Waiting")
    audit = make_audit(items=[first, second, ended])
    remove(programme, aud, first, reason="Out of scope.")
    remove(programme, aud, dropped, reason="Out of scope.")
    client.force_login(aud)
    page = client.get(url("plan", audit.pk))
    queryset = page.context["form"].fields["items"].queryset
    offered = set(queryset.values_list("pk", flat=True))
    assert offered == {first.pk, second.pk, ended.pk}, "On the plan, or live and approved."
    assert dropped.pk not in offered and waiting.pk not in offered
    assert "removed from the programme" in text(page)
    assert page.context["form"].initial["items"] == sorted([first.pk, second.pk, ended.pk])


def test_the_plan_page_saves_the_items(client, pages, programme, aud, sup, make_audit):
    first, second = pages["first"], pages["second"]
    approve(programme, sup)
    audit = make_audit(items=[first, second])
    client.force_login(aud)
    page = client.get(url("plan", audit.pk))
    initial = page.context["form"].initial
    data = {
        **{key: value for key, value in initial.items() if key != "items"},
        "laboratory": initial["laboratory"] or "",
        "items": [second.pk],
        "reason": "Remove one area from the plan.",
    }
    response = client.post(url("plan", audit.pk), data)
    assert response.status_code == 302, text(response)[:2000]
    assert list(services.live_coverage(audit).values_list("item_id", flat=True)) == [second.pk]
    assert AuditCoverage.objects.filter(audit=audit, item=first, removed_at__isnull=False).exists()


def test_the_audit_list_links_to_the_programmes(client, pages, aud):
    client.force_login(aud)
    assert url("programme-list") in text(client.get(url("list")))
