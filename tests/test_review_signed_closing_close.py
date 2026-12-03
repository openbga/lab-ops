"""Round-five regression checks for archived closings and ordinary sign-in lifecycles."""

from copy import deepcopy
from datetime import timedelta
from itertools import product

import pytest
from allauth.account import app_settings as account_settings
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.template.loader import render_to_string
from django.urls import reverse

from accounts.models import AccountSession
from accounts.sessions import SESSION_KEY
from accounts.tests.test_confirm_identity import code_for
from accounts.tests.test_login import mailed_code, request_code
from core import signoffs
from core.models import SignOff
from desk.tests.test_kept_typing import browser_for
from nonconformance import services
from nonconformance.models import ActionStatus, CapaActionState
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_signed_closing import page_of
from tests import test_review_signed_closing as first
from tests import test_review_signed_closing_final as fourth
from tests import test_review_signed_closing_verify as second
from tests.test_session_limits import age

pytestmark = pytest.mark.django_db

admin = fourth.admin
agent = fourth.agent
clinic = fourth.clinic
ctx = fourth.ctx
helper = fourth.helper
lead = fourth.lead
lead2 = fourth.lead2
lis = fourth.lis
make_user = fourth.make_user
module_on = fourth.module_on
no_role = fourth.no_role
plain_static_storage = fourth.plain_static_storage
portal = fourth.portal
quick_password_hasher = fourth.quick_password_hasher
tech = fourth.tech


@pytest.fixture
def signed_copy(ctx, lis, settings, tmp_path):
    """Start each comparison with a real closing. The copies never go back to the database."""
    settings.MEDIA_ROOT = tmp_path

    def read(record_type):
        if record_type == "capa":
            record = fourth.populated_capa(ctx)
        else:
            record = fourth.initialized_nc(ctx, "told and linked")
        close, _ = second.closing_operation(record, ctx.lead2)
        close()
        row = record.closings.get()
        stored = SignOff.objects.get(pk=row.sign_off_id)
        facts = signoffs.signed(stored)["record"]

        def accepted(values):
            return fourth.detached_holds(record, row, stored, values)

        assert accepted(facts)
        return facts, accepted

    return read


@pytest.mark.parametrize("record_type", ["capa", "nonconformance"])
def test_all_required_attributions_and_decisions_are_present(signed_copy, record_type):
    facts, accepted = signed_copy(record_type)
    required = [
        (record_type, "owner"),
        ("effectiveness", "by"),
        ("effectiveness", "at"),
        ("effectiveness", "result"),
    ]
    if record_type == "nonconformance":
        for section in ("impact", "capa_decision"):
            required.extend((section, key) for key in ("decision", "by", "at"))
        for i in range(len(facts["actions"])):
            required.extend([("actions", i, "finished"), ("actions", i, "finished", "at")])
    else:
        for i, action in enumerate(facts["actions"]):
            for history in ("done", "verified", "removed"):
                if action[history] is not None:
                    required.extend(("actions", i, history, key) for key in ("by", "at"))

    for path in required:
        original = fourth.parent_at(facts, path)[path[-1]]
        assert original, path
        bad_values = (None, "", " \t") if isinstance(original, str) else (None,)
        for value in bad_values:
            changed = deepcopy(facts)
            fourth.parent_at(changed, path)[path[-1]] = value
            assert not accepted(changed), (path, value)


def test_only_the_two_terminal_combinations_of_capa_history_are_accepted(signed_copy):
    facts, accepted = signed_copy("capa")
    verified = next(item for item in facts["actions"] if item["verified"])
    removed = next(item for item in facts["actions"] if item["removed"])
    for done, verified_part, removed_part in product((False, True), repeat=3):
        changed = deepcopy(facts)
        item = next(action for action in changed["actions"] if action["id"] == verified["id"])
        item["state"] = removed["state"] if removed_part else verified["state"]
        item["done"] = verified["done"] if done else None
        item["verified"] = verified["verified"] if verified_part else None
        item["removed"] = removed["removed"] if removed_part else None
        expected = (done, verified_part, removed_part) in {
            (True, True, False),
            (False, False, True),
        }
        assert accepted(changed) == expected, (done, verified_part, removed_part)


@pytest.mark.parametrize(
    "record_type,original_label,wrong_label",
    [
        ("capa", CapaActionState.VERIFIED.label, CapaActionState.REMOVED.label),
        ("capa", CapaActionState.REMOVED.label, CapaActionState.VERIFIED.label),
        ("nonconformance", ActionStatus.DONE.label, ActionStatus.OPEN.label),
    ],
)
def test_archived_action_label_agrees_with_its_completion(
    signed_copy, record_type, original_label, wrong_label
):
    facts, accepted = signed_copy(record_type)
    field = "state" if record_type == "capa" else "status"
    item = next(action for action in facts["actions"] if action[field] == original_label)
    item[field] = wrong_label
    # Preserve even the original person's name and time. Only the displayed state differs.
    assert not accepted(facts)


@pytest.mark.parametrize("record_type", ["capa", "nonconformance"])
@pytest.mark.parametrize("stamp", ["date unavailable", "2026-12-02T10:00:00"])
def test_checked_time_of_an_accepted_archive_can_be_displayed(signed_copy, record_type, stamp):
    facts, accepted = signed_copy(record_type)
    facts["effectiveness"]["at"] = stamp
    key = "capa" if record_type == "capa" else "nc"
    shown = render_to_string(
        f"nonconformance/includes/{key}_closing_facts.html", {"facts": facts, "level": 4}
    )
    assert f'<time datetime="{stamp}"></time>' in shown
    assert not accepted(facts)


@pytest.fixture
def legacy_actions(ctx, lis, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    record = fourth.initialized_nc(ctx, "told and linked")
    # Existing completed rows can have a time and a note but no recorded finisher.
    assert record.actions.update(finished_by=None) == 2
    actions = services.closing_facts(record)["actions"]
    assert {item["status"] for item in actions} == {
        ActionStatus.DONE.label,
        ActionStatus.CANCELLED.label,
    }
    assert all(item["finished"]["by"] is None and item["finished"]["at"] for item in actions)
    return record, actions


@pytest.mark.parametrize("entry", ["service", "page"])
def test_legacy_finisher_is_optional_on_a_genuine_signed_closing(ctx, legacy_actions, entry):
    record, actions = legacy_actions
    address = reverse("nonconformance:close", args=[record.pk])
    if entry == "page":
        signer = browser_for(ctx.lead2)
        preview = signer.get(address)
        assert preview.status_code == 200 and preview.context["facts"]["actions"] == actions
        response = signer.post(address, first.signing_data(preview))
        assert response.status_code == 302
    else:
        close, _ = second.closing_operation(record, ctx.lead2)
        close()
    reader = browser_for(ctx.helper)
    detail = reader.get(reverse("nonconformance:detail", args=[record.pk]))
    assert detail.status_code == 200
    [closing] = detail.context["closings"]
    assert closing.intact and closing.signed["actions"] == actions
    assert closing.sign_off.checksum in page_of(detail)
    assert signoffs.signed(closing.sign_off)["record"]["actions"] == actions


@pytest.mark.parametrize("surface", ["preview", "archive"])
def test_an_unrecorded_finisher_is_displayed_without_an_empty_byline(ctx, legacy_actions, surface):
    record, actions = legacy_actions
    if surface == "preview":
        response = browser_for(ctx.lead2).get(reverse("nonconformance:close", args=[record.pk]))
        content = (
            page_of(response)
            .split("<legend>What you sign</legend>", 1)[1]
            .split("</fieldset>", 1)[0]
        )
    else:
        close, _ = second.closing_operation(record, ctx.lead2)
        close()
        response = browser_for(ctx.helper).get(reverse("nonconformance:detail", args=[record.pk]))
        content = (
            page_of(response)
            .split("<summary>What was signed</summary>", 1)[1]
            .split("</details>", 1)[0]
        )
    for action in actions:
        finish = action["finished"]
        assert f'datetime="{finish["at"]}"' in content and finish["note"] in content
    assert "</time> by :" not in content


def assert_same_sign_in(client, account, row_id):
    assert client.get(reverse("dashboard")).status_code == 200
    assert client.session["_auth_user_id"] == str(account.pk)
    assert client.session[SESSION_KEY] == row_id
    assert AccountSession.objects.get(pk=row_id).ended_at is None
    assert AccountSession.objects.count() == 1


@pytest.mark.parametrize("target", ["same account", "another account"])
def test_default_login_page_preserves_an_existing_sign_in(client, lead, lead2, target):
    assert account_settings.AUTHENTICATED_LOGIN_REDIRECTS
    address = reverse("account_login")
    assert client.post(address, {"login": lead.username, "password": PASSWORD}).status_code == 302
    row_id = client.session[SESSION_KEY]
    assert client.get(address).url == reverse("dashboard")
    entered = lead if target == "same account" else lead2
    assert client.post(address, {"login": entered.username, "password": PASSWORD}).url == reverse(
        "dashboard"
    )
    assert_same_sign_in(client, lead, row_id)


def test_confirming_the_current_password_keeps_the_current_sign_in(client, lead):
    assert (
        client.post(
            reverse("account_login"), {"login": lead.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    row_id = client.session[SESSION_KEY]
    reply = client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    assert reply.status_code == 302
    assert_same_sign_in(client, lead, row_id)


@pytest.mark.parametrize("target", ["same account", "another account"])
def test_sign_in_after_the_idle_limit_starts_a_fresh_session(client, lead, lead2, target):
    address = reverse("account_login")
    assert client.post(address, {"login": lead.username, "password": PASSWORD}).status_code == 302
    earlier = client.session[SESSION_KEY]
    previous_key = client.session.session_key
    age(lead, idle=timedelta(minutes=31))
    destination = reverse("desk:request-list")
    expired = client.get(destination)
    assert expired.status_code == 302 and expired.url.split("?")[0] == address
    assert "_auth_user_id" not in client.session
    assert AccountSession.objects.get(pk=earlier).ending == AccountSession.Ending.INACTIVITY
    entered = lead if target == "same account" else lead2
    reply = client.post(expired.url, {"login": entered.username, "password": PASSWORD})
    assert reply.status_code == 302 and reply.url == destination
    assert client.get(destination).status_code == 200
    assert client.session.session_key != previous_key
    assert client.session["_auth_user_id"] == str(entered.pk)
    current = AccountSession.objects.get(pk=client.session[SESSION_KEY], ended_at__isnull=True)
    assert str(current.pk) != earlier and current.user_id == entered.pk


@pytest.mark.parametrize("method", ["authenticator", "emailed code"])
def test_completed_sign_in_keeps_its_session_on_return_to_the_factor_pages(
    client, lead, mailoutbox, method, settings
):
    assert account_settings.AUTHENTICATED_LOGIN_REDIRECTS
    if method == "authenticator":
        secret = generate_totp_secret()
        TOTP.activate(lead, secret)
        entry = client.post(
            reverse("account_login"), {"login": lead.username, "password": PASSWORD}
        )
        finish = reverse("mfa_authenticate")
        code = code_for(secret)
    else:
        # Enable mail while keeping the default sign-in redirects.
        settings.ACCOUNT_LOGIN_BY_CODE_ENABLED = True
        entry = request_code(client, lead.email)
        finish = reverse("account_confirm_login_code")
        assert [message.to for message in mailoutbox] == [[lead.email]]
        code = mailed_code()
    assert entry.url == finish and SESSION_KEY not in client.session
    assert client.post(finish, {"code": code}).status_code == 302
    row_id = client.session[SESSION_KEY]
    assert client.get(finish).status_code == 302
    if method == "emailed code":
        assert request_code(client, lead.email).url == reverse("dashboard")
        assert len(mailoutbox) == 1
    assert_same_sign_in(client, lead, row_id)
