"""Approval retries, signed revisions and the programme forms staff actually submit."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.messages import get_messages
from django.db import connections
from django.utils import timezone

from accounts.models import User
from core import signoffs
from core.models import SignOff, SignOffMeaning
from desk.tests.test_kept_typing import browser_for
from internal_audits import programme_services as ps
from internal_audits.forms import SignForm
from internal_audits.models import Programme, ProgrammeApproval
from internal_audits.tests.conftest import PASSWORD, fresh
from internal_audits.tests.test_pages import form_inputs, main, url
from internal_audits.tests.test_programme_services import (
    add,
    approve,
    edit,
    events,
    item_values,
    remove,
    write,
)
from internal_audits.tests.test_review_audits_round1_forms import browser, submit
from nonconformance.signing import SIGNED_CHANGED
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

pytestmark = pytest.mark.django_db


@pytest.fixture
def programme(modules_on, aud):
    return write(aud)


def signing_fields(page):
    return {
        **form_inputs(page),
        "confirm_username": page.wsgi_request.user.username,
        "confirm_password": PASSWORD,
    }


@pytest.mark.parametrize("change", ["add", "edit", "remove", "period", "signer-name"])
def test_changed_approval_shows_current_facts_and_can_be_signed_on_retry(
    programme, aud, sup, change
):
    first = add(programme, aud)
    add(programme, aud, area="Dispatch")
    signer, editor = browser(sup), browser(aud)
    address = url("programme-approve", programme.pk)
    original = signing_fields(signer.get(address))
    if change == "add":
        submit(editor, url("programme-item-add", programme.pk), **item_values(area="Packing"))
    elif change == "edit":
        submit(
            editor, url("programme-item-edit", programme.pk, first.pk), **item_values(audits_due=5)
        )
    elif change == "remove":
        submit(
            editor,
            url("programme-item-remove", programme.pk, first.pk),
            reason="Moved to dispatch.",
        )
    elif change == "period":
        edit_url = url("programme-edit", programme.pk)
        values = PostedControls(editor.get(edit_url)).values
        values["period_to"] = "2027-11-30"
        values["reason"] = "Finish before December."
        assert editor.post(edit_url, values).status_code == 302
    else:
        sup.first_name = "Morgan"
        sup.save(update_fields=["first_name"])

    with patch.object(
        SignForm, "check_signing", side_effect=AssertionError("Premature password check")
    ):
        refused = signer.post(address, original)
    assert refused.status_code == 200
    assert refused.context["refused"] == (SIGNED_CHANGED if change == "signer-name" else ps.STALE)
    assert not ProgrammeApproval.objects.exists()
    current = refused.context["facts"]
    assert current == ps.approval_facts(fresh(programme))
    assert "confirm_password" not in PostedControls(refused).keep_names
    assert signer.post(address, signing_fields(refused)).status_code == 302
    signed = SignOff.objects.get()
    assert signoffs.intact(signed)
    assert signoffs.signed(signed)["record"] == current
    assert signed.signer_name == signoffs.name_of(fresh(sup))


@pytest.mark.django_db(transaction=True)
def test_renamed_signer_can_sign_the_form_returned_after_a_mid_submit_refusal(programme, aud, sup):
    add(programme, aud)
    signer = browser(sup)
    address = url("programme-approve", programme.pk)
    original = signing_fields(signer.get(address))
    check_signing = SignForm.check_signing

    def rename():
        try:
            account = User.objects.get(pk=sup.pk)
            account.first_name = "Morgan"
            account.save(update_fields=["first_name"])
        finally:
            connections.close_all()

    def check_then_rename(form):
        accepted = check_signing(form)
        assert accepted
        # The account change commits after the POST read its signer and before approve locks it.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(rename).result(timeout=10)
        return accepted

    with patch.object(SignForm, "check_signing", check_then_rename):
        refused = signer.post(address, original)
    assert refused.status_code == 200 and refused.context["refused"] == SIGNED_CHANGED
    assert not ProgrammeApproval.objects.exists()
    retry = signer.post(address, signing_fields(refused))
    # Nobody changes anything between the refusal and this retry.
    assert retry.status_code == 302, f"Retry refused again: {retry.context['refused']}"
    assert SignOff.objects.get().signer_name == "Morgan"


@pytest.mark.parametrize(
    "route",
    ["programme-edit", "programme-item-add", "programme-item-edit", "programme-item-remove"],
)
def test_kept_typing_uses_original_revision_after_approval(programme, aud, sup, route):
    item = add(programme, aud)
    writer, supervisor = browser_for(aud), browser(sup)
    ids = [programme.pk]
    if route in {"programme-item-edit", "programme-item-remove"}:
        ids.append(item.pk)
    address = url(route, *ids)
    written = {
        "programme-edit": {"title": "Synthetic revised title"},
        "programme-item-add": {**item_values(area="Packing"), "audits_due": "2"},
        "programme-item-edit": {"area": "Packing", "factors": ["changes", "complaints"]},
        "programme-item-remove": {"reason": "Covered at dispatch now."},
    }[route]
    original = keep_page(writer, aud, writer.get(address), written)
    approval = url("programme-approve", programme.pk)
    assert supervisor.post(approval, signing_fields(supervisor.get(approval))).status_code == 302
    restored = writer.get(address)
    assert restored.context["kept"]["changed"] == "changed"
    data = PostedControls(restored).values
    assert data["expected_revision"] == original["expected_revision"]
    for key, value in written.items():
        if key == "factors":
            assert restored.context["form"]["factors"].value() == value
            data[key] = value
        else:
            assert data[key] == value
    count = events(programme).count()
    refused = writer.post(address, data)
    assert refused.status_code == 200 and ps.STALE in refused.context["form"].non_field_errors()
    assert events(programme).count() == count
    assert fresh(programme).approved_revision == 1 and fresh(item).removed_at is None


def test_removed_item_message_on_form_opened_before_removal(programme, aud, sup):
    item = add(programme, aud)
    address = url("programme-item-remove", programme.pk, item.pk)
    first, second = browser(aud), browser(sup)
    old = PostedControls(first.get(address)).values
    submit(second, address, reason="Transfer to dispatch.")
    refused = first.post(address, {**old, "reason": "My draft removal reason."})
    assert refused.status_code == 200
    assert fresh(item).removal_reason == "Transfer to dispatch."
    assert PostedControls(refused).values["reason"] == "My draft removal reason."
    errors = refused.context["form"].non_field_errors()
    assert ps.ITEM_GONE in errors, list(errors)


def test_signed_revision_uses_stored_facts_even_if_later_signature_clock_is_earlier(
    programme, aud, sup
):
    item = add(programme, aud)
    first_time = timezone.now()
    with patch.object(timezone, "now", return_value=first_time):
        approve(programme, sup)
    edit(programme, aud, item, area="New shift", change_reason="New scope.")
    with patch.object(timezone, "now", return_value=first_time - timedelta(days=1)):
        approve(programme, sup)
    remove(programme, aud, item)
    reader = browser(aud)
    for number, area, recorded in [
        (1, "Receiving", first_time),
        (2, "New shift", first_time - timedelta(days=1)),
    ]:
        response = reader.get(url("programme-revision", programme.pk, number))
        assert response.status_code == 200 and response.context["sign_off"].signed_at == recorded
        assert response.context["facts"]["items"][0]["area"] == area
        assert area in main(response) and "Does not match what was signed" not in main(response)


def test_revision_reader_requires_the_programme_details_it_labels_as_approved(programme, sup):
    # A well-formed core signature over an incomplete imported record. No historic row is modified.
    incomplete = {"programme": {"id": programme.pk}, "revision": 1, "items": [], "removed": []}
    signature = signoffs.sign(
        signer=sup,
        meaning=SignOffMeaning.APPROVED,
        record_type=ps.SIGNED_RECORD,
        record_id=programme.pk,
        facts=incomplete,
    )
    ProgrammeApproval.objects.create(programme=programme, number=1, sign_off_id=signature.pk)
    # Adapted after review round 2: an approval commits only with its programme advanced to it.
    Programme.objects.filter(pk=programme.pk).update(approved_revision=1, status="approved")
    page = browser(sup).get(url("programme-revision", programme.pk, 1))
    assert page.status_code == 200
    assert page.context["facts"] is None, (
        "Incomplete signed facts were presented as an approved revision"
    )


@pytest.mark.parametrize("who", ["tech", "agent", "manager", "sup", "admin", "aud"])
def test_history_for_each_staff_reader_shows_codes_and_change_reason(
    programme, aud, sup, who, request, caplog
):
    marker = "REVIEW-SYNTHETIC-PROCESS-38"
    writer = browser(aud)
    address = url("programme-item-add", programme.pk)
    with caplog.at_level("INFO"):
        response = submit(writer, address, **item_values(processes=marker))
    assert response.url == url("programme-detail", programme.pk)
    assert marker not in caplog.text
    assert [str(msg) for msg in get_messages(response.wsgi_request)] == ["Item added."]
    item = programme.items.get()
    approve(programme, sup)
    edit(programme, aud, item, area="Dispatch", change_reason="Both shifts reviewed.")
    approval = events(programme, "audit_programme.approved").get()
    assert marker not in str(approval.after)
    change = events(programme, "audit_programme.item_updated").get()
    assert change.before["processes"] == marker
    assert change.reason == "Both shifts reviewed."
    reader = browser(request.getfixturevalue(who))
    page = reader.get(url("programme-detail", programme.pk))
    history = page.context["history"]
    assert [event["title"] for event in history] == [
        "Programme written",
        "Item added",
        "Programme approved",
        "Item changed",
    ]
    assert history[-1]["detail"] == "Item 1" and history[-1]["reason"] == change.reason
    assert history[-1]["changes"] == [("Status", "Approved", "Changed since approval")]
    assert marker not in str(history)


def test_longest_multiline_fields_survive_full_page_submit_and_resave(programme, aud):
    writer = browser(aud)
    address = url("programme-edit", programme.pk)
    initial = PostedControls(writer.get(address)).values
    initial["reason"] = "Update the approach."
    approach = "a" * 3998 + "\r\nz"
    ok = writer.post(address, {**initial, "title": "p" * 160, "approach": approach})
    assert ok.status_code == 302
    assert fresh(programme).approach == approach.replace("\r\n", "\n")
    form = PostedControls(writer.get(address)).values
    form["reason"] = "Review approach."
    refused = writer.post(address, {**form, "approach": approach})
    assert ps.UNCHANGED in refused.context["form"].non_field_errors()
    refused = writer.post(address, {**form, "approach": approach + "z", "title": "p" * 161})
    assert set(refused.context["form"].errors) == {"approach", "title"}


def test_programme_list_applies_the_period_status_and_live_item_filters(
    programme, sup, tech, monkeypatch
):
    from internal_audits import services

    last_day = programme.period_to
    monkeypatch.setattr(services, "laboratory_today", lambda: last_day)
    ended = write(
        sup,
        title="Past cycle",
        period_from=programme.period_from,
        period_to=last_day - timedelta(days=1),
    )
    waiting = write(
        sup,
        title="Future cycle",
        period_from=last_day + timedelta(days=1),
        period_to=last_day + timedelta(days=5),
    )
    old_item = add(programme, sup)
    add(programme, sup, area="Polishing")
    approve(programme, sup)
    remove(programme, sup, old_item)
    add(programme, sup, area="Waiting for sign-off")
    reader = browser(tech)
    address = url("programme-list")

    def rows(**filters):
        page = reader.get(address, filters)
        assert page.status_code == 200
        return [(entry.pk, entry.live_item_count) for entry in page.context["page_obj"]]

    assert rows() == [(waiting.pk, 0), (programme.pk, 2)]
    assert rows(show="any", q=ended.number.lower()) == [(ended.pk, 0)]
    assert rows(status="changed") == [(programme.pk, 2)]
    assert rows(show="any", q="POLISHING") == []
    assert rows(show="any", sort="-items")[0] == (programme.pk, 2)
    assert rows(status="unknown-status") == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("record", ["item", "programme"])
def test_first_approval_number_refers_to_an_existing_revision(programme, aud, record):
    """Check the committed state as a database client would see it, including deferred checks."""
    from django.db import DatabaseError, transaction

    from internal_audits.models import Programme, ProgrammeItem

    item = add(programme, aud)
    try:
        with transaction.atomic():
            if record == "item":
                ProgrammeItem.objects.filter(pk=item.pk).update(approved_in=1)
            else:
                Programme.objects.filter(pk=programme.pk).update(
                    status="approved", approved_revision=1
                )
    except DatabaseError:
        pass
    recorded = fresh(item).approved_in if record == "item" else fresh(programme).approved_revision
    if recorded:
        assert programme.approvals.filter(number=recorded).exists(), (
            f"{record} refers to revision {recorded}, but the programme has no such approval"
        )


def test_create_help_describes_the_response_when_the_grant_ends_after_opening(modules_on, aud):
    from accounts.models import CapabilityEnd
    from accounts.roles import AUDIT_CAPABILITY
    from internal_audits.models import Programme

    writer = browser(aud)
    address = url("programme-create")
    controls = PostedControls(writer.get(address)).values
    CapabilityEnd.objects.create(
        user=aud,
        permission=aud.user_permissions.get(codename=AUDIT_CAPABILITY),
        ends_at=timezone.now() - timedelta(seconds=1),
    )
    refused = writer.post(
        address,
        {
            **controls,
            "title": "Synthetic annual cycle",
            "period_from": "2029-01-01",
            "period_to": "2029-12-31",
            "approach": "Review each working shift.",
        },
    )
    assert not Programme.objects.exists()
    # Adopted from review round 1, adapted: the operator help now documents a Forbidden page (as
    # Plan an audit answers) rather than a message on the form.
    assert refused.status_code == 403
    help_text = (settings.BASE_DIR / "docs/pages/internal_audits/programme-create.json").read_text()
    assert "saving shows a Forbidden page and nothing is written" in help_text


@pytest.mark.parametrize("other_change", ["period", "item", "removal"])
def test_previously_drawn_item_edit_keeps_typing_after_colleagues_change(
    programme, aud, sup, other_change
):
    item = add(programme, aud)
    first, second = browser(aud), browser(sup)
    address = url("programme-item-edit", programme.pk, item.pk)
    original = PostedControls(first.get(address)).values
    if other_change == "period":
        other = url("programme-edit", programme.pk)
        controls = PostedControls(second.get(other)).values
        assert (
            second.post(
                other, {**controls, "period_to": "2027-11-01", "reason": "Shorten the programme."}
            ).status_code
            == 302
        )
    elif other_change == "item":
        submit(second, address, **item_values(area="Dispatch"))
    else:
        submit(second, url("programme-item-remove", programme.pk, item.pk), reason="Reassigned.")
    saved, count = fresh(item), events(programme).count()
    refused = first.post(
        address, {**original, "area": "Evening shift", "change_reason": "Cover the next shift."}
    )
    assert refused.status_code == 200
    # Adapted after review round 1 (finding 9): an item removed meanwhile says so rather than
    # that the programme changed.
    expected = ps.ITEM_GONE if other_change == "removal" else ps.STALE
    assert expected in refused.context["form"].non_field_errors()
    assert PostedControls(refused).values["area"] == "Evening shift"
    assert (fresh(item).area, fresh(item).removed_at) == (saved.area, saved.removed_at)
    assert events(programme).count() == count
