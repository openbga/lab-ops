"""Exercise current access, audit atomicity and competing edits to onboarding records."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from checklists import services as checklist_services
from checklists.onboarding import selectors, services
from checklists.onboarding.history import FAMILY
from checklists.onboarding.models import OnboardingRun, Purpose, StepOutcome
from clients.models import Client
from core import history
from core.models import AuditEvent, RecordRevision
from locations.models import Region, RegionCountry
from nonconformance.tests.test_review_trends_round3_writers import (
    background,
    wait_for_database_lock,
)
from region_access.clients import staff_clients
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db

LABELS = ["Confirm the courier schedule", "Review portal accounts"]
DUE_ON = date(2030, 1, 15)
COMMENT = "The earlier pickup slot is available."
REASSIGNMENT = "Dispatch cover changed."
CORRECTION = "The dispatcher confirmed a later pickup slot."
CANCELLATION = "The organization changed its setup plan."


@pytest.fixture
def manager(make_user):
    return make_user("onboarding_manager", "client_services")


@pytest.fixture
def organization():
    return Client.objects.create(name="Example Dispatch Organization", country="CA")


@pytest.fixture
def run(module_on, manager, organization, tech):
    return services.start(
        actor=manager,
        client=organization,
        expected_revision=organization.revision,
        title="Set up dispatch",
        purpose=Purpose.SETUP,
        labels=LABELS,
        assignee=tech,
        due_on=DUE_ON,
    )


def _events(run):
    return AuditEvent.objects.filter(
        object_type=run._meta.label_lower, object_id=str(run.pk)
    ).order_by("occurred_at")


def test_history_follows_the_last_current_assignment(
    client, run, organization, manager, tech, lead
):
    first, second = run.steps.order_by("position")
    run = services.assign(
        actor=manager,
        run=run,
        expected_revision=run.revision,
        step=first,
        assignee=lead,
        due_on=DUE_ON,
        reason=REASSIGNMENT,
    )
    run = services.record(
        actor=lead,
        run=run,
        expected_revision=run.revision,
        step=first,
        outcome=StepOutcome.DONE,
        comment=COMMENT,
    )

    args = [FAMILY, run.pk]
    detail = reverse("record_history:detail", args=args)
    download = reverse("record_history:csv", args=args)
    print_view = reverse("record_history:print", args=args)
    client.force_login(tech)
    assert set(selectors.steps(tech).filter(run=run)) == {first, second}
    assert COMMENT.encode() in client.get(detail).content
    csv = client.post(download)
    assert csv.status_code == 200
    assert COMMENT.encode() in b"".join(csv.streaming_content)

    run = services.assign(
        actor=manager,
        run=run,
        expected_revision=run.revision,
        step=second,
        assignee=lead,
        due_on=DUE_ON,
        reason=REASSIGNMENT,
    )
    assert staff_clients(tech).filter(pk=organization.pk).exists()
    assert not selectors.runs(tech).filter(pk=run.pk).exists()
    assert not selectors.steps(tech).filter(run=run).exists()
    with pytest.raises(Http404):
        history.read_history(tech, FAMILY, run.pk)
    assert client.get(detail).status_code == 404
    assert client.post(download).status_code == 404
    assert client.post(print_view).status_code == 404

    run = services.record(
        actor=lead, run=run, expected_revision=run.revision, step=second, outcome=StepOutcome.DONE
    )
    run = services.finish(actor=manager, run=run, expected_revision=run.revision)
    saved = history.read_history(lead, FAMILY, run.pk)
    assert not saved.incomplete
    assert len(saved.revisions) == run.revision
    assert saved.revisions[1].reason == REASSIGNMENT
    assert set(selectors.steps(lead).filter(run=run)) == {first, second}


@pytest.mark.parametrize("withdraw", ["region grant", "staff role", "module"])
def test_an_assignee_loses_reads_and_writes_when_access_ends(
    run, module_on, manager, tech, withdraw
):
    step = run.steps.get(position=1)
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country=run.client.country)
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(user=manager, region=region, granted_by=manager)
    grant = RegionGrant.objects.create(user=tech, region=region, granted_by=manager)
    assert selectors.runs(tech).filter(pk=run.pk).exists()
    assert history.read_history(tech, FAMILY, run.pk).revisions

    if withdraw == "region grant":
        grant.ends_at = timezone.now() - timedelta(days=1)
        grant.save(update_fields=["ends_at"])
    elif withdraw == "staff role":
        tech.groups.clear()
    else:
        module_on.is_enabled = False
        module_on.save(update_fields=["is_enabled"])

    assert not selectors.runs(tech).filter(pk=run.pk).exists()
    assert not selectors.steps(tech).filter(run=run).exists()
    with pytest.raises((Http404, PermissionDenied)):
        history.read_history(tech, FAMILY, run.pk)
    with pytest.raises((Http404, PermissionDenied)):
        services.record(
            actor=tech, run=run, expected_revision=run.revision, step=step, outcome=StepOutcome.DONE
        )
    run.refresh_from_db()
    step.refresh_from_db()
    assert run.revision == 1
    assert not step.outcome
    assert _events(run).count() == 1


def test_a_technical_role_does_not_preserve_a_former_managers_access(run, manager, tech):
    manager.groups.set(tech.groups.all())

    assert staff_clients(manager).filter(pk=run.client_id).exists()
    assert not selectors.runs(manager).filter(pk=run.pk).exists()
    with pytest.raises(Http404):
        history.read_history(manager, FAMILY, run.pk)
    with pytest.raises((Http404, PermissionDenied)):
        services.cancel(actor=manager, run=run, expected_revision=run.revision, reason=CANCELLATION)
    run.refresh_from_db()
    assert run.closed_at is None
    assert _events(run).count() == 1


def test_missing_audit_event_rolls_back_run_creation(
    module_on, manager, organization, tech, monkeypatch
):
    monkeypatch.setattr(checklist_services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="No change event"):
        services.start(
            actor=manager,
            client=organization,
            expected_revision=organization.revision,
            title="Set up dispatch",
            purpose=Purpose.SETUP,
            labels=LABELS,
            assignee=tech,
            due_on=DUE_ON,
        )
    assert not OnboardingRun.objects.filter(client=organization).exists()
    assert not RecordRevision.objects.filter(family=FAMILY).exists()


def test_audit_failure_rolls_back_the_event_and_step_update(run, tech, monkeypatch):
    write_event = checklist_services.record_event

    def fail_after_audit(**kwargs):
        write_event(**kwargs)
        raise RuntimeError("Could not finish writing audit history.")

    monkeypatch.setattr(checklist_services, "record_event", fail_after_audit)
    step = run.steps.get(position=1)
    with pytest.raises(RuntimeError, match="Could not finish writing audit history"):
        services.record(
            actor=tech, run=run, expected_revision=run.revision, step=step, outcome=StepOutcome.DONE
        )
    step.refresh_from_db()
    run.refresh_from_db()
    assert not step.outcome
    assert step.recorded_at is None
    assert step.recorded_by_id is None
    assert run.revision == 1
    assert _events(run).count() == 1
    assert RecordRevision.objects.filter(family=FAMILY, record_id=run.pk).count() == 1


@pytest.mark.django_db(transaction=True)
def test_history_reader_waiting_on_reassignment_loses_access(run, manager, tech, lead):
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            for step in run.steps.all():
                run = services.assign(
                    actor=manager,
                    run=run,
                    expected_revision=run.revision,
                    step=step,
                    assignee=lead,
                    due_on=DUE_ON,
                    reason=REASSIGNMENT,
                )
            pending, pid = background(pool, lambda: history.read_history(tech, FAMILY, run.pk))
            wait_for_database_lock(pid)
        with pytest.raises(Http404):
            pending.result(timeout=15)

    assert len(history.read_history(lead, FAMILY, run.pk).revisions) == run.revision


@pytest.mark.django_db(transaction=True)
def test_finish_waits_for_a_correction_and_rejects_the_old_revision(run, manager, tech):
    first, second = run.steps.order_by("position")
    for step in (first, second):
        run = services.record(
            actor=tech, run=run, expected_revision=run.revision, step=step, outcome=StepOutcome.DONE
        )
    shown = run.revision
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            services.record(
                actor=tech,
                run=run,
                expected_revision=shown,
                step=first,
                outcome=StepOutcome.DONE,
                comment=COMMENT,
                reason=CORRECTION,
            )
            pending, pid = background(
                pool, lambda: services.finish(actor=manager, run=run, expected_revision=shown)
            )
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=15)

    run.refresh_from_db()
    first.refresh_from_db()
    assert run.revision == shown + 1
    assert run.closed_at is None
    assert first.comment == COMMENT
    assert _events(run).last().action == "checklists.onboarding_corrected"


@pytest.mark.django_db(transaction=True)
def test_record_waits_for_cancellation_and_cannot_update_the_closed_step(run, manager, tech):
    step = run.steps.get(position=1)
    shown = run.revision
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            services.cancel(actor=manager, run=run, expected_revision=shown, reason=CANCELLATION)
            pending, pid = background(
                pool,
                lambda: services.record(
                    actor=tech,
                    run=run,
                    expected_revision=shown,
                    step=step,
                    outcome=StepOutcome.DONE,
                ),
            )
            wait_for_database_lock(pid)
        with pytest.raises(ValidationError):
            pending.result(timeout=15)

    run.refresh_from_db()
    step.refresh_from_db()
    assert run.revision == shown + 1
    assert run.cancellation_reason == CANCELLATION
    assert not step.outcome
    assert _events(run).count() == 2
    assert _events(run).last().action == "checklists.onboarding_cancelled"


@pytest.mark.parametrize("action", ["record", "finish"])
def test_stale_forms_refuse_to_overwrite_a_correction(client, run, manager, tech, action):
    first, second = run.steps.order_by("position")
    for step in (first, second):
        run = services.record(
            actor=tech, run=run, expected_revision=run.revision, step=step, outcome=StepOutcome.DONE
        )

    args = [run.pk, first.pk] if action == "record" else [run.pk]
    url = reverse(f"checklists:onboarding-{action}", args=args)
    client.force_login(manager)
    page = client.get(url)
    assert page.status_code == 200
    shown = page.context["form"]["expected_revision"].value()
    assert shown == run.revision

    latest = services.record(
        actor=tech,
        run=run,
        expected_revision=shown,
        step=first,
        outcome=StepOutcome.DONE,
        comment=COMMENT,
        reason=CORRECTION,
    )
    submitted = {"expected_revision": shown}
    if action == "record":
        submitted |= {
            "outcome": StepOutcome.NA,
            "comment": "The first proposed result was saved in another tab.",
            "reason": "The original schedule did not list a pickup.",
        }
    refused = client.post(url, submitted)
    assert refused.status_code == 200
    assert "changed" in str(refused.context["form"].non_field_errors())
    if action == "record":
        assert submitted["comment"].encode() in refused.content

    run.refresh_from_db()
    first.refresh_from_db()
    assert run.revision == latest.revision
    assert run.closed_at is None
    assert first.outcome == StepOutcome.DONE
    assert first.comment == COMMENT
    assert _events(run).count() == latest.revision
