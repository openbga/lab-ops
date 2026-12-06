"""Item refusal messages and the plan and programme pages that use the revised wording."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connections

from accounts.roles import AUDIT_CAPABILITY
from internal_audits import programme_services as ps
from internal_audits import selectors
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import main, url
from internal_audits.tests.test_programme_services import add, approve, events, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_programme_round1_forms import signing_fields
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action,field", [("edit", "area"), ("remove", "reason")])
@pytest.mark.parametrize("removed", [True, False])
def test_earlier_form_after_grant_ends_keeps_the_specific_reason(
    modules_on, aud, sup, action, field, removed
):
    programme = write(sup)
    item = add(programme, sup)
    editor = browser(aud)
    address = url(f"programme-item-{action}", programme.pk, item.pk)
    typed = PostedControls(editor.get(address)).values
    if removed:
        remove(programme, sup, item)
    else:
        add(programme, sup, area="Another room")
    aud.user_permissions.remove(aud.user_permissions.get(codename=AUDIT_CAPABILITY))
    count = events(programme).count()
    declined = editor.post(address, {**typed, field: ""})
    assert declined.status_code == 200
    form = declined.context["form"]
    assert field in form.errors
    assert list(form.non_field_errors()) == [ps.ITEM_GONE if removed else ps.STALE]
    assert editor.get(address).status_code == 403
    assert editor.post(address, {}).status_code == 403
    assert events(programme).count() == count


def test_unavailable_form_redirects_but_kept_earlier_edit_can_be_read(modules_on, aud, sup):
    programme = write(sup)
    item = add(programme, sup)
    address = url("programme-item-edit", programme.pk, item.pk)
    editor, colleague = browser(aud), browser(sup)
    old = keep_page(
        editor, aud, editor.get(address), {"area": "Night shift", "factors": ["changes"]}
    )
    remove(programme, sup, item)
    assert colleague.get(address).status_code == 302
    assert editor.head(address).status_code == 302
    resumed = editor.get(address)
    data = PostedControls(resumed).values
    assert resumed.context["kept"]["changed"] == "changed"
    assert (data["area"], data["expected_revision"]) == ("Night shift", old["expected_revision"])
    declined = editor.post(address, data)
    assert list(declined.context["form"].non_field_errors()) == [ps.ITEM_GONE]
    assert editor.get(address).status_code == 302
    assert fresh(item).area == item.area


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action,missing", [("edit", "area"), ("remove", "reason")])
def test_invalid_item_post_reports_removal_already_seen_in_its_item_read(
    modules_on, aud, sup, monkeypatch, action, missing
):
    programme = write(sup)
    item = add(programme, sup)
    editor, colleague = browser(aud), browser(sup)
    address = url(f"programme-item-{action}", programme.pk, item.pk)
    removal_address = url("programme-item-remove", programme.pk, item.pk)
    values = PostedControls(editor.get(address)).values
    other = PostedControls(colleague.get(removal_address)).values
    before = events(programme).count()

    def remove_in_other_browser():
        try:
            assert (
                colleague.post(
                    removal_address, {**other, "reason": "Moved to dispatch."}
                ).status_code
                == 302
            )
        finally:
            connections.close_all()

    # Adapted after review round 3: the POST now reads the item and its programme in one
    # statement, after the reader's role and the module are checked (selectors.staff_programmes);
    # the removal commits between that check and the read, the last moment it can fall between.
    original = selectors.staff_programmes
    with ThreadPoolExecutor(max_workers=1) as pool:

        def read_parent(*args, **kwargs):
            parent = original(*args, **kwargs)
            monkeypatch.setattr(selectors, "staff_programmes", original)
            pool.submit(remove_in_other_browser).result(timeout=15)
            return parent

        monkeypatch.setattr(selectors, "staff_programmes", read_parent)
        declined = editor.post(address, {**values, missing: ""})
    assert declined.status_code == 200
    assert declined.context["item"].removed_at is not None
    assert (
        fresh(item).removal_reason == "Moved to dispatch."
        and events(programme).count() == before + 1
    )
    form = declined.context["form"]
    assert missing in form.errors
    assert ps.ITEM_GONE in form.non_field_errors(), (
        f"POST read the removed item but returned only {list(form.errors)}"
    )


@pytest.mark.parametrize("existing", [True, False])
def test_invalid_filter_feedback_then_clear_in_empty_and_populated_lists(modules_on, sup, existing):
    if existing:
        programme = write(sup)
    reader = browser(sup)
    address = url("programme-list")
    invalid = reader.get(address, {"show": "unrecognized", "status": "unrecognized"})
    assert set(invalid.context["filter_form"].errors) == {"show", "status"}
    assert list(invalid.context["page_obj"]) == []
    assert "Nothing is listed until every filter is valid." in main(invalid)
    cleared = reader.get(address, {"show": "any"})
    assert not cleared.context["filter_form"].errors
    assert list(cleared.context["page_obj"]) == ([programme] if existing else [])
    assert "Nothing is listed until every filter is valid." not in main(cleared)


def test_approval_help_and_facts_distinguish_prior_and_new_removed_items(modules_on, sup):
    programme = write(sup)
    previously_approved = add(programme, sup)
    approve(programme, sup)
    retired = add(programme, sup, area="Old office")
    live = add(programme, sup, area="Records")
    for item in [retired, previously_approved]:
        remove(programme, sup, item)
    editor = browser(sup)
    address = url("programme-approve", programme.pk)
    page = editor.get(address)
    assert "items listed under Removed are not" in page.text
    assert editor.post(address, signing_fields(page)).status_code == 302
    facts = editor.get(url("programme-revision", programme.pk, 2)).context["facts"]
    assert [item["id"] for item in facts["items"]] == [live.pk]
    assert [item["id"] for item in facts["removed"]] == [previously_approved.pk, retired.pk]
    assert [fresh(item).approved_in for item in [previously_approved, retired, live]] == [
        1,
        None,
        2,
    ]
    assert list(selectors.plannable_items(programme.period_to)) == [live]
