"""Exercise corrections, signing and shared history with synthetic dispatch desk work."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from allauth.core.context import request_context
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from accounts.models import AccountSession, SignInFactor
from accounts.sessions import SESSION_KEY
from checklists import records, schedule, selectors, services, signing
from checklists.history import RUN_FAMILY, TEMPLATE_FAMILY
from checklists.models import ChecklistRun, Frequency, Outcome
from core import history, signing_policy, signoffs
from core.models import AuditEvent, RecordRevision, SignOff
from core.signing import check_factors
from documents.services import day_of
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db

FIRST = "Confirm cover for the desk"
SECOND = "Check the callback queue"
COMMENT = "The cover rota is missing."
REASON = "The revised rota was on the other board."


def _issued(lead, **assignment):
    now = timezone.now()
    template = services.create(
        actor=lead,
        title="Dispatch desk opening",
        items=[FIRST, SECOND],
        frequency=Frequency.DAILY,
        first_due_on=day_of(now),
        **assignment,
    )
    schedule.generate_runs(now=now)
    return template.runs.get()


@pytest.fixture
def run(module_on, lead, tech):
    return _issued(lead, person=tech)


def _record(run, actor, position=1, outcome=Outcome.DONE, **kwargs):
    result = records.record_result(
        actor=actor,
        run=run,
        position=position,
        expected_revision=run.revision,
        outcome=outcome,
        **kwargs,
    )
    run.refresh_from_db()
    return result


def _sign(run, actor, digest, proof=None):
    return signing.sign(
        actor=actor, run=run, expected_revision=run.revision, shown_digest=digest, proof=proof
    )


def test_correction_preserves_both_answers_and_attribution_in_scoped_history(run, lead, tech):
    original = _record(run, tech, outcome=Outcome.FAILED, comment=COMMENT)
    with pytest.raises(ValidationError):
        _record(run, lead, reason="  ")
    with pytest.raises(ValidationError):
        _record(run, lead, outcome=Outcome.FAILED, comment=COMMENT, reason=REASON)
    correction = _record(run, lead, reason=REASON)
    assert run.results.count() == 2
    assert selectors.latest(run) == {1: correction}
    original.refresh_from_db()
    assert original.outcome == Outcome.FAILED and original.comment == COMMENT
    assert original.recorded_by == tech and correction.recorded_by == lead
    saved = history.read_history(tech, RUN_FAMILY, run.pk)
    assert not saved.incomplete
    assert len(saved.revisions) == run.revision == 3
    assert saved.revisions[1].actor == tech.username
    assert saved.revisions[2].reason == correction.reason == REASON
    assert saved.revisions[2].actor == lead.username
    changes = {c.field: (c.before, c.after) for c in saved.compare(2, 3)}
    assert changes["Item 1 · Result"] == ("Failed", "Done")
    assert changes["Item 1 · Comment"] == (COMMENT, "")
    events = AuditEvent.objects.filter(action__startswith="checklists.")
    for event in events:
        assert not event.reason
        assert all(
            value not in str([event.before, event.after]) for value in (COMMENT, REASON, FIRST)
        )


def test_history_and_signing_distinguish_a_correction_in_the_same_second(client, run, tech):
    instant = timezone.now().replace(microsecond=123456)
    with patch.object(timezone, "now", return_value=instant):
        _record(run, tech, outcome=Outcome.FAILED, comment=COMMENT)
    with patch.object(timezone, "now", return_value=instant.replace(microsecond=123457)):
        _record(run, tech, reason=REASON)
    _record(run, tech, position=2)
    client.force_login(tech)
    detail = reverse("record_history:detail", args=[RUN_FAMILY, run.pk])
    comparison = client.get(detail, {"earlier": 2, "later": 3})
    preview = client.get(reverse("checklists:sign", args=[run.pk]))
    second = timezone.localtime(instant).strftime("%Y-%m-%d %H:%M:%S")
    for response in (comparison, preview):
        # Check the visible values, since datetime attributes already kept both instants.
        assert f">{second}.123456 " in response.text
        assert f">{second}.123457 " in response.text


@pytest.mark.parametrize(
    "values",
    [
        {"position": 0},
        {"position": 3},
        {"position": True},
        {"outcome": "unknown"},
        {"outcome": Outcome.FAILED, "comment": " "},
        {"outcome": Outcome.NA, "comment": ""},
        {"comment": "a" * 2001},
        {"reason": REASON},
    ],
)
def test_invalid_entry_cannot_advance_the_run(run, tech, values):
    with pytest.raises(ValidationError):
        _record(run, tech, **values)
    run.refresh_from_db()
    assert not run.results.exists() and run.revision == 1


def test_cancellation_retains_entries_and_needs_manager_current_revision_and_reason(
    run, tech, lead
):
    _record(run, tech)
    with pytest.raises(PermissionDenied):
        records.cancel(actor=tech, run=run, expected_revision=2, reason=REASON)
    with pytest.raises(ValidationError):
        records.cancel(actor=lead, run=run, expected_revision=1, reason=REASON)
    with pytest.raises(ValidationError):
        records.cancel(actor=lead, run=run, expected_revision=2, reason=" ")
    cancelled = records.cancel(actor=lead, run=run, expected_revision=2, reason=REASON)
    assert cancelled.status == "Cancelled" and cancelled.cancelled_by == lead
    assert cancelled.results.count() == 1 and signing.preview(cancelled, lead) is None
    assert history.read_history(tech, RUN_FAMILY, run.pk).revisions[-1].reason == REASON
    with pytest.raises(ValidationError):
        _record(cancelled, lead, position=2)
    with pytest.raises(ValidationError):
        _sign(cancelled, lead, "")
    assert not SignOff.objects.exists()


def test_signature_binds_only_current_entries_and_survives_renames_and_retirement(run, tech, lead):
    _record(run, tech, outcome=Outcome.FAILED, comment=COMMENT)
    assert signing.preview(run, lead) is None
    with pytest.raises(ValidationError):
        _sign(run, lead, "")
    _record(run, tech, 2, Outcome.NA, comment="Queue closed for the holiday.")
    original = signing.preview(run, tech)
    corrected = _record(run, lead, reason=REASON)
    with pytest.raises(ValidationError):
        _sign(run, tech, original["digest"])
    before_rename = signing.preview(run, tech)
    lead.first_name = "Renamed lead"
    lead.save(update_fields=["first_name"])
    with pytest.raises(ValidationError):
        _sign(run, tech, before_rename["digest"])
    shown = signing.preview(run, tech)
    assert "Renamed lead" in shown["authors"][lead.pk]
    signed = _sign(run, tech, shown["digest"])
    assert signing.intact(signed) and signing.preview(signed, lead) is None
    row = signed.sign_off
    facts = signoffs.signed(row)["record"]
    assert facts == shown["facts"]
    assert facts["items"][0]["result_id"] == corrected.pk
    assert [item["label"] for item in facts["items"]] == [FIRST, SECOND]
    assert COMMENT not in row.content and REASON not in row.content
    assert "document" not in facts and "follow_up" not in facts
    assert row.record_revision == run.revision == signed.revision - 1
    assert row.meaning == "reviewed" and row.signed_by == tech
    with pytest.raises(ValidationError):
        _record(signed, lead, 1, comment="Additional note.", reason=REASON)
    with pytest.raises(ValidationError):
        records.cancel(actor=lead, run=signed, expected_revision=signed.revision, reason=REASON)
    services.retire(actor=lead, template=run.template, expected_revision=1, reason=REASON)
    tech.first_name = "New name"
    tech.save(update_fields=["first_name"])
    signed.refresh_from_db()
    assert signing.intact(signed)
    saved = history.read_history(tech, RUN_FAMILY, signed.pk)
    assert not saved.incomplete and not saved.since
    assert saved.signed_boundary.intact and saved.signed_boundary.id == row.pk
    assert saved.signed_boundary.name == tech.username
    # A self-consistent receipt for another answer does not verify against this run.
    altered = signoffs.signed(row)
    altered["record"]["items"][0]["comment"] = "Different entry."
    row.content = json.dumps(altered)
    row.checksum = signoffs.checksum_of(row.content)
    assert signoffs.intact(row) and not signing.signature_intact(signed, row)


def test_independence_applies_to_superseded_contributors_too(run, lead, tech, admin):
    _record(run, tech, outcome=Outcome.FAILED, comment=COMMENT)
    _record(run, lead, reason=REASON)
    _record(run, lead, 2)
    shown = signing.preview(run, tech)
    signing_policy.save_policy(
        actor=admin,
        expected_revision=0,
        new=signing_policy.values(signing_policy.policy()) | {"independent_kinds": [signing.KIND]},
        reason="Separate the review from the entries.",
    )
    assert signing.preview(run, tech) is None and signing.preview(run, lead) is None
    with pytest.raises(ValidationError, match="Someone who did not work"):
        _sign(run, tech, shown["digest"])
    assert not SignOff.objects.exists()
    signed = _sign(run, admin, signing.preview(run, admin)["digest"])
    assert signed.sign_off.policy_revision == 1 and signing.intact(signed)


def test_web_signing_requires_proof_and_rechecks_the_reviewed_history(run, tech, lead):
    password = "synthetic dispatch passphrase"
    tech.set_password(password)
    tech.save(update_fields=["password"])
    session = AccountSession.objects.create(user=tech, factor=SignInFactor.PASSWORD)
    _record(run, tech)
    _record(run, tech, 2)
    for attempt in ("missing", "stale", "current"):
        request = RequestFactory().post("/sign/")
        request.user = tech
        request.session = {SESSION_KEY: str(session.pk)}
        with request_context(request):
            if attempt == "missing":
                with pytest.raises(ValidationError, match="Enter your signing details"):
                    _sign(run, tech, signing.preview(run, tech)["digest"])
                continue
            proof, error = check_factors(
                request,
                kind=signing.KIND,
                revision=0,
                username=tech.username,
                password=password,
                code="",
                history_boundary=history.read_history(tech, RUN_FAMILY, run.pk).boundary,
            )
            assert not error
            if attempt == "stale":
                _record(run, lead, comment="Cover confirmed.", reason=REASON)
                with pytest.raises(ValidationError, match="record history changed"):
                    _sign(run, tech, signing.preview(run, tech)["digest"], proof)
                assert not SignOff.objects.exists()
                continue
            signed = _sign(run, tech, signing.preview(run, tech)["digest"], proof)
            assert signed.sign_off.origin == "web" and signing.intact(signed)
            assert signed.sign_off.factors == ["username", "password"]
            assert password not in signed.sign_off.content
            assert request._signing_proof is None


def test_team_access_rechecked_for_comparisons_and_exports(module_on, lead, tech, client):
    team = Team.objects.create(slug="dispatch-desk", name="Dispatch desk")
    membership = TeamMembership.objects.create(user=tech, team=team)
    run = _issued(lead, team=team)
    _record(run, tech, outcome=Outcome.FAILED, comment=COMMENT)
    _record(run, tech, 2)
    shown = signing.preview(run, tech)

    def url(route):
        return reverse(f"record_history:{route}", args=[RUN_FAMILY, run.pk])

    assert not history.read_history(lead, TEMPLATE_FAMILY, run.template_id).incomplete
    with pytest.raises(PermissionDenied):
        history.read_history(tech, TEMPLATE_FAMILY, run.template_id)
    client.force_login(tech)
    assert COMMENT in client.get(url("detail"), {"earlier": 1, "later": 2}).content.decode()
    download = client.post(url("csv"))
    assert COMMENT in b"".join(download.streaming_content).decode()
    membership.delete()
    assert signing.preview(run, tech) is None
    with pytest.raises(PermissionDenied):
        _sign(run, tech, shown["digest"])
    with pytest.raises(Http404):
        history.read_history(tech, RUN_FAMILY, run.pk)
    assert client.get(url("detail"), {"earlier": 1, "later": 2}).status_code == 404
    assert client.post(url("csv")).status_code == 404
    assert client.post(url("print")).status_code == 404
    client.force_login(lead)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert client.get(url("detail")).status_code == 404
    assert client.post(url("csv")).status_code == 404
    assert AuditEvent.objects.filter(action="record_history.exported").count() == 1


def test_missing_audit_event_rolls_back_the_answer_and_its_revision(run, tech, monkeypatch):
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        _record(run, tech)
    run.refresh_from_db()
    assert not run.results.exists() and run.revision == 1
    assert RecordRevision.objects.filter(family=RUN_FAMILY, record_id=run.pk).count() == 1


@pytest.mark.parametrize("close", ["cancel", "sign"])
def test_closed_runs_reject_direct_saves_and_new_results(run, lead, tech, close):
    _record(run, tech)
    _record(run, tech, 2)
    if close == "cancel":
        records.cancel(actor=lead, run=run, expected_revision=run.revision, reason=REASON)
    else:
        _sign(run, lead, signing.preview(run, lead)["digest"])
    run.refresh_from_db()
    with pytest.raises(DatabaseError), transaction.atomic():
        ChecklistRun.objects.filter(pk=run.pk).update(revision=run.revision + 1)
    with pytest.raises(DatabaseError), transaction.atomic():
        run.results.create(
            position=1,
            outcome=Outcome.FAILED,
            comment=COMMENT,
            recorded_by=tech,
            reason=REASON,
        )
    assert run.results.count() == 2


@pytest.mark.django_db(transaction=True)
def test_signer_waiting_for_a_correction_must_read_it_first(run, lead, tech):
    _record(run, tech)
    _record(run, tech, 2)
    shown = signing.preview(run, lead)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            records.record_result(
                actor=tech,
                run=run,
                expected_revision=run.revision,
                position=1,
                outcome=Outcome.FAILED,
                comment=COMMENT,
                reason=REASON,
            )
            pending, pid = background(pool, lambda: _sign(run, lead, shown["digest"]))
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=15)
    run.refresh_from_db()
    assert not run.sign_off_id and not SignOff.objects.exists()
    current = signing.preview(run, lead)
    assert current["facts"]["items"][0]["comment"] == COMMENT
    assert signing.intact(_sign(run, lead, current["digest"]))
