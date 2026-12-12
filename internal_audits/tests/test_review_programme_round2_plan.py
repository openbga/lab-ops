# ruff: noqa: F811
"""Plan edits across deployment, form validation and the session limit."""

from unittest.mock import patch

import pytest

from internal_audits import services, views
from internal_audits.models import Audit
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, approve, remove
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_programme_round1_plan import (
    drawn_plan,
    first_item,  # noqa: F401
    open_programme,  # noqa: F401
)
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db


def planned_items(audit):
    return list(services.live_coverage(audit).order_by("item_id").values_list("item_id", flat=True))


@pytest.mark.parametrize("route", ["create", "edit"])
def test_choice_on_redrawn_legacy_plan_is_saved(route, first_item, make_audit, plan_args, aud, sup):
    second = add(first_item.programme, aud, area="Dispatch")
    approve(first_item.programme, sup)
    audit = make_audit(items=[first_item]) if route == "edit" else None
    editor = browser(aud)
    address = url("plan", audit.pk) if audit else url("create")
    old = drawn_plan(editor, route, audit, first_item, plan_args, sup)
    old.pop("items")
    old.pop("items_offered")
    refused = editor.post(address, {**old, "title": ""})
    assert set(refused.context["form"].errors) == {"title"}
    assert second in refused.context["form"].fields["items"].queryset
    retry = PostedControls(refused).values
    title = "Synthetic audit for dispatch"
    assert editor.post(address, {**retry, "title": title, "items": [second.pk]}).status_code == 302
    saved = Audit.objects.get(title=title)
    assert planned_items(saved) == [second.pk], "The item selected on the redrawn form was ignored"


def test_resuming_legacy_validation_page_preserves_preexisting_plan_item(
    first_item, make_audit, aud
):
    audit = make_audit(items=[first_item])
    address = url("plan", audit.pk)
    editor = browser(aud)
    old = PostedControls(editor.get(address)).values
    old["reason"] = "Update the audit plan."
    old.pop("items")
    old.pop("items_offered")
    refused = editor.post(address, {**old, "title": ""})
    assert set(refused.context["form"].errors) == {"title"}
    fields = PostedControls(refused).values
    title = "Synthetic audit after resuming"
    selected = [fields["items"]] if "items" in fields else []
    keep_page(
        editor,
        aud,
        refused,
        {"title": title, "auditors": [], "items": selected, "reason": "Clarify the title."},
    )
    resumed = editor.get(address)
    assert resumed.context["kept"]["restored"]
    assert editor.post(address, PostedControls(resumed).values).status_code == 302
    assert fresh(audit).title == title
    assert planned_items(audit) == [first_item.pk], "Resuming a title-only edit took off the item"


def test_kept_typing_from_previous_form_loads_current_plan_choices(first_item, make_audit, aud):
    audit = make_audit(items=[first_item])
    address = url("plan", audit.pk)
    editor = browser(aud)

    class PreviousPlanForm(views.PlanForm):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            del self.fields["items"]
            del self.fields["items_offered"]

    with patch.object(views, "PlanForm", PreviousPlanForm):
        old = editor.get(address)
        assert "items" not in PostedControls(old).keep_names
        keep_page(editor, aud, old, {"title": "Kept on the earlier version", "auditors": []})
    resumed = editor.get(address)
    assert resumed.context["kept"]["restored"]
    values = PostedControls(resumed).values
    values["reason"] = "Update the audit plan."
    assert values["title"] == "Kept on the earlier version"
    assert editor.post(address, values).status_code == 302
    assert planned_items(audit) == [first_item.pk]


def test_service_omission_and_explicit_empty_have_distinct_histories(
    first_item, make_audit, plan_args, aud, sup
):
    assert planned_items(make_audit()) == []
    audit = make_audit(items=[first_item])
    row = services.live_coverage(audit).get()
    remove(first_item.programme, aud, first_item)
    fields = {**plan_args, "lead": sup, "title": "Revised after removal"}
    go(services.update_plan, aud, audit, **fields, reason="Align the scope with the programme.")
    assert services.live_coverage(audit).get().pk == row.pk
    assert fresh(row).removed_at is None
    go(
        services.update_plan,
        aud,
        audit,
        items=[],
        **fields,
        reason="Align the scope with the programme.",
    )
    assert planned_items(audit) == []
    assert fresh(row).removed_by == aud
