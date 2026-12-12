"""Exercise overlapping legitimate saves on separate PostgreSQL connections."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from core import signoffs
from core.models import AuditEvent, SignOff
from internal_audits import programme_services as ps
from internal_audits import services
from internal_audits.models import Audit, AuditCoverage
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_programme_services import add, approve, events, item_values, write
from nonconformance.signing import SIGNED_CHANGED, facts_digest

pytestmark = pytest.mark.django_db(transaction=True)


def overlap(first, second, *, roll_back=False):
    """Keep the first save uncommitted until PostgreSQL confirms the second is waiting for it."""
    pids = Queue()

    def worker():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            return second()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            result = first()
            waiting = pool.submit(worker)
            pid = pids.get(timeout=10)
            deadline = monotonic() + 15
            with connection.cursor() as cursor:
                while monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    if waiting.done():
                        pytest.fail(
                            f"Second save finished before first committed: {waiting.result()}"
                        )
                    sleep(0.01)
                else:
                    pytest.fail("PostgreSQL never reported the first writer blocking the second")
            if roll_back:
                transaction.set_rollback(True)
        return result, waiting.result(timeout=15)


def drawn_approval(programme, signer):
    drawn = fresh(programme)
    digest = facts_digest(ps.approval_facts(drawn), signer)

    def save():
        return ps.approve(
            actor=signer,
            programme=drawn,
            expected_revision=drawn.revision,
            password_hash=signer.password,
            shown_digest=digest,
            reason="The planned coverage is sufficient.",
        )

    return save


def refused(save, message):
    def check():
        with pytest.raises(ValidationError) as exc:
            save()
        assert exc.value.messages == [message]

    return check


def test_two_supervisors_approve_the_same_revision(modules_on, aud, sup, sup2):
    programme = write(aud)
    item = add(programme, aud)
    revision = fresh(programme).revision
    first, second = (drawn_approval(programme, actor) for actor in (sup, sup2))

    overlap(first, refused(second, ps.STALE))

    assert fresh(programme).revision == revision + 1
    assert fresh(item).approved_in == 1
    approval = programme.approvals.get()
    assert approval.number == 1
    assert SignOff.objects.get(pk=approval.sign_off_id).signed_by_id == sup.pk
    assert events(programme, "audit_programme.approved").count() == 1


@pytest.mark.parametrize("first_writer", ["editor", "signer"])
def test_edit_and_approval_use_one_programme_revision(modules_on, aud, sup, first_writer):
    programme = write(aud)
    item = add(programme, aud)
    revision = fresh(programme).revision
    sign = drawn_approval(programme, sup)

    def change():
        return ps.update_item(
            actor=aud,
            programme=programme,
            item=item,
            expected_revision=revision,
            **item_values(area="Review room"),
            change_reason="Clarify the area covered.",
        )

    if first_writer == "editor":
        overlap(change, refused(sign, ps.STALE))
        assert fresh(item).area == "Review room"
        assert fresh(item).approved_in is None
        assert not programme.approvals.exists()
        assert not SignOff.objects.filter(record_type=ps.SIGNED_RECORD).exists()
        assert not events(programme, "audit_programme.approved").exists()
    else:
        overlap(sign, refused(change, ps.STALE))
        signed = SignOff.objects.get(pk=programme.approvals.get().sign_off_id)
        assert signoffs.signed(signed)["record"]["items"][0]["area"] == item.area
        assert fresh(item).area == item.area
        assert fresh(item).approved_in == 1
        assert not events(programme, "audit_programme.item_updated").exists()
    assert fresh(programme).revision == revision + 1


@pytest.fixture
def plan_item(make_audit, plan_args, aud2, request):
    """Open a new audit or revise an existing plan as a different person from the signer."""
    if request.param == "create":
        return lambda item: make_audit(creator=aud2, lead=aud2, items=[item])

    audit = make_audit(creator=aud2, lead=aud2)

    def change(item):
        return services.update_plan(
            actor=aud2,
            audit=audit,
            expected_revision=audit.revision,
            lead=aud2,
            items=[item],
            **plan_args,
            reason="Align the scope with the programme.",
        )

    return change


@pytest.mark.parametrize("plan_item", ["create", "edit"], indirect=True)
@pytest.mark.parametrize("roll_back", [False, True], ids=["committed", "rolled-back"])
def test_plan_waits_for_a_first_approval(modules_on, aud, sup, plan_item, roll_back):
    programme = write(aud)
    item = add(programme, aud)
    sign = drawn_approval(programme, sup)

    def plan():
        return plan_item(item)

    if roll_back:
        audit_count = Audit.objects.count()
        event_count = AuditEvent.objects.count()
        overlap(sign, refused(plan, services.ITEM_UNAVAILABLE), roll_back=True)
        assert not AuditCoverage.objects.exists()
        assert not programme.approvals.exists()
        assert not SignOff.objects.filter(record_type=ps.SIGNED_RECORD).exists()
        assert fresh(item).approved_in is None
        assert Audit.objects.count() == audit_count
        assert AuditEvent.objects.count() == event_count
    else:
        _, audit = overlap(sign, plan)
        assert fresh(item).approved_in == 1
        assert AuditCoverage.objects.get().audit_id == audit.pk
        actions = AuditEvent.objects.filter(
            object_type="internal_audits.audit", object_id=str(audit.pk)
        )
        assert actions.filter(after__programme_item_ids=[item.pk]).count() == 1


@pytest.mark.parametrize("plan_item", ["create", "edit"], indirect=True)
@pytest.mark.parametrize("first_writer", ["planner", "remover"])
def test_plan_and_removal_are_ordered(modules_on, aud, sup, plan_item, first_writer):
    programme = write(aud)
    item = add(programme, aud)
    current = approve(programme, sup)

    def remove():
        return ps.remove_item(
            actor=aud,
            programme=programme,
            expected_revision=current.revision,
            item=item,
            reason="The process has moved.",
        )

    def plan():
        return plan_item(item)

    if first_writer == "planner":
        audit, _ = overlap(plan, remove)
        row = AuditCoverage.objects.get(item=item)
        assert row.audit_id == audit.pk
        assert row.removed_at is None
    else:
        audit_count = Audit.objects.count()
        overlap(remove, refused(plan, services.ITEM_UNAVAILABLE))
        assert not AuditCoverage.objects.exists()
        assert Audit.objects.count() == audit_count
        assert not AuditEvent.objects.filter(action="internal_audit.plan_updated").exists()
    assert fresh(item).removed_by_id == aud.pk
    assert events(programme, "audit_programme.item_removed").count() == 1


def test_approval_waits_for_signer_name_and_rechecks_digest(modules_on, aud, sup):
    programme = write(aud)
    item = add(programme, aud)
    sign = drawn_approval(programme, sup)

    def rename():
        account = fresh(sup)
        account.first_name = "Synthetic"
        account.last_name = "Reviewer"
        account.save(update_fields=["first_name", "last_name"])

    overlap(rename, refused(sign, SIGNED_CHANGED))
    assert fresh(item).approved_in is None
    assert not programme.approvals.exists()
    assert not events(programme, "audit_programme.approved").exists()


@pytest.mark.parametrize("first_writer", ["signer", "planner"])
def test_report_and_plan_edit_use_one_audit_revision(
    running, aud, sup, sup2, aud2, plan_args, first_writer
):
    programme = write(aud)
    item = add(programme, aud)
    approve(programme, sup)
    running = services.prepare_report(
        actor=sup,
        audit=running,
        expected_revision=fresh(running).revision,
        summary="Checked the synthetic workflow.",
        reason="The team has completed its review.",
    )
    revision = running.revision
    facts_shown = services.prepared_facts(running, sup2)

    def sign():
        return services.sign_report(
            actor=sup2,
            audit=running,
            expected_revision=revision,
            shown_digest=facts_digest(facts_shown, sup2),
            password_hash=sup2.password,
            reason="The findings support the report.",
        )

    def plan():
        return services.update_plan(
            actor=aud2,
            audit=running,
            expected_revision=revision,
            lead=sup,
            auditors=[aud],
            items=[item],
            reason="Count the work against the receiving item.",
            **plan_args,
        )

    if first_writer == "signer":
        overlap(sign, refused(plan, services.STALE))
        assert fresh(running).is_reported
        assert not AuditCoverage.objects.filter(audit=running).exists()
    else:
        overlap(plan, refused(sign, services.STALE))
        assert not fresh(running).is_reported
        assert AuditCoverage.objects.get(audit=running).item_id == item.pk
        assert services.prepared_facts(fresh(running), sup2) == facts_shown
        assert not services.prepared(fresh(running))
    assert fresh(running).revision == revision + 1
