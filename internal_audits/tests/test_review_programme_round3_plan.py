"""Mixed-release plan posts across validation, session expiry and concurrent plan edits."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connections

from core.models import AuditEvent
from internal_audits import services, views
from internal_audits.models import Audit
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, approve, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_programme_round2_plan import planned_items
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db


@pytest.fixture
def choices(modules_on, sup, monkeypatch):
    programme = write(sup)
    first = add(programme, sup)
    second = add(programme, sup, area="Packing")
    approve(programme, sup)
    monkeypatch.setattr(services, "laboratory_today", lambda: programme.period_to)
    return first, second


@pytest.mark.parametrize("route", ["create", "edit"])
def test_empty_post_validates_and_head_is_read_only(choices, make_audit, aud, route):
    first, _ = choices
    audit = make_audit(items=[first])
    address = url("create") if route == "create" else url("plan", audit.pk)
    editor = browser(aud)
    event_count = AuditEvent.objects.count()
    head = editor.head(address)
    assert head.status_code == 200 and head.content == b""
    assert not head.context["form"].is_bound
    empty = editor.generic(
        "POST", address, data=b"", content_type="application/x-www-form-urlencoded"
    )
    form = empty.context["form"]
    assert empty.status_code == 200 and form.is_bound
    assert "title" in form.errors and "items" not in form.errors
    assert form["items"].value() == ([str(first.pk)] if route == "edit" else [])
    assert form.cleaned_data["items_offered"] is True
    assert Audit.objects.count() == 1 and fresh(audit).revision == audit.revision
    assert planned_items(audit) == [first.pk] and AuditEvent.objects.count() == event_count


def test_head_does_not_take_the_kept_legacy_retry_with_multiple_items(
    choices, make_audit, aud, sup
):
    first, second = choices
    audit = make_audit(items=[first, second])
    remove(first.programme, sup, first)
    address = url("plan", audit.pk)
    editor = browser(aud)
    old = PostedControls(editor.get(address)).values
    old["reason"] = "Update the audit plan."
    old.pop("items")
    old.pop("items_offered")
    refused = editor.post(address, {**old, "title": ""})
    assert set(refused.context["form"].errors) == {"title"}
    selected = [str(pk) for pk in sorted([first.pk, second.pk])]
    assert refused.context["form"]["items"].value() == selected
    title = "Kept while the earlier plan form was open"
    keep_page(editor, aud, refused, {"title": title, "items": selected, "auditors": []})
    assert editor.head(address).status_code == 200
    resumed = editor.get(address)
    assert resumed.context["kept"]["restored"]
    values = PostedControls(resumed).values
    values["reason"] = "Update the audit plan."
    values["items"] = resumed.context["form"]["items"].value()
    assert sorted(map(int, values["items"])) == sorted([first.pk, second.pk])
    assert editor.post(address, values).status_code == 302
    assert fresh(audit).title == title and planned_items(audit) == sorted([first.pk, second.pk])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("timing", ["before-reading-items", "after-reading-items"])
def test_other_planners_commit_during_legacy_post_wins(
    choices, make_audit, aud, sup, monkeypatch, timing
):
    first, second = choices
    audit = make_audit(items=[first])
    editor, colleague = browser(aud), browser(sup)
    address = url("plan", audit.pk)
    old = PostedControls(editor.get(address)).values
    old["reason"] = "Update the audit plan."
    old.pop("items")
    old.pop("items_offered")
    newer = PostedControls(colleague.get(address)).values
    newer["reason"] = "Update the audit plan."
    reply_title = "Colleague changed the scope"

    def save_other_plan():
        try:
            assert (
                colleague.post(
                    address, {**newer, "items": [second.pk], "title": reply_title}
                ).status_code
                == 302
            )
        finally:
            connections.close_all()

    # Interleave a real second POST immediately before or after reading the old form's defaults.
    target = "_plan_initial" if timing == "before-reading-items" else "_plan_data"
    original = getattr(views, target)
    with ThreadPoolExecutor(max_workers=1) as pool:

        def read(*args, **kwargs):
            monkeypatch.setattr(views, target, original)
            pool.submit(save_other_plan).result(timeout=15)
            return original(*args, **kwargs)

        monkeypatch.setattr(views, target, read)
        declined = editor.post(address, {**old, "title": "My earlier draft"})
    assert declined.status_code == 200
    assert services.STALE in declined.context["form"].non_field_errors()
    assert PostedControls(declined).values["title"] == "My earlier draft"
    assert fresh(audit).title == reply_title and fresh(audit).revision == audit.revision + 1
    assert planned_items(audit) == [second.pk]
    assert (
        AuditEvent.objects.filter(
            action="internal_audit.plan_updated", object_id=str(audit.pk)
        ).count()
        == 1
    )


def test_current_form_explicitly_clears_items_after_validation_retry(choices, make_audit, aud):
    first, second = choices
    audit = make_audit(items=[first, second])
    editor = browser(aud)
    address = url("plan", audit.pk)
    controls = PostedControls(editor.get(address)).values
    controls["reason"] = "Update the audit plan."
    controls.pop("items")
    refused = editor.post(address, {**controls, "title": ""})
    assert set(refused.context["form"].errors) == {"title"}
    assert refused.context["form"]["items"].value() == []
    retry = PostedControls(refused).values
    assert editor.post(address, {**retry, "title": "An independent audit"}).status_code == 302
    assert not planned_items(audit)
    assert audit.coverage.filter(removed_by=aud).count() == 2


def test_head_length_accounts_for_prefill_from_the_selected_item(modules_on, aud, sup, monkeypatch):
    programme = write(sup)
    item = add(programme, sup, area="Packaging", processes="P" * 800, requirements="R" * 1000)
    approve(programme, sup)
    monkeypatch.setattr(services, "laboratory_today", lambda: programme.period_to)
    editor = browser(aud)
    address = url("create")
    blank = editor.get(address)
    selected = editor.get(address, {"item": item.pk})
    head = editor.head(address, {"item": item.pk})
    assert selected.context["form"]["processes"].value() == item.processes
    assert len(selected.content) > len(blank.content) + 1700
    assert head.status_code == 200 and head.content == b""
    if "Content-Length" in head:
        assert int(head["Content-Length"]) == len(selected.content), (
            f"HEAD advertised {head['Content-Length']} bytes, GET returned {len(selected.content)}"
        )
