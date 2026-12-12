"""Concurrent item changes and the reasons staff see when correcting their forms."""

import pytest

from internal_audits import programme_services as ps
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, events, item_values, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from internal_audits.tests.test_review_programme_round1_concurrent import overlap, refused
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action,field", [("edit", "area"), ("remove", "reason")])
def test_removed_item_is_identified_even_with_a_field_error(modules_on, aud, sup, action, field):
    programme = write(aud)
    item = add(programme, aud)
    editor, colleague = browser(aud), browser(sup)
    address = url(f"programme-item-{action}", programme.pk, item.pk)
    before = PostedControls(editor.get(address)).values
    submit(
        colleague, url("programme-item-remove", programme.pk, item.pk), reason="Moved to dispatch."
    )
    count = events(programme).count()
    response = editor.post(address, {**before, field: ""})
    form = response.context["form"]
    assert field in form.errors
    assert fresh(item).removal_reason == "Moved to dispatch."
    assert events(programme).count() == count
    assert ps.ITEM_GONE in form.non_field_errors(), list(form.non_field_errors())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rollback", [False, True])
def test_item_editor_waits_for_removal_and_reads_the_outcome(modules_on, aud, sup, rollback):
    programme = write(aud)
    item = add(programme, aud)
    revision = fresh(programme).revision

    def edit_item():
        return ps.update_item(
            actor=aud,
            programme=programme,
            item=item,
            expected_revision=revision,
            **item_values(area="Packing"),
            change_reason="Clarify the area covered.",
        )

    overlap(
        lambda: remove(programme, sup, item),
        edit_item if rollback else refused(edit_item, ps.ITEM_GONE),
        roll_back=rollback,
    )
    assert fresh(programme).revision == revision + 1
    assert fresh(item).area == ("Packing" if rollback else "Receiving")
    assert (fresh(item).removed_at is None) == rollback
    assert events(programme, "audit_programme.item_removed").count() == int(not rollback)
    assert events(programme, "audit_programme.item_updated").count() == int(rollback)


def test_blank_frequency_survives_validation_and_session_restore(modules_on, aud):
    from nonconformance.tests.test_review_kept_typing_nonconformance import keep_page

    programme = write(aud)
    editor = browser(aud)
    address = url("programme-item-add", programme.pk)
    original = PostedControls(editor.get(address)).values
    assert original["audits_due"] == ""
    response = editor.post(address, {**original, **item_values(audits_due="")})
    assert set(response.context["form"].errors) == {"audits_due"}
    assert PostedControls(response).values["audits_due"] == ""
    keep_page(editor, aud, response, {"factors": ["importance"]})
    resumed = editor.get(address)
    assert resumed.context["kept"]["restored"]
    retry = PostedControls(resumed).values
    assert retry["audits_due"] == ""
    assert not programme.items.exists()
    assert editor.post(address, {**retry, "audits_due": "12"}).status_code == 302
    assert programme.items.get().audits_due == 12


def test_plan_change_between_approval_read_and_sign_is_outside_signed_facts(
    modules_on, aud, sup, make_audit
):
    from core import signoffs
    from internal_audits.tests.test_programme_services import approve
    from internal_audits.tests.test_review_programme_round1_forms import signing_fields

    programme = write(aud)
    item = add(programme, aud)
    approve(programme, sup)
    add(programme, aud, area="Dispatch")
    signer = browser(sup)
    address = url("programme-approve", programme.pk)
    opened = signer.get(address)
    make_audit(items=[item])
    assert signer.post(address, signing_fields(opened)).status_code == 302
    revision = signer.get(url("programme-revision", programme.pk, 2))
    assert signoffs.signed(revision.context["sign_off"])["record"] == opened.context["facts"]


def test_approval_reference_describes_a_removed_item_shown_for_the_first_time(
    modules_on, aud, sup, monkeypatch
):
    from internal_audits.tests.test_review_programme_round1_forms import signing_fields

    programme = write(aud)
    monkeypatch.setattr("internal_audits.services.laboratory_today", lambda: programme.period_to)
    live = add(programme, aud)
    retired = add(programme, aud, area="Retired bench")
    remove(programme, aud, retired)
    signer = browser(sup)
    address = url("programme-approve", programme.pk)
    opened = signer.get(address)
    assert [entry["id"] for entry in opened.context["facts"]["removed"]] == [retired.pk]
    assert signer.post(address, signing_fields(opened)).status_code == 302
    assert fresh(live).approved_in == 1 and fresh(retired).approved_in is None
    choices = signer.get(url("create")).context["form"].fields["items"].queryset
    assert live in choices and retired not in choices
    assert (
        "every item shown that no earlier approval included is approved in it" not in opened.text
    ), "The approval reference promises first approval for the removed item shown on the form"
