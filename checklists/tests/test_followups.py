"""A failed result can open one independent record, within the opener's current scope."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from checklists import followups, records, schedule, services, signing
from checklists.models import FollowUp, Outcome
from core.models import AuditEvent, LabModule
from desk.models import Channel, EntryKind, RequestEntry, ServiceRequest
from locations.models import PerformingLaboratory
from nonconformance.models import Nonconformance, Severity, Source
from request_forms.models import RequestTemplate
from taxonomy import terms
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db

NOTE = "Please arrange cover for the dispatch desk."
SUBJECT = "Dispatch desk cover"
COMMENT = "No cover confirmed at opening."
DETAILS = {"title": SUBJECT, "description": NOTE, "severity": Severity.MINOR}


@pytest.fixture
def category():
    return RequestCategory.objects.create(
        key="coverage",
        name="Desk coverage",
        parent=RequestCategory.objects.create(key="desk", name="Desk"),
    )


@pytest.fixture
def nc_on():
    return LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)


@pytest.fixture
def failed(module_on, lead, tech):
    return _failed(lead, tech, person=tech)


def _failed(lead, tech, **assignment):
    now = timezone.now()
    template = services.create(
        actor=lead,
        title="Dispatch desk opening",
        items=["Confirm cover for the desk"],
        frequency="daily",
        first_due_on=timezone.localdate(now, timezone=timezone.get_default_timezone()),
        laboratory=PerformingLaboratory.objects.get_or_create(name="North office", code="NORTH")[0],
        **assignment,
    )
    schedule.generate_runs(now=now)
    run = template.runs.get()
    return records.record_result(
        actor=tech,
        run=run,
        expected_revision=run.revision,
        position=1,
        outcome=Outcome.FAILED,
        comment=COMMENT,
    )


def ticket(actor, row, category, **changes):
    return followups.open_ticket(
        actor=actor,
        run=row.run,
        expected_revision=row.run.revision,
        result_id=row.pk,
        category_id=category.pk,
        drawn_terms=terms.drawn([category]),
        **({"subject": SUBJECT, "note": NOTE} | changes),
    )


def nonconformance(actor, row):
    return followups.open_nonconformance(
        actor=actor, run=row.run, expected_revision=row.run.revision, result_id=row.pk, **DETAILS
    )


def ticket_data(row, category):
    return {
        "category": category.pk,
        terms.FIELD: terms.drawn([category]),
        "subject": SUBJECT,
        "note": NOTE,
        "expected_revision": row.run.revision,
    }


def test_ticket_internal_note_and_current_visibility(client, failed, category, tech, lead, nc_on):
    run = failed.run
    detail = reverse("checklists:detail", args=[run.pk])
    url = reverse("checklists:ticket", args=[run.pk, failed.pk])
    client.force_login(tech)
    page = client.get(url)
    assert page.status_code == 200
    assert terms.drawn([category]) in page.text
    assert COMMENT not in page.text
    data = ticket_data(failed, category)
    assert client.post(url, data).url == detail
    link = FollowUp.objects.get(result=failed)
    created = link.ticket
    assert created.created_by == link.created_by == tech
    assert created.channel == Channel.INTERNAL and created.client_id is None
    assert created.subject == SUBJECT
    assert RequestEntry.objects.get(request=created, kind=EntryKind.NOTE).body == NOTE
    assert not RequestEntry.objects.filter(request=created, kind=EntryKind.REPLY).exists()
    event = AuditEvent.objects.get(action="checklists.follow_up_created")
    assert event.actor == tech and event.object_id == str(link.pk)
    assert event.after == {"run_id": run.pk, "result_id": failed.pk}
    page = client.get(detail)
    assert created.number in page.text
    assert url not in page.text
    category.is_restricted = True
    category.save()
    page = client.get(detail)
    assert created.number not in page.text
    assert reverse("desk:request-detail", args=[created.pk]) not in page.text
    assert url not in page.text
    assert followups.UNAVAILABLE in client.post(url, data).text
    assert ServiceRequest.objects.count() == 1
    with pytest.raises(ValidationError, match="no longer"):
        nonconformance(tech, failed)
    assert not Nonconformance.objects.exists()
    client.force_login(lead)
    assert created.number in client.get(detail).text


def test_signed_result_keeps_signature_and_nc_is_only_visible_while_enabled(
    client, failed, nc_on, tech, lead
):
    run = failed.run
    run = signing.sign(
        actor=lead,
        run=run,
        expected_revision=run.revision,
        shown_digest=signing.preview(run, lead)["digest"],
        proof=None,
    )
    revision = run.revision
    client.force_login(tech)
    detail = reverse("checklists:detail", args=[run.pk])
    url = reverse("checklists:nonconformance", args=[run.pk, failed.pk])
    page = client.get(url)
    assert COMMENT not in page.text
    assert page.context["form"].initial["laboratory"] == run.template.laboratory
    data = {**DETAILS, "laboratory": run.template.laboratory_id, "expected_revision": revision}
    invalid = client.post(url, data | {"severity": ""})
    assert "severity" in invalid.context["form"].errors
    assert NOTE in invalid.text and not FollowUp.objects.exists()
    assert client.post(url, data).url == detail
    nc = FollowUp.objects.get(result=failed).nonconformance
    assert nc.source == Source.INTERNAL and nc.owner_id is None and nc.raised_by == tech
    assert nc.title == SUBJECT and nc.description == NOTE and nc.severity == Severity.MINOR
    assert nc.laboratory_id == run.template.laboratory_id
    run.refresh_from_db()
    assert run.revision == revision and signing.intact(run)
    assert nc.number in client.get(detail).text
    LabModule.objects.filter(pk=nc_on.pk).update(is_enabled=False)
    assert nc.number not in client.get(detail).text
    assert client.get(url).status_code == client.post(url, data).status_code == 404


def test_only_the_current_failure_is_eligible(failed, tech, category, lead):
    run = failed.run
    current = records.record_result(
        actor=tech,
        run=run,
        expected_revision=run.revision,
        position=1,
        outcome=Outcome.FAILED,
        comment="Cover pending.",
        reason="Clarified the handover.",
    )
    with pytest.raises(ValidationError):  # stale revision
        ticket(tech, failed, category)
    run.refresh_from_db()
    with pytest.raises(ValidationError, match="no longer"):  # superseded result
        ticket(tech, failed, category)
    records.cancel(actor=lead, run=run, expected_revision=run.revision, reason="Office closed.")
    current.run.refresh_from_db()
    with pytest.raises(ValidationError, match="no longer"):
        ticket(tech, current, category)
    assert not ServiceRequest.objects.exists()


def test_previous_link_stays_with_the_original_result(failed, tech, category):
    link = ticket(tech, failed, category)
    run = failed.run
    correction = records.record_result(
        actor=tech,
        run=run,
        expected_revision=run.revision,
        position=1,
        outcome=Outcome.DONE,
        reason="Checked the handover record.",
    )
    followups.for_display(tech, run, [failed, correction])
    assert failed.followup_label == link.ticket.number
    assert failed.has_followup and not failed.can_ticket
    assert not correction.has_followup and not correction.can_ticket
    with pytest.raises(ValidationError, match="no longer"):
        ticket(tech, correction, category)


def test_scope_and_module_guards(client, module_on, failed, category, tech, make_user):
    other = make_user("other", "technical")
    url = reverse("checklists:ticket", args=[failed.run_id, failed.pk])
    data = ticket_data(failed, category)
    client.force_login(other)
    assert client.get(url).status_code == client.post(url, data).status_code == 404
    with pytest.raises(PermissionDenied):
        ticket(other, failed, category)
    client.force_login(tech)
    with pytest.raises(Http404):
        nonconformance(tech, failed)
    LabModule.objects.filter(pk=module_on.pk).update(is_enabled=False)
    assert client.get(url).status_code == client.post(url, data).status_code == 404
    with pytest.raises(Http404):
        ticket(tech, failed, category)
    assert not FollowUp.objects.exists()


def test_drawn_terms_and_categories_without_forms_only(client, failed, category, tech):
    client.force_login(tech)
    url = reverse("checklists:ticket", args=[failed.run_id, failed.pk])
    data = ticket_data(failed, category)
    category.is_restricted = True
    category.save()
    refused = client.post(url, data)
    assert terms.CHANGED in refused.context["form"].errors["category"]
    assert NOTE in refused.text and terms.drawn([category]) in refused.text
    del data[terms.FIELD]
    assert terms.CHANGED in client.post(url, data).context["form"].errors["category"]
    RequestTemplate.objects.create(key="coverage", name="Desk form", category=category)
    assert category.name not in client.get(url).text
    with pytest.raises(ValidationError, match="available"):
        ticket(tech, failed, category)
    assert not ServiceRequest.objects.exists()


def test_link_audit_failure_rolls_back_the_entire_opening(monkeypatch, tech, failed, category):
    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(followups, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        ticket(tech, failed, category)
    assert not ServiceRequest.objects.exists() and not FollowUp.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()


@pytest.mark.django_db(transaction=True)
def test_competing_ticket_and_nonconformance_open_only_one(tech, failed, category, nc_on):
    ready = Barrier(2)

    def create(opening, *args):
        try:
            ready.wait(timeout=10)
            return opening(tech, failed, *args).pk
        except ValidationError as exc:
            assert exc.messages == [followups.UNAVAILABLE]
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        attempts = [pool.submit(create, ticket, category), pool.submit(create, nonconformance)]
        outcomes = [future.result(timeout=20) for future in attempts]
    assert set(outcomes) == {None, FollowUp.objects.get().pk}
    assert ServiceRequest.objects.count() + Nonconformance.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_parallel_team_followups_can_route_back_to_the_assigned_team(
    module_on, lead, tech, category, monkeypatch
):
    team = Team.objects.create(slug="dispatch", name="Dispatch")
    TeamMembership.objects.create(team=team, user=tech)
    category.default_team = team
    category.save()
    failures = [_failed(lead, tech, team=team) for _ in range(2)]
    both_runs_locked = Barrier(2)
    original = followups._locked

    def together(*args, **kwargs):
        locked = original(*args, **kwargs)
        both_runs_locked.wait(timeout=10)
        return locked

    def open_one(row):
        try:
            return ticket(tech, row, category).ticket.team_id
        finally:
            connection.close()

    monkeypatch.setattr(followups, "_locked", together)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(open_one, failures, timeout=20)) == [team.pk, team.pk]
    assert FollowUp.objects.count() == 2


def test_database_keeps_followups_and_rejects_a_superseded_failure(tech, failed, category):
    run = failed.run
    current = records.record_result(
        actor=tech,
        run=run,
        expected_revision=run.revision,
        position=1,
        outcome=Outcome.FAILED,
        comment="Waiting for cover.",
        reason="Clarified the handover.",
    )
    link = ticket(tech, current, category)
    with pytest.raises(DatabaseError, match="current failed result"), transaction.atomic():
        FollowUp.objects.create(result=failed, ticket=link.ticket, created_by=tech)
    with pytest.raises(DatabaseError, match="Keep checklist results"), transaction.atomic():
        FollowUp.objects.filter(pk=link.pk).update(created_at=timezone.now())
    with pytest.raises(DatabaseError, match="Keep checklist results"), transaction.atomic():
        FollowUp.objects.filter(pk=link.pk).delete()
    assert FollowUp.objects.get() == link


@pytest.mark.django_db(transaction=True)
def test_a_busy_source_team_rolls_back_the_routed_ticket(module_on, lead, tech, category):
    team = Team.objects.create(slug="dispatch", name="Dispatch")
    TeamMembership.objects.create(team=team, user=tech)
    failed = _failed(lead, tech, team=team)
    category.default_team = Team.objects.create(slug="support", name="Support")
    category.save()

    def submit():
        try:
            ticket(tech, failed, category)
        finally:
            connection.close()

    with ThreadPoolExecutor(1) as pool, transaction.atomic():
        Team.objects.select_for_update(no_key=True).get(pk=team.pk)
        with pytest.raises(ValidationError, match="team is being updated"):
            pool.submit(submit).result(timeout=10)
    assert not FollowUp.objects.exists()
    assert not ServiceRequest.objects.exists()
    assert not AuditEvent.objects.filter(action="request.created").exists()
