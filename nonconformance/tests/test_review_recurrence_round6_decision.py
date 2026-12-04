"""A CAPA owner's next action after a decision POST arrives without editable fields."""

import re

import pytest
from django.test import Client
from django.urls import reverse
from django.utils.html import strip_tags

from nonconformance import recurrence
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests.test_recurrence import events_of, fresh, marks_of, raise_nc, watched
from nonconformance.tests.test_recurrence_round1_fixes import main
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page

ctx = capa.ctx
helper = capa.helper
pytestmark = pytest.mark.django_db

ANSWERS = {"decision": "not_recurrence", "note": "The receiving sheet shows a different cause."}


@pytest.fixture
def waiting(ctx):
    watched(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    return mark, reverse("nonconformance:recurrence-decision", args=[mark.pk])


def owner_browser(ctx):
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(ctx.agent)
    return browser


def alerts(page):
    blocks = re.findall(r'role="alert"[^>]*>(.*?)</div>\s*</div>', main(page), re.S)
    return " ".join(" ".join(strip_tags(block).split()) for block in blocks)


@pytest.mark.parametrize("keep_revision", [False, True], ids=["empty-body", "revision-present"])
def test_owner_can_finish_the_returned_form_or_see_how_to_reopen_it(ctx, waiting, keep_revision):
    mark, url = waiting
    browser = owner_browser(ctx)
    original = PostedControls(browser.get(url)).values
    headers = {"X-CSRFToken": original["csrfmiddlewaretoken"]}
    empty = {"expected_revision": original["expected_revision"]} if keep_revision else {}
    refused = browser.post(url, empty, headers=headers)
    assert refused.status_code == 200 and fresh(mark).is_waiting
    assert {"decision", "note"} <= refused.context["form"].errors.keys()

    fields = PostedControls(refused).values
    retry = browser.post(url, {**fields, **ANSWERS})
    if retry.status_code == 200:
        assert fresh(mark).is_waiting and not events_of("capa.recurrence_decided").exists()
        assert PostedControls(retry).values["note"] == ANSWERS["note"]
        # Verify that opening the same address again really does resolve the refusal.
        reopened = PostedControls(browser.get(url)).values
        assert browser.post(url, {**reopened, **ANSWERS}).status_code == 302
        assert fresh(mark).decided_by == ctx.agent
        guidance = alerts(refused) + " " + alerts(retry)
        assert re.search(r"reload|refresh|re-?open|open (?:the|this) form again", guidance, re.I), (
            f"Corrected both editable fields; retry HTTP 200, hidden revision "
            f"{fields.get('expected_revision')!r}, visible alert: {alerts(retry)}"
        )
    else:
        assert retry.status_code == 302
    assert fresh(mark).decision_note == ANSWERS["note"]
    assert events_of("capa.recurrence_decided").count() == 1


def test_empty_submission_after_another_browser_decided_explains_the_outcome(ctx, waiting):
    mark, url = waiting
    owner = owner_browser(ctx)
    token = PostedControls(owner.get(url)).values["csrfmiddlewaretoken"]
    supervisor = Client()
    supervisor.force_login(ctx.lead)
    fields = PostedControls(supervisor.get(url)).values
    assert supervisor.post(url, {**fields, **ANSWERS}).status_code == 302

    result = owner.post(url, {}, headers={"X-CSRFToken": token}, follow=True)
    assert result.status_code == 200 and fresh(mark).decided_by == ctx.lead
    assert fresh(mark).decision_note == ANSWERS["note"]
    assert events_of("capa.recurrence_decided").count() == 1
    # Read what this owner actually sees. The closed Help drawer also contains the
    # already-decided message, and a GET on a decided mark can queue it for another page.
    visible = " ".join(strip_tags(main(result)).split())
    assert recurrence.DECIDED in visible or recurrence.STALE in visible, (
        f"Owner received HTTP {result.status_code} after the other browser saved; "
        f"visible alert: {alerts(result)}"
    )


def test_empty_post_leaves_the_owners_session_copy_for_a_fresh_get(client, ctx, waiting):
    mark, url = waiting
    client.force_login(ctx.agent)
    original = keep_page(client, ctx.agent, client.get(url), ANSWERS)
    empty = client.post(url, {})
    assert PostedControls(empty).values["note"] == ""
    restored = PostedControls(client.get(url)).values
    for key, value in ANSWERS.items():
        assert restored[key] == value
    assert restored["expected_revision"] == original["expected_revision"]
    assert client.post(url, restored).status_code == 302
    saved = fresh(mark)
    assert saved.decided_by == ctx.agent and saved.decision_note == ANSWERS["note"]
    assert events_of("capa.recurrence_decided").count() == 1
