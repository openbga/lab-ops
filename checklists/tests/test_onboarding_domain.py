"""Client onboarding is manual, versioned work with one fixed set of steps."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.utils import timezone

from checklists.onboarding import selectors, services
from checklists.onboarding.history import FAMILY
from checklists.onboarding.models import OnboardingRun, OnboardingStep, Purpose, StepOutcome
from clients.models import Client, ClientSite
from core import history
from core.models import AuditEvent, RecordRevision
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

DUE = date(2030, 2, 1)
LATER = DUE + timedelta(days=2)
REASON = "The courier schedule changed."


@pytest.fixture
def manager(make_user):
    return make_user("dispatch", "account_manager")


@pytest.fixture
def organization():
    return Client.objects.create(name="Example office")


@pytest.fixture
def setup(manager, organization, tech):
    return dict(
        actor=manager,
        client=organization,
        expected_revision=organization.revision,
        purpose=Purpose.SETUP,
        title=" Set up dispatch ",
        assignee=tech,
        due_on=DUE,
        labels=[" Confirm the courier schedule ", "Review portal accounts"],
    )


@pytest.fixture
def run(setup):
    return services.start(**setup)


def _change(run, actor):
    return dict(actor=actor, run=run, expected_revision=run.revision)


def test_start_sets_each_step_once_without_changing_the_account(setup, run, tech, manager):
    assert run.number == f"ONB-{run.pk:06d}"
    assert run.status == "Open" and run.title == "Set up dispatch"
    assert run.revision == 1 and run.created_by == manager
    assert list(run.steps.values_list("position", "label", "assignee", "due_on", "outcome")) == [
        (1, "Confirm the courier schedule", tech.pk, DUE, ""),
        (2, "Review portal accounts", tech.pk, DUE, ""),
    ]
    labels = [f"Review item {number}" for number in range(30)]
    another = services.start(**(setup | {"purpose": Purpose.CHANGE, "labels": labels}))
    assert another != run and another.steps.count() == 30
    assert set(selectors.runs(manager)) == {run, another}
    run.client.refresh_from_db()
    assert run.client.is_active and run.client.revision == setup["expected_revision"]


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_revision": True},
        {"expected_revision": 2},
        {"labels": []},
        {"labels": "Text"},
        {"labels": [" "]},
        {"labels": ["Review", " REVIEW "]},
        {"labels": ["one\ntwo"]},
        {"labels": ["x" * 201]},
        {"labels": [str(i) for i in range(31)]},
        {"title": " "},
        {"title": "x" * 161},
        {"purpose": "review"},
        {"due_on": "2030-02-01"},
        {"assignee": None},
    ],
)
def test_invalid_start_creates_nothing(setup, changes):
    with pytest.raises(ValidationError):
        services.start(**(setup | changes))
    assert not OnboardingRun.objects.exists()
    assert not AuditEvent.objects.filter(action="checklists.onboarding_started").exists()


def test_only_human_staff_can_be_assigned_and_only_managers_can_start(
    setup, manager, organization, make_user, lead, tech
):
    for actor in (
        make_user("portal_manager", "admin", client=organization),
        make_user("disabled_manager", "admin", is_active=False),
        make_user("machine_manager", "admin", is_machine=True, is_active=False),
        make_user("without_role", is_superuser=True),
    ):
        assert not selectors.people(manager, organization).filter(pk=actor.pk).exists()
        with pytest.raises(ValidationError, match="assignee"):
            services.start(**(setup | {"assignee": actor}))
        with pytest.raises(PermissionDenied):
            services.start(**(setup | {"actor": actor}))
        with pytest.raises(Http404):
            selectors.client_for(actor, organization.pk)
    for actor in (lead, tech):
        assert not selectors.people(actor, organization).exists()
        with pytest.raises(PermissionDenied):
            services.start(**(setup | {"actor": actor}))


def test_assignments_use_the_current_country_and_active_sites(setup, manager, organization, tech):
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(user=manager, region=None, granted_by=manager)
    RegionGrant.objects.create(user=tech, region=region, granted_by=manager)
    organization.country = "CA"
    organization.save(update_fields=["country"])
    choices = selectors.people(manager, organization)
    assert choices.filter(pk=tech.pk).exists()
    Client.objects.filter(pk=organization.pk).update(country="US")
    assert tech not in choices
    with pytest.raises(ValidationError, match="assignee"):
        services.start(**setup)

    site = ClientSite.objects.create(client=organization, name="Dispatch office", country="CA")
    run = services.start(**setup)
    assert selectors.runs(tech).get() == run
    site.is_active = False
    site.save(update_fields=["is_active"])
    assert not selectors.runs(tech).exists()
    with pytest.raises(ValidationError, match="assignee"):
        services.assign(
            **_change(run, manager),
            step=run.steps.first(),
            assignee=tech,
            due_on=LATER,
            reason=REASON,
        )


def test_assignments_and_corrections_are_attributed_in_history_only(
    run, manager, tech, admin, lead
):
    first, second = run.steps.all()
    run = services.assign(
        **_change(run, manager), step=second, assignee=lead, due_on=LATER, reason=REASON
    )
    with pytest.raises(PermissionDenied):
        services.record(**_change(run, tech), step=second, outcome=StepOutcome.DONE)
    comment = "No pickup requested."
    run = services.record(**_change(run, tech), step=first, outcome=StepOutcome.NA, comment=comment)
    run = services.record(
        **_change(run, admin), step=first, outcome=StepOutcome.DONE, reason=REASON
    )
    run = services.record(**_change(run, lead), step=second, outcome=StepOutcome.DONE)
    run = services.finish(**_change(run, manager))
    assert run.status == "Finished" and run.closed_by == manager and run.closed_at
    assert not run.cancellation_reason
    first.refresh_from_db()
    assert first.recorded_by == admin and first.recorded_at
    saved = history.read_history(tech, FAMILY, run.pk)
    assert not saved.incomplete and not saved.signatures
    assert len(saved.revisions) == run.revision == 6
    assert saved.revisions[1].reason == saved.revisions[3].reason == REASON
    assert saved.revisions[2].actor == tech.username
    assert saved.revisions[3].actor == admin.username
    assert history.owner_module(FAMILY) == "checklists"
    changes = {c.field: (c.before, c.after) for c in saved.compare(1, 2)}
    assert changes["Step 2 · Assigned to ID"] == (str(tech.pk), str(lead.pk))
    assert changes["Step 2 · Due date"] == (DUE.isoformat(), LATER.isoformat())
    changes = {c.field: (c.before, c.after) for c in saved.compare(3, 4)}
    assert changes["Step 1 · Result"] == ("Not applicable", "Done")
    assert changes["Step 1 · Comment"] == (comment, "")
    events = AuditEvent.objects.filter(action__startswith="checklists.onboarding_")
    assert events.count() == run.revision
    for event in events:
        assert not event.reason and set(event.after) == {"revision"}
        assert set(event.before or {}) <= {"revision"}
    with pytest.raises(ValidationError, match="closed"):
        services.cancel(**_change(run, manager), reason=REASON)


def test_assignments_and_closure_are_manager_work(run, tech):
    with pytest.raises(PermissionDenied):
        services.assign(
            **_change(run, tech), step=run.steps.first(), assignee=tech, due_on=LATER, reason=REASON
        )
    with pytest.raises(PermissionDenied):
        services.cancel(**_change(run, tech), reason=REASON)
    with pytest.raises(PermissionDenied):
        services.finish(**_change(run, tech))


def test_refused_edits_leave_only_the_saved_result(setup, run, tech, manager):
    first = run.steps.first()
    other = services.start(**setup)
    with pytest.raises(Http404):
        services.record(**_change(run, tech), step=other.steps.first(), outcome=StepOutcome.DONE)
    with pytest.raises(ValidationError, match="each step"):
        services.finish(**_change(run, manager))
    with pytest.raises(ValidationError, match="reason"):
        services.cancel(**_change(run, manager), reason=" ")
    for due_on, reason in ((DUE, REASON), (LATER, " "), (None, REASON)):
        with pytest.raises(ValidationError):
            services.assign(
                **_change(run, manager), step=first, assignee=tech, due_on=due_on, reason=reason
            )
    for values in (
        {"outcome": "failed"},
        {"outcome": StepOutcome.NA, "comment": " "},
        {"outcome": StepOutcome.DONE, "comment": "x" * 2001},
        {"outcome": StepOutcome.DONE, "reason": REASON},
    ):
        with pytest.raises(ValidationError):
            services.record(**_change(run, tech), step=first, **values)
    run = services.record(**_change(run, tech), step=first, outcome=StepOutcome.DONE)
    for comment, reason in (("Changed", " "), ("", REASON)):
        with pytest.raises(ValidationError):
            services.record(
                **_change(run, tech),
                step=first,
                outcome=StepOutcome.DONE,
                comment=comment,
                reason=reason,
            )
    with pytest.raises(ValidationError, match="already has"):
        services.assign(
            **_change(run, manager), step=first, assignee=tech, due_on=LATER, reason=REASON
        )
    assert RecordRevision.objects.filter(family=FAMILY, record_id=run.pk).count() == 2


def test_inactive_organization_keeps_existing_work(setup, run, manager, tech):
    Client.objects.filter(pk=run.client_id).update(is_active=False)
    with pytest.raises(ValidationError, match="active"):
        services.start(**setup)
    first = run.steps.first()
    run = services.assign(
        **_change(run, manager), step=first, assignee=tech, due_on=LATER, reason=REASON
    )
    run = services.record(**_change(run, tech), step=first, outcome=StepOutcome.DONE)
    run = services.cancel(**_change(run, manager), reason=REASON)
    assert run.status == "Cancelled" and run.cancellation_reason == REASON
    assert run.steps.get(pk=first.pk).outcome == StepOutcome.DONE
    assert history.read_history(tech, FAMILY, run.pk).revisions[-1].reason == REASON
    with pytest.raises(ValidationError, match="closed"):
        services.record(**_change(run, tech), step=run.steps.last(), outcome=StepOutcome.DONE)


def test_database_requires_a_complete_fixed_definition_and_matching_history(run, manager, tech):
    runs = OnboardingRun.objects.filter(pk=run.pk)
    steps = run.steps.all()
    with pytest.raises(DatabaseError, match="Keep onboarding steps"), transaction.atomic():
        steps.delete()
    with pytest.raises(DatabaseError, match="Keep onboarding runs"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM checklists_onboardingrun WHERE id = %s", [run.pk])
    with pytest.raises(DatabaseError, match="definition"), transaction.atomic():
        runs.update(title="Changed", revision=2)
    with pytest.raises(DatabaseError, match="definition"), transaction.atomic():
        runs.update(revision=3)
    with pytest.raises(DatabaseError, match="Every step"), transaction.atomic():
        runs.update(closed_at=timezone.now(), closed_by=manager, revision=2)
    with pytest.raises(DatabaseError, match="new open run revision"), transaction.atomic():
        steps.update(due_on=LATER)
    with pytest.raises(DatabaseError, match="original steps"), transaction.atomic():
        runs.update(revision=2)
        steps.update(label="Replacement")
    with pytest.raises(DatabaseError, match="pending steps"), transaction.atomic():
        runs.update(revision=2)
        steps.create(run=run, label="Added later", position=3, assignee=tech, due_on=DUE)
    with pytest.raises(DatabaseError, match="Missing onboarding history"), transaction.atomic():
        runs.update(revision=2)
        steps.update(due_on=LATER)
        connection.cursor().execute("SET CONSTRAINTS onboarding_revision IMMEDIATE")
    services.cancel(**_change(run, manager), reason=REASON)
    with pytest.raises(DatabaseError, match="closed onboarding"), transaction.atomic():
        runs.update(closed_at=None, closed_by=None, cancellation_reason="", revision=3)
    with pytest.raises(DatabaseError, match="new open run revision"), transaction.atomic():
        steps.update(due_on=LATER)


def test_migration_keeps_existing_onboarding_records(run):
    with pytest.raises(IrreversibleError, match="Onboarding runs"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("checklists", "0001_initial")])
    run.refresh_from_db()
    assert OnboardingStep.objects.filter(run=run).count() == 2
