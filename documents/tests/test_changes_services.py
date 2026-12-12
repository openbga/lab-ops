"""Changes authorize each save, preserve drafts and bind completion to exact evidence."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.models import User
from attachments.inspection import inspect_bytes
from core.models import AuditEvent, LabModule, RecordRevision
from core.modules import ModuleOff
from documents import services as documents
from documents.changes import selectors, services, signing
from documents.changes.models import ChangeRecord, ChangeState
from documents.sample import text_pdf
from jobs.models import JobSettings
from training import services as training
from training.models import TrainingType

from .test_reviews import in_effect

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def proposal(approver, **overrides):
    return {
        "title": "Dispatch handover",
        "description": "Record outstanding callbacks before the desk closes.",
        "impact": "The next shift checks the callback list.",
        "rationale": "Avoid missed calls.",
        "effective_on": documents.laboratory_today(),
        "approver": approver,
    } | overrides


def approve(change, approver):
    return signing.approve(
        actor=approver,
        change=change,
        expected_revision=change.revision,
        shown_digest=signing.preview(change, approver)["digest"],
        proof=None,
        reason="Checked the new handover.",
    )


def closure(change, actor, **evidence):
    return {
        "actor": actor,
        "change": change,
        "expected_revision": change.revision,
        "versions": {},
        "training": {},
        "completion_note": "Checked the updated handover.",
    } | evidence


@pytest.fixture
def pdf():
    return inspect_bytes("desk.pdf", text_pdf(["Evening dispatch handover"]))


@pytest.fixture
def guide(lead, team):
    return documents.create_document(
        actor=lead,
        number="DESK-101",
        title="Evening handover",
        doc_type="procedure",
        owner_team=team,
    )


@pytest.fixture
def training_on(db):
    return LabModule.objects.create(key="training", is_enabled=True)


def session(lead, tech, previous=None):
    facts = {
        "actor": lead,
        "kind": TrainingType.GENERAL,
        "topic": "Dispatch",
        "completed_on": documents.laboratory_today(),
        "trainer": "Robin Example",
        "method": "Workshop",
        "attendees": [tech],
    }
    if previous:
        return training.correct_record(
            **(facts | {"topic": "Dispatch handover"}),
            record_id=previous.record_id,
            expected_revision=previous.revision,
            reason="Use the full topic.",
        )
    return training.create_record(**facts)


def test_manager_and_switch_are_live_for_delayed_reads_and_writes(
    lead, admin, portal, tech, make_user, module_on, guide, training_on
):
    change = services.create(actor=admin, **proposal(lead))
    machine = User.objects.create_user("machine", is_machine=True, is_active=False)
    former = make_user("former", "supervisor", is_active=False)
    automation = make_user("automation", "supervisor")
    JobSettings.objects.create(system_account=automation)
    for actor in (tech, portal, machine, former, automation):
        with pytest.raises(PermissionDenied):
            selectors.records(actor)
        with pytest.raises(PermissionDenied):
            services.create(actor=actor, **proposal(admin))
        with pytest.raises(ValidationError):
            services.create(actor=admin, **proposal(actor))
    pending = [
        read(lead)
        for read in (selectors.records, selectors.documents, selectors.versions, selectors.sessions)
    ]
    lead.groups.clear()
    assert all(not list(rows) for rows in pending)
    with pytest.raises(PermissionDenied):
        services.withdraw(actor=lead, change=change, expected_revision=1, reason="Cancel.")
    rows = selectors.records(admin)
    module_on.is_enabled = False
    module_on.save()
    assert list(rows) == []
    with pytest.raises(ModuleOff):
        services.create(actor=admin, **proposal(admin))


def test_draft_corrections_replace_the_whole_plan_and_keep_prior_work(
    lead, admin, guide, training_on
):
    first = proposal(admin, documents=[guide], training_topics=["Dispatch"])
    change = services.create(actor=lead, **first)
    assert change.number == f"CHG-{change.pk:06d}"
    previous = selectors.current_plan(change)
    edit = {"actor": admin, "change": change, "expected_revision": 1, "reason": "New rota."}
    with pytest.raises(ValidationError):
        services.edit(**edit, **first)
    for bad in ({"reason": " "}, {"expected_revision": True}, {"expected_revision": 2}):
        with pytest.raises(ValidationError):
            services.edit(**(edit | bad), **proposal(lead))
    revised = services.edit(
        **edit,
        **proposal(
            lead,
            title="New rota",
            deviation=True,
            justification="Limited cover.",
            scope_limit="Dispatch desk only",
        ),
    )
    assert revised.revision == 2 and revised.plans.count() == 2
    latest = selectors.current_plan(revised)
    assert latest.created_by == admin and latest.number == 2
    assert not latest.documents.exists() and not latest.training.exists()
    assert (
        previous.documents.get().document == guide and previous.training.get().topic == "Dispatch"
    )
    row = selectors.records(lead).get()
    assert row.title == latest.title and row.deviation and row.approver_id == lead.pk
    assert row.effective_on == latest.effective_on
    approved = approve(revised, lead)
    with pytest.raises(ValidationError):
        services.edit(**(edit | {"expected_revision": approved.revision}), **first)
    withdrawn = services.withdraw(
        actor=admin, change=approved, expected_revision=approved.revision, reason="Team relocated."
    )
    assert withdrawn.approval_id == approved.approval_id and signing.intact(withdrawn)
    with pytest.raises(ValidationError):
        services.close(**closure(withdrawn, lead))
    assert list(
        RecordRevision.objects.filter(family="change_control")
        .order_by("number")
        .values_list("reason", flat=True)
    ) == ["", "New rota.", "Checked the new handover.", "Team relocated."]


def test_plan_validation_and_limits(lead, admin, guide, training_on):
    today = documents.laboratory_today()
    for invalid in (
        {"title": " "},
        {"description": "a" * 2001},
        {"rationale": ""},
        {"impact": None},
        {"deviation": 1},
        {"effective_on": None},
        {"deviation": True, "ends_on": today},
        {"deviation": True, "justification": "No cover."},
        {"deviation": True, "justification": "No cover.", "ends_on": today - timedelta(days=1)},
        {"scope_limit": "Dispatch"},
        {"ends_on": today},
        {"justification": "No cover."},
        {"training_topics": ["Desk", " desk "]},
        {"training_topics": ["A\nB"]},
        {"training_topics": ["a" * 201]},
        {"documents": [guide, guide]},
    ):
        with pytest.raises(ValidationError):
            services.create(actor=lead, **proposal(admin, **invalid))
    topics = [f"Handover {i}" for i in range(services.MAX_WORK)]
    with pytest.raises(ValidationError, match="500"):
        services.create(actor=lead, **proposal(admin, documents=[guide], training_topics=topics))
    assert not ChangeRecord.objects.exists()
    change = services.create(
        actor=lead,
        **proposal(
            admin,
            documents=[guide],
            training_topics=topics[:-1],
            deviation=True,
            justification="Desk move.",
            ends_on=today,
        ),
    )
    assert selectors.current_plan(change).training.count() == services.MAX_WORK - 1


def test_close_requires_every_current_item_and_preserves_the_chosen_revisions(
    lead, admin, tech, director, guide, pdf, training_on
):
    old = in_effect(
        lead, director, guide, pdf, day=documents.laboratory_today() - timedelta(days=1)
    )
    first = session(lead, tech)
    draft = services.create(
        actor=lead, **proposal(admin, documents=[guide], training_topics=["Dispatch"])
    )
    plan = selectors.current_plan(draft)
    need = plan.training.get()
    with pytest.raises(ValidationError):
        services.close(**closure(draft, lead))
    approved = approve(draft, admin)
    current = in_effect(lead, director, guide, pdf, label="2", day=documents.laboratory_today())
    final = session(lead, tech, first)
    evidence = closure(
        approved, lead, versions={guide.pk: current.pk}, training={need.pk: final.pk}
    )
    for bad in (
        {"versions": {}},
        {"versions": {guide.pk: old.pk}},
        {"training": {}},
        {"training": {need.pk: first.pk}},
        {"training": {need.pk: final.pk, 999: final.pk}},
        {"expected_revision": 1},
        {"completion_note": " "},
    ):
        with pytest.raises(ValidationError):
            services.close(**(evidence | bad))
    assert not plan.documents.get().version_id and not plan.training.get().evidence_id
    assert not AuditEvent.objects.filter(action="documents.change_closed").exists()
    closed = services.close(**evidence)
    assert closed.state == ChangeState.CLOSED and closed.closed_by == lead
    assert closed.closed_on == documents.laboratory_today() and signing.intact(closed)
    assert (
        plan.documents.get().version_id == current.pk
        and plan.training.get().evidence_id == final.pk
    )
    with pytest.raises(ValidationError):
        services.withdraw(actor=admin, change=closed, expected_revision=3, reason="Reopen.")
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS change_record_revision IMMEDIATE")


def test_training_switch_protects_selection_and_closure(lead, admin, tech, training_on):
    completed = session(lead, tech)
    fields = proposal(admin, training_topics=["Dispatch"])
    change = services.create(actor=lead, **fields)
    pending = selectors.sessions(lead)
    training_on.is_enabled = False
    training_on.save()
    assert not list(pending)
    with pytest.raises(ValidationError):
        services.create(actor=lead, **fields)
    change = services.edit(
        actor=lead,
        change=change,
        expected_revision=1,
        reason="Use full title.",
        **(fields | {"title": "Evening handover"}),
    )
    approved = approve(change, admin)
    need = selectors.current_plan(approved).training.get()
    with pytest.raises(ValidationError, match="Training"):
        services.close(**closure(approved, lead, training={need.pk: completed.pk}))


def test_future_change_and_retired_document_block_closure(lead, admin, director, guide, pdf):
    today = documents.laboratory_today()
    future = approve(
        services.create(
            actor=lead,
            **proposal(
                admin,
                effective_on=today + timedelta(days=1),
            ),
        ),
        admin,
    )
    with pytest.raises(ValidationError, match="effective date"):
        services.close(**closure(future, lead))
    version = in_effect(lead, director, guide, pdf, day=today)
    fields = proposal(admin, documents=[guide])
    approved = approve(services.create(actor=lead, **fields), admin)
    guide.refresh_from_db()
    documents.retire_document(
        actor=lead,
        document=guide,
        retired_on=today,
        expected_revision=guide.revision,
        reason="Desk closed.",
    )
    with pytest.raises(ValidationError):
        services.create(actor=lead, **fields)
    with pytest.raises(ValidationError):
        services.close(**closure(approved, lead, versions={guide.pk: version.pk}))


@pytest.mark.django_db(transaction=True)
def test_two_concurrent_corrections_cannot_replace_the_same_revision(lead, admin):
    change = services.create(actor=lead, **proposal(admin))
    barrier = Barrier(2, timeout=10)

    def save(title):
        try:
            with transaction.atomic():
                barrier.wait()
                return services.edit(
                    actor=lead,
                    change=change,
                    expected_revision=1,
                    reason="Clarify the title.",
                    **proposal(admin, title=title),
                ).revision
        except ValidationError:
            return None
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ["Morning rota", "Evening rota"]))
    assert set(results) == {2, None}
    assert change.plans.count() == 2
    assert AuditEvent.objects.filter(action="documents.change_edited").count() == 1


@pytest.mark.django_db(transaction=True)
def test_closure_waits_for_concurrent_correction_and_refuses_the_old_roster(
    lead, admin, tech, training_on
):
    completed = session(lead, tech)
    change = approve(
        services.create(actor=lead, **proposal(admin, training_topics=["Dispatch"])), admin
    )
    need = selectors.current_plan(change).training.get()
    evidence = closure(change, admin, training={need.pk: completed.pk})
    locking = Event()

    def observe(execute, sql, params, many, context):
        if "training_trainingrecord" in sql and "FOR UPDATE" in sql:
            locking.set()
        return execute(sql, params, many, context)

    def attempt():
        try:
            with connection.execute_wrapper(observe):
                return services.close(**evidence)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            session(lead, tech, completed)
            closing = pool.submit(attempt)
            assert locking.wait(timeout=10)
        with pytest.raises(ValidationError, match="current revision"):
            closing.result(timeout=10)
    change.refresh_from_db()
    need.refresh_from_db()
    assert change.state == ChangeState.APPROVED and need.evidence_id is None
