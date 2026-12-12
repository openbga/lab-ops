"""Round-two verification of signed closings on synthetic records."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from functools import partial
from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import confirmation
from accounts.models import KeptDraft
from core import signoffs
from core.models import AuditEvent, LabModule, SignOff
from desk.tests.test_kept_typing import browser_for
from links import services as link_services
from nonconformance import capa_services, services, signing
from nonconformance.models import Capa, CapaLink, CapaStatus, NonconformanceClosing, Status
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests.test_signed_closing import fresh
from tests import test_review_signed_closing as previous

pytestmark = pytest.mark.django_db
admin = previous.admin
agent = previous.agent
clinic = previous.clinic
ctx = previous.ctx
group = previous.group
helper = previous.helper
kind = previous.kind
lead = previous.lead
lead2 = previous.lead2
make_user = previous.make_user
module_on = previous.module_on
no_role = previous.no_role
plain_category = previous.plain_category
plain_static_storage = previous.plain_static_storage
plain_ticket = previous.plain_ticket
portal = previous.portal
quick_password_hasher = previous.quick_password_hasher
tech = previous.tech

NOTE = "Reviewed the synthetic shift record."
AUDIENCES = (
    "supervisor",
    "admin",
    "supervisor owner",
    "ordinary owner",
    "technical",
    "account manager",
    "client services",
    "roleless",
    "capability only",
    "inactive",
    "portal",
    "anonymous",
    "module off",
    "closed",
)


def session_after_change(case, audience, *, keep):
    actor = case.closer
    viewer = browser_for(actor)
    drawn = viewer.get(case.url())
    fields = previous.PostedControls(drawn).values
    if keep:
        previous.keep_page(viewer, actor, drawn, {"note": NOTE})
    if audience in {"supervisor owner", "ordinary owner"}:
        case.set_owner(actor)
    if audience == "closed":
        case.close(actor=case.other)
    role = {
        "admin": "admin",
        "ordinary owner": "client_services",
        "technical": "technical",
        "account manager": "account_manager",
        "client services": "client_services",
    }.get(audience)
    if role:
        actor.groups.set([Group.objects.get_or_create(name=role)[0]])
    elif audience in {"roleless", "capability only"}:
        actor.groups.clear()
        if audience == "capability only":
            actor.user_permissions.add(
                Permission.objects.get(
                    codename="view_patient_information", content_type__app_label="accounts"
                )
            )
    elif audience == "portal":
        viewer.force_login(case.w.portal)
    elif audience == "inactive":
        actor.is_active = False
        actor.save(update_fields=["is_active"])
    elif audience == "anonymous":
        viewer = Client()
    elif audience == "module off":
        LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    return viewer, fields


OUTSIDE = {
    "anonymous": 302,
    "inactive": 302,
    "portal": 403,
    "roleless": 403,
    "capability only": 403,
    "module off": 404,
}
SIGNERS = {"supervisor", "admin"}
UNAVAILABLE = {"closed", "supervisor owner"}


@pytest.mark.parametrize("audience", AUDIENCES)
def test_posted_revisions_and_current_access(kind, audience):
    viewer, fields = session_after_change(kind, audience, keep=False)
    current = kind.record().revision
    from core.models import SigningAttempts

    def failures():
        return (
            SigningAttempts.objects.filter(user=kind.closer)
            .values_list("failures", flat=True)
            .first()
            or 0
        )

    starting_closings = kind.closings()
    # All of these are representations a form parser can receive. Only a current
    # eligible form should reach the credential field on this deliberately refused POST.
    for version in (
        str(current - 1),
        str(current),
        str(current + 1),
        "0",
        "-1",
        "",
        "unknown",
        None,
    ):
        post = {
            **fields,
            "note": NOTE,
            "confirm_username": kind.closer.username,
            confirmation.PASSWORD_FIELD: "incorrect",
        }
        if version is None:
            del post["expected_revision"]
        else:
            post["expected_revision"] = version
        before = failures()
        reply = viewer.post(kind.url(), post)
        if audience in OUTSIDE:
            assert reply.status_code == OUTSIDE[audience]
        elif audience not in SIGNERS | UNAVAILABLE and version != str(current - 1):
            assert reply.status_code == 403
        else:
            assert reply.status_code == 200
            controls = previous.PostedControls(reply).values
            assert controls["note"] == NOTE
            assert not controls.get(confirmation.PASSWORD_FIELD)
            assert (confirmation.PASSWORD_FIELD in controls) == (audience in SIGNERS)
            if version != str(current):
                assert reply.context["refused"] == kind.stale
            elif audience in UNAVAILABLE:
                assert reply.context["unavailable"]
            else:
                assert confirmation.PASSWORD_FIELD in reply.context["form"].errors
        assert failures() - before == int(audience in SIGNERS and version == str(current))
    assert kind.closings() == starting_closings


@pytest.mark.parametrize("audience", AUDIENCES)
def test_kept_copy_matches_current_audience_for_each_stored_revision(kind, audience):
    viewer, _ = session_after_change(kind, audience, keep=True)
    current = kind.record().revision
    row = KeptDraft.objects.get(user=kind.closer)
    redirected = []
    # Each GET gets the same untaken, browser-bound copy. Roll back the take
    # between independent readings, including its one-use marker.
    for revision in (current - 1, current, None, 0, current + 1):
        with transaction.atomic():
            KeptDraft.objects.filter(pk=row.pk).update(revision=revision)
            response = viewer.get(kind.url())
            if audience in OUTSIDE:
                assert response.status_code == OUTSIDE[audience]
                assert NOTE not in response.content.decode()
                assert fresh(row).taken_at is None
            elif audience in UNAVAILABLE and response.status_code == 302:
                # Check all five independent readings even when some cannot recover the copy.
                assert response.url == kind.detail_url() and fresh(row).taken_at is None
                redirected.append(revision)
            else:
                assert response.status_code == 200
                fields = previous.PostedControls(response).values
                assert fields["note"] == NOTE
                assert int(fields["expected_revision"]) == (revision or 0)
                assert (confirmation.PASSWORD_FIELD in fields) == (audience in SIGNERS)
                assert not fields.get(confirmation.PASSWORD_FIELD)
                assert fresh(row).taken_at is not None
                if audience not in SIGNERS | UNAVAILABLE:
                    assert response.context["refused"] and response.context["unavailable"]
            transaction.set_rollback(True)
    assert not redirected, (
        f"A reader could not copy their note at these kept revisions: {redirected}"
    )


@pytest.mark.parametrize("change", ["closed", "supervisor owner"])
def test_a_supervisor_can_recover_an_unversioned_draft_after_losing_eligibility(kind, change):
    viewer = browser_for(kind.closer)
    previous.keep_page(viewer, kind.closer, viewer.get(kind.url()), {"note": NOTE})
    KeptDraft.objects.filter(user=kind.closer).update(revision=None)
    if change == "closed":
        other = browser_for(kind.other)
        assert (
            other.post(kind.url(), previous.signing_data(other.get(kind.url()))).status_code == 302
        )
    else:
        kind.set_owner(kind.closer)
    assert viewer.get(kind.detail_url()).status_code == 200
    response = viewer.get(kind.url())
    assert response.status_code == 200, "The saved closing note must remain available to copy."
    fields = previous.PostedControls(response).values
    assert fields["note"] == NOTE and confirmation.PASSWORD_FIELD not in fields


def test_note_and_signer_checks_accept_only_the_documented_shapes(kind):
    kind.close()
    [closing] = kind.closings()
    stored = SignOff.objects.get(pk=closing.sign_off_id)
    original = signoffs.signed(stored)

    def holds(payload):
        stored.content = json.dumps(payload)
        stored.checksum = signoffs.checksum_of(stored.content)
        return signing.closing_holds(closing, stored, kind.record_type, kind.pk, kind.facts_key)

    for bad in (None, True, 3, "text", [], {}):
        assert not holds(bad)
        assert not holds({**original, "signer": bad})
    for note in (None, True, 0, [], {}, "", " \n\t", "\u2003"):
        value = {**original["record"]["closing"], "note": note}
        assert not holds({**original, "record": {**original["record"], "closing": value}})
    assert holds(original)


def test_archived_closing_requires_the_signed_action_list(kind):
    kind.close()
    [closing] = kind.closings()
    stored = SignOff.objects.get(pk=closing.sign_off_id)
    document = signoffs.signed(stored)
    assert document["record"].pop("actions")
    # Render the same partial the historical detail page uses, from this detached copy.
    stored.content = json.dumps(document)
    stored.checksum = signoffs.checksum_of(stored.content)
    assert signoffs.intact(stored)
    disclosure = render_to_string(
        f"nonconformance/includes/{kind.key}_closing_facts.html",
        {"facts": document["record"], "level": 4},
    )
    assert "No actions." in disclosure and "Actions (0)" in disclosure
    assert not signing.closing_holds(closing, stored, kind.record_type, kind.pk, kind.facts_key)


@pytest.mark.parametrize("field", ["record_id", "signer.id"])
def test_intact_rejects_a_boolean_in_place_of_a_numeric_identity(kind, field):
    kind.close()
    [stored] = kind.closing_sign_offs()
    document = signoffs.signed(stored)
    # A detached example with an integer identity of one. True has a different
    # JSON type even though the two values compare equal in Python.
    if field == "record_id":
        stored.record_id = 1
        document["record_id"] = 1
        slot, key = document, "record_id"
    else:
        stored.signed_by_id = 1
        document["signer"]["id"] = 1
        slot, key = document["signer"], "id"
    for value in (1, True):
        slot[key] = value
        stored.content = json.dumps(document)
        stored.checksum = signoffs.checksum_of(stored.content)
        assert signoffs.intact(stored) is (type(value) is int)


quality_team = previous.quality_team
restricted_category = previous.restricted_category


def test_the_restricted_ticket_regression_also_works_at_the_help_example_number(
    ctx, restricted_category
):
    # The original test runs in a rolled-back pytest transaction. RESTART of
    # this identity column is transactional too. Only its next example id changes.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE desk_servicerequest ALTER COLUMN id RESTART WITH 123")
    try:
        previous.test_restricted_ticket_fields_and_person_link_are_absent_from_nc_closing(
            ctx, restricted_category
        )
    finally:
        row = NonconformanceClosing.objects.get()
        stored = SignOff.objects.get(pk=row.sign_off_id)
        detail = browser_for(ctx.tech).get(
            reverse("nonconformance:detail", args=[row.nonconformance_id])
        )
        assert detail.status_code == 200
        for content in (stored.content, previous.page_of(detail)):
            for value in (
                "REQ-000123",
                "Restricted intake for quality review",
                "Synthetic marked intake answer",
                "QA-PERSON-0183",
            ):
                assert value not in content


def closing_operation(record, actor):
    """Freeze both the revision and the exact candidate facts before either writer starts."""
    is_capa = isinstance(record, Capa)
    service = capa_services if is_capa else services
    record = fresh(record)
    facts = service.closing_facts(record)
    return partial(
        service.close,
        **{"capa" if is_capa else "nc": record},
        actor=actor,
        expected_revision=record.revision,
        shown_digest=signing.facts_digest(facts, actor),
        password_hash=actor.password,
        note=NOTE,
    ), facts


@pytest.mark.parametrize(
    "field", ["related title", "related status", "CAPA title", "CAPA status", "external label"]
)
def test_related_fields_named_in_the_nc_closing_help(ctx, plain_ticket, field):
    case = previous.NcKind(ctx, plain_ticket)
    related = plan.make_nc(ctx)
    services.add_relation(
        reason="Both incidents concern the same process.",
        actor=case.other,
        nc=case.record(),
        expected_revision=case.record().revision,
        other=related,
        relation="related",
    )
    plan.link_nc(ctx, case.record())
    related, capa = fresh(related), plan.cur(ctx)
    reader = browser_for(case.closer)
    shown = reader.get(case.url())
    before = case.facts()
    revision = case.record().revision
    reason = "Correct the shift reference."
    if field == "related title":
        services.update_details(
            actor=case.other,
            nc=related,
            expected_revision=related.revision,
            title="Related shift review",
            description=related.description,
            source=related.source,
            severity=related.severity,
            area=related.area,
            reason=reason,
        )
    elif field == "related status":
        services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=case.other,
            nc=related,
            expected_revision=related.revision,
            status=Status.INVESTIGATING,
        )
    elif field == "CAPA title":
        capa_services.update_details(
            actor=case.other,
            capa=capa,
            expected_revision=capa.revision,
            title="Revised shift plan",
            problem=capa.problem,
            origin=capa.origin,
            reason=reason,
        )
    elif field == "CAPA status":
        capa_services.change_status(
            reason="Move to the next stage of the investigation.",
            actor=case.other,
            capa=capa,
            expected_revision=capa.revision,
            status=CapaStatus.INVESTIGATING,
        )
    else:
        linked = case.external.link
        link_services.update_link(
            actor=case.other,
            link_id=linked.pk,
            expected_revision=linked.revision,
            display_label="Revised instrument order",
            reason=reason,
        )
    assert case.record().revision == revision
    updated = case.facts()
    if field == "related status":
        assert updated == before
    else:
        assert updated != before
        shown = previous.ask_to_sign_again(reader, case, shown)
        assert shown.context["refused"] == signing.SIGNED_CHANGED
    assert reader.post(case.url(), previous.signing_data(shown)).status_code == 302
    [stored] = case.closing_sign_offs()
    updated["closing"]["note"] = previous.CLOSING_NOTE
    assert signoffs.signed(stored)["record"] == updated


def overlap_at_statement(first, second, first_table, clause="FOR UPDATE"):
    """Pause the first transaction after a chosen database statement. Let the
    second finish or reach a database-reported lock wait before resuming the first."""
    first_locked = Event()
    release = Event()
    second_pid = Queue()

    def gate(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if (
            not first_locked.is_set()
            and clause in sql.upper()
            and 'FROM "' + first_table + '"' in sql
        ):
            first_locked.set()
            assert release.wait(15), "The controlling test did not release its first transaction."
        return result

    def run(operation, is_first):
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '12s'")
                if is_first:
                    with connection.execute_wrapper(gate):
                        return operation()
                cursor.execute("SELECT pg_backend_pid()")
                second_pid.put(cursor.fetchone()[0])
                return operation()
        except ValidationError as exc:
            return exc
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(run, first, True)
        try:
            assert first_locked.wait(10), "First operation never reached its target statement."
            b = pool.submit(run, second, False)
            pid = second_pid.get(timeout=10)
            deadline = monotonic() + 6
            with connection.cursor() as cursor:
                while not b.done():
                    cursor.execute("SELECT cardinality(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0] > 0:
                        break
                    assert monotonic() < deadline, "Second writer neither finished nor waited."
                    sleep(0.01)
        finally:
            release.set()
        return a.result(timeout=20), b.result(timeout=20)


def verify_signed(record, facts):
    current = fresh(record)
    [row] = current.closings.all()
    stored = SignOff.objects.get(pk=row.sign_off_id)
    assert signoffs.intact(stored) and current.closed_at == stored.signed_at
    expected = {**facts, "closing": {**facts["closing"], "note": NOTE}}
    assert signoffs.signed(stored)["record"] == expected
    action = "capa.closed" if isinstance(current, Capa) else "nonconformance.closed"
    event = AuditEvent.objects.get(action=action, object_id=str(record.pk))
    assert event.after["sign_off"] == stored.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("close_first", [False, True], ids=["edit-first", "close-first"])
@pytest.mark.parametrize(
    "edit",
    [
        "status",
        "reopen",
        "attach from CAPA",
        "attach from NC",
        "remove link",
        "remove link without NC revision",
        "open from NC",
        "record no CAPA",
        "close NC",
    ],
)
def test_capa_closing_and_changes_touching_a_nonconformance(ctx, edit, close_first):
    plan.to_checked(ctx)
    nc = plan.ready_nc(ctx)
    attaching = edit.startswith("attach")
    if not attaching:
        link = plan.link_nc(ctx, nc)
    nc = fresh(nc)
    if edit == "reopen":
        close_nc, _ = closing_operation(nc, ctx.lead)
        nc = close_nc()
    capa = plan.cur(ctx)
    close_capa, capa_facts = closing_operation(capa, ctx.lead2)
    nc_args = {"actor": ctx.lead, "nc": nc, "expected_revision": nc.revision}
    capa_args = {"actor": ctx.lead, "capa": capa, "expected_revision": capa.revision}
    first_edit_table = nc._meta.db_table
    if edit == "status":
        change = partial(
            services.change_status,
            reason="Move to the next stage of the investigation.",
            **nc_args,
            status=Status.INVESTIGATING,
        )
    elif edit == "reopen":
        change = partial(services.reopen, **nc_args, reason="An additional check is due.")
    elif edit == "attach from CAPA":
        change = partial(
            capa_services.link_nonconformance,
            reason="The plan addresses this incident.",
            **capa_args,
            nc=nc,
        )
        first_edit_table = capa._meta.db_table
    elif edit == "attach from NC":
        change = partial(
            capa_services.link_from_nonconformance,
            reason="The plan addresses this incident.",
            **nc_args,
            capa=capa,
        )
        first_edit_table = capa._meta.db_table
    elif edit.startswith("remove link"):
        change = partial(
            capa_services.unlink_nonconformance,
            **capa_args,
            link=link,
            expected_nc_revision=nc.revision if edit == "remove link" else None,
            reason="Reviewed separately.",
        )
        first_edit_table = capa._meta.db_table
    elif edit == "open from NC":
        change = partial(
            capa_services.open_from_nonconformance,
            reason="Follow-up is needed to prevent recurrence.",
            **nc_args,
            owner=ctx.agent,
            title="Second review",
            problem="Check the other shift.",
        )
    elif edit == "record no CAPA":
        change = partial(capa_services.record_no_capa, **nc_args, note="Reviewed separately.")
    else:
        change, nc_facts = closing_operation(nc, ctx.lead)
        first_edit_table = capa._meta.db_table

    if close_first:
        closed, edited = overlap_at_statement(close_capa, change, capa._meta.db_table)
    else:
        edited, closed = overlap_at_statement(change, close_capa, first_edit_table)
    refused_close = isinstance(closed, ValidationError)
    refused_edit = isinstance(edited, ValidationError)
    if edit in {"status", "reopen"}:
        # If CAPA holds only its own row, the NC edit can commit before it takes
        # the related lock. The CAPA must either precede that edit or refuse its old digest.
        assert not refused_edit
        if refused_close:
            assert closed.messages == [signing.SIGNED_CHANGED]
        else:
            assert fresh(capa).closed_at <= fresh(nc).updated_at
    elif edit in {"open from NC", "record no CAPA"}:
        assert not refused_close
        assert refused_edit == (edit == "record no CAPA")
        if refused_edit:
            assert "remove" in str(edited)
    else:
        assert (refused_close, refused_edit) == (not close_first, close_first)
        if refused_close:
            assert closed.messages == [
                signing.SIGNED_CHANGED if edit == "close NC" else capa_services.STALE
            ]
        if edit == "close NC" and not refused_edit:
            verify_signed(nc, nc_facts)
    if refused_close:
        assert not fresh(capa).closings.exists()
    else:
        verify_signed(capa, capa_facts)
    if attaching or edit.startswith("remove link"):
        active = CapaLink.objects.filter(capa=capa, nonconformance=nc, removed_at__isnull=True)
        assert active.exists() == ((not refused_edit) if attaching else refused_edit)


def two_plans(world):
    """Use the same intake supervisor for both plans. The lead approves and links them,
    leaving admin and lead2 independent for closing."""
    plan.to_checked(world)
    other = copy(world)
    other.capa = capa_services.raise_capa(
        actor=world.capa.raised_by,
        title="Review the second instrument",
        problem="Compare both shifts.",
        origin="trend",
        owner=world.agent,
    )
    plan.to_checked(other)
    return world, other


@pytest.mark.django_db(transaction=True)
def test_two_capas_sharing_nonconformances_can_both_sign(ctx):
    left, right = two_plans(ctx)
    first, second = plan.ready_nc(ctx), plan.ready_nc(ctx)
    for case, links in ((left, (second, first)), (right, (first, second))):
        for linked in links:
            plan.link_nc(case, linked)
    a, fa = closing_operation(left.capa, ctx.admin)
    b, fb = closing_operation(right.capa, ctx.lead2)
    answers = overlap_at_statement(a, b, first._meta.db_table)
    assert all(isinstance(answer, Capa) for answer in answers)
    for case, facts in ((left, fa), (right, fb)):
        assert {row["id"] for row in facts["nonconformances"]} == {first.pk, second.pk}
        assert {row["status"] for row in facts["nonconformances"]} == {"Verification"}
        verify_signed(case.capa, facts)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("selected", ["lower", "higher"])
@pytest.mark.parametrize("nc_first", [True, False])
def test_nc_with_two_capas_closes_consistently_against_either(ctx, selected, nc_first):
    left, right = two_plans(ctx)
    nc = plan.ready_nc(ctx)
    for case in (right, left):
        plan.link_nc(case, nc)
    case = left if selected == "lower" else right
    cc, capa_facts = closing_operation(case.capa, ctx.admin)
    cn, nc_facts = closing_operation(nc, ctx.lead2)
    first, second = (cn, cc) if nc_first else (cc, cn)
    done, refused = overlap_at_statement(first, second, Capa._meta.db_table)
    assert not isinstance(done, ValidationError)
    assert isinstance(refused, ValidationError) and refused.messages == [signing.SIGNED_CHANGED]
    winner, winning_facts = (nc, nc_facts) if nc_first else (case.capa, capa_facts)
    verify_signed(winner, winning_facts)
    # Re-reading makes the loser eligible to sign the winner's new status.
    loser, signer = (case.capa, ctx.admin) if nc_first else (nc, ctx.lead2)
    retry, refreshed = closing_operation(loser, signer)
    retry()
    verify_signed(loser, refreshed)
    if nc_first:
        assert refreshed["nonconformances"][0]["status"] == "Closed"
        assert len(nc_facts["capa_decision"]["capas"]) == 2
    else:
        assert {row["id"]: row["status"] for row in refreshed["capa_decision"]["capas"]} == {
            case.capa.pk: "Closed",
            (right if case is left else left).capa.pk: "Effectiveness check",
        }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "edit", ["attach to another CAPA", "unlink existing CAPA", "open new CAPA"]
)
def test_nc_closing_rechecks_link_membership_after_selecting_the_capas(ctx, edit):
    left, right = two_plans(ctx)
    nc = plan.ready_nc(ctx)
    link = plan.link_nc(left, nc)
    nc = fresh(nc)
    close, shown = closing_operation(nc, ctx.lead)
    work = {"actor": ctx.lead2, "nc": nc, "expected_revision": nc.revision}
    if edit == "attach to another CAPA":
        edit_link = partial(
            capa_services.link_from_nonconformance,
            reason="The plan addresses this incident.",
            **work,
            capa=right.capa,
        )
    elif edit == "open new CAPA":
        edit_link = partial(
            capa_services.open_from_nonconformance,
            reason="Follow-up is needed to prevent recurrence.",
            **work,
            owner=ctx.agent,
            title="Second plan",
            problem="Follow up the revised finding.",
        )
    else:
        capa = plan.cur(left)
        edit_link = partial(
            capa_services.unlink_nonconformance,
            actor=ctx.lead2,
            capa=capa,
            expected_revision=capa.revision,
            expected_nc_revision=nc.revision,
            link=link,
            reason="Remove the duplicated reference.",
        )
    signed, edited = overlap_at_statement(close, edit_link, Capa._meta.db_table)
    if edit == "unlink existing CAPA":
        verify_signed(nc, shown)
        assert not isinstance(signed, ValidationError)
        assert isinstance(edited, ValidationError) and "changed" in str(edited)
    else:
        assert isinstance(signed, ValidationError) and signed.messages == [services.STALE]
        assert not isinstance(edited, ValidationError)
        assert not nc.closings.exists()
        again, updated = closing_operation(nc, ctx.lead)
        again()
        verify_signed(nc, updated)
        represented = {item["id"] for item in updated["capa_decision"]["capas"]}
        assert represented == set(
            CapaLink.objects.filter(nonconformance=nc).values_list("capa_id", flat=True)
        )


@pytest.mark.django_db(transaction=True)
def test_two_nonconformances_sharing_two_capas_can_both_close(ctx):
    left, right = two_plans(ctx)
    first, second = plan.ready_nc(ctx), plan.ready_nc(ctx)
    for nc, cases in ((first, (left, right)), (second, (right, left))):
        for case in cases:
            plan.link_nc(case, nc)
    a, fa = closing_operation(first, ctx.lead)
    b, fb = closing_operation(second, ctx.lead2)
    answers = overlap_at_statement(a, b, Capa._meta.db_table)
    assert not any(isinstance(answer, ValidationError) for answer in answers)
    for nc, facts in ((first, fa), (second, fb)):
        assert {item["id"] for item in facts["capa_decision"]["capas"]} == {
            left.capa.pk,
            right.capa.pk,
        }
        verify_signed(nc, facts)


lis = previous.lis


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("who", ["action person", "signer"])
def test_names_at_signing_after_the_closing_reads_its_last_fact(lis, kind, who):
    person = kind.w.tech if who == "action person" else kind.closer
    close, facts = closing_operation(kind.record(), kind.closer)
    committed = []

    def rename():
        account = fresh(person)
        account.first_name, account.last_name = "Revised", "Name"
        account.save()
        transaction.on_commit(lambda: committed.append(timezone.now()))

    result, _ = overlap_at_statement(
        close, rename, kind.closing_model._meta.db_table, clause="COUNT("
    )
    [renamed_at] = committed
    if isinstance(result, ValidationError):
        assert result.messages == [signing.SIGNED_CHANGED] and not kind.closings()
    else:
        verify_signed(kind.record(), facts)
        [stored] = kind.closing_sign_offs()
        if who == "action person":
            [action] = signoffs.signed(stored)["record"]["actions"]
            assert action["person"]["id"] == person.pk
            name = action["person"]["name"]
        else:
            name = stored.signer_name
        assert name == "Revised Name" or stored.signed_at <= renamed_at, (
            f"Rename committed at {renamed_at}; {name!r} signed at {stored.signed_at}"
        )
