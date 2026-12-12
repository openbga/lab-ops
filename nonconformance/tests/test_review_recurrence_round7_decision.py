"""Decision form recovery, retained typing and two reviewers writing the same mark."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import transaction
from django.test import Client
from django.urls import reverse

from core.models import AuditEvent
from nonconformance import recurrence
from nonconformance.tests import test_capa_services as capa
from nonconformance.tests import test_review_recurrence_round6_decision as previous
from nonconformance.tests.test_recurrence import fresh
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_review_recurrence_round1_forms import browser
from nonconformance.tests.test_review_recurrence_round2_transactions import (
    wait_until_finished_or_blocked,
)

ctx = capa.ctx
helper = capa.helper
waiting = previous.waiting
pytestmark = pytest.mark.django_db

OWNER = {"decision": "not_recurrence", "note": "The two records describe different causes."}
SUPERVISOR = {"decision": "recurrence", "note": "Both records describe the same failure."}


def assert_decision(mark, actor, answers):
    row = fresh(mark)
    assert (row.decided_by, row.decision, row.decision_note, row.revision) == (
        actor,
        answers["decision"],
        answers["note"],
        2,
    )
    events = AuditEvent.objects.filter(action__endswith=".recurrence_decided")
    assert sorted(events.values_list("action", "actor_id", "reason")) == [
        ("capa.recurrence_decided", actor.pk, answers["note"]),
        ("nonconformance.recurrence_decided", actor.pk, answers["note"]),
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False], ids=["colleague-commits", "colleague-rolls-back"])
def test_revisionless_decision_checks_the_result_under_lock(ctx, waiting, commit):
    mark, url = waiting
    owner = previous.owner_browser(ctx)
    token = PostedControls(owner.get(url)).values["csrfmiddlewaretoken"]
    colleague = browser(ctx.lead)
    fields = PostedControls(colleague.get(url)).values
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            saved = colleague.post(url, {**fields, **SUPERVISOR})
            assert saved.status_code == 302
            pid, posting = submit(
                pool, lambda: owner.post(url, OWNER, headers={"X-CSRFToken": token})
            )
            assert wait_until_finished_or_blocked(pid, posting) == "blocked"
            transaction.set_rollback(not commit)
        result = posting.result(timeout=20)
    if commit:
        assert result.status_code == 200
        assert recurrence.DECIDED in previous.alerts(result)
        returned = PostedControls(result).values
        assert all(returned[name] == value for name, value in OWNER.items())
        assert_decision(mark, ctx.lead, SUPERVISOR)
    else:
        assert result.status_code == 302
        assert_decision(mark, ctx.agent, OWNER)


@pytest.mark.parametrize("colleague_decides", [False, True], ids=["waiting", "decided"])
def test_session_limit_keeps_the_revision_from_the_repaired_form(ctx, waiting, colleague_decides):
    mark, url = waiting
    owner = browser(ctx.agent)
    partial = owner.post(url, {"expected_revision": "  ", "note": OWNER["note"]})
    assert previous.alerts(partial) and partial.context["form"].errors.keys() == {"decision"}
    shown = keep_page(owner, ctx.agent, partial, OWNER)
    if colleague_decides:
        colleague = browser(ctx.lead)
        fields = PostedControls(colleague.get(url)).values
        assert colleague.post(url, {**fields, **SUPERVISOR}).status_code == 302
    restored = PostedControls(owner.get(url)).values
    assert shown["expected_revision"] == restored["expected_revision"] == "1"
    assert all(restored[name] == value for name, value in OWNER.items())
    result = owner.post(url, restored)
    if colleague_decides:
        assert result.status_code == 200 and recurrence.DECIDED in previous.alerts(result)
        assert_decision(mark, ctx.lead, SUPERVISOR)
    else:
        assert result.status_code == 302
        assert_decision(mark, ctx.agent, OWNER)


def test_repaired_form_is_rechecked_after_the_capa_changes_owner(ctx, waiting):
    mark, url = waiting
    owner = browser(ctx.agent)
    recovered = PostedControls(owner.post(url, {})).values
    supervisor = browser(ctx.lead)
    for route, changes in (
        ("capa-reopen", {"reason": "Reviewing the records."}),
        ("capa-owner", {"owner": ctx.tech.pk, "reason": "Transfer to the bench."}),
    ):
        address = reverse(f"nonconformance:{route}", args=[ctx.capa.pk])
        fields = PostedControls(supervisor.get(address)).values
        assert supervisor.post(address, {**fields, **changes}).status_code == 302
    denied = owner.post(url, {**recovered, **OWNER})
    assert denied.status_code == 403 and fresh(mark).is_waiting
    assert not AuditEvent.objects.filter(action__endswith=".recurrence_decided").exists()
    new_owner = Client()
    new_owner.force_login(ctx.tech)
    assert new_owner.post(url, {**OWNER, "expected_revision": ""}).status_code == 302
    assert_decision(mark, ctx.tech, OWNER)
