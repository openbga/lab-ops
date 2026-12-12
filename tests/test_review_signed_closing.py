"""Independent regression checks for signed CAPA and nonconformance closings on synthetic data."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from pathlib import Path
from queue import Queue
from threading import Barrier, Event
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F
from django.db.models.functions import Now
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import confirmation
from accounts.models import AccountSession, KeptDraft, SignInEvent
from core import signoffs
from core.audit import snapshot
from core.models import AuditEvent, LabModule, SignOff
from desk.tests.test_kept_typing import browser_for
from links import services as link_services
from links.models import ExternalSystem
from links.tests.conftest import lis as lis
from nonconformance import capa_services, services, signing
from nonconformance.models import Capa, CapaStatus, Nonconformance, NonconformanceClosing, Status
from nonconformance.tests import conftest as nc_fixtures
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests import test_capa_verification as verification_cases
from nonconformance.tests import test_files as file_cases
from nonconformance.tests import test_signed_closing as closing_cases
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page
from nonconformance.tests.test_signed_closing import CapaKind, NcKind, fresh, hidden, page_of
from request_forms import definition
from request_forms import services as form_services
from request_forms.models import FieldKind, RequestTemplate
from tests.test_demo_seed import SHARED

pytestmark = pytest.mark.django_db

admin = nc_fixtures.admin
agent = nc_fixtures.agent
clinic = nc_fixtures.clinic
group = nc_fixtures.group
lead = nc_fixtures.lead
lead2 = nc_fixtures.lead2
make_user = nc_fixtures.make_user
module_on = nc_fixtures.module_on
no_role = nc_fixtures.no_role
plain_category = nc_fixtures.plain_category
plain_static_storage = nc_fixtures.plain_static_storage
plain_ticket = nc_fixtures.plain_ticket
portal = nc_fixtures.portal
quality_team = nc_fixtures.quality_team
quick_password_hasher = nc_fixtures.quick_password_hasher
restricted_category = nc_fixtures.restricted_category
tech = nc_fixtures.tech
ctx = closing_cases.ctx
kind = closing_cases.kind
helper = closing_cases.helper


@pytest.mark.parametrize(
    "audience,detail_status,close_status",
    [
        ("anonymous", 302, 302),
        ("inactive supervisor", 302, 302),
        ("portal", 403, 403),
        ("roleless", 403, 403),
        ("capability only", 403, 403),
        ("client services owner", 200, 403),
        ("technical", 200, 403),
        ("account manager", 200, 403),
        ("supervisor owner", 200, 302),
        ("supervisor", 200, 200),
        ("admin", 200, 200),
    ],
)
def test_closing_audience_and_signed_detail(
    client,
    kind,
    make_user,
    audience,
    detail_status,
    close_status,
):
    if audience == "supervisor owner":
        kind.set_owner(kind.other)
    if audience == "inactive supervisor":
        actor = make_user("absent", "supervisor", is_active=False)
    elif audience == "account manager":
        actor = make_user("quality-reader", "account_manager")
    else:
        actor = {
            "anonymous": None,
            "portal": kind.w.portal,
            "roleless": kind.w.no_role,
            "capability only": kind.w.no_role,
            "client services owner": kind.owner,
            "technical": kind.w.tech,
            "supervisor owner": kind.other,
            "supervisor": kind.closer,
            "admin": kind.w.admin,
        }[audience]
    if actor is not None:
        if audience == "capability only":
            actor.user_permissions.add(
                Permission.objects.get(
                    codename="view_patient_information", content_type__app_label="accounts"
                )
            )
        client.force_login(actor)

    for address in (kind.close_url, kind.detail_url_name):
        missing = reverse(address, args=[kind.pk + 10000])
        expected = 404 if detail_status == 200 else detail_status
        for method in ("get", "head", "post"):
            response = getattr(client, method)(missing)
            assert response.status_code == expected, (audience, address, method)
            assert kind.effectiveness_note not in response.content.decode()

    drawn = client.get(kind.url())
    head = client.head(kind.url())
    assert drawn.status_code == head.status_code == close_status
    if audience == "supervisor owner":
        assert drawn.url == head.url == kind.detail_url()
    elif close_status == 302:
        assert drawn.url.startswith(reverse("account_login"))
    note = "Independent review of the completed actions."
    data = {"expected_revision": kind.record().revision, "note": note}
    if close_status == 200:
        data.update(hidden(drawn))
    if actor:
        data["confirm_username"] = actor.username
        data[confirmation.PASSWORD_FIELD] = PASSWORD
    posted = client.post(kind.url(), data)
    if close_status == 200:
        assert posted.status_code == 302 and posted.url == kind.detail_url()
        assert kind.closing_sign_offs()[0].signed_by_id == actor.pk
    else:
        expected = 200 if audience == "supervisor owner" else close_status
        assert posted.status_code == expected
        assert not kind.closings() and not kind.is_closed()
        kind.close(note=note)
    [sign_off] = kind.closing_sign_offs()
    for method in ("get", "head", "post"):
        response = getattr(client, method)(kind.detail_url())
        assert response.status_code == detail_status
        body = response.content.decode()
        if method == "head":
            assert body == ""
        else:
            for value in (sign_off.checksum, kind.effectiveness_note, note):
                assert (value in body) is (detail_status == 200)
    assert len(kind.closings()) == 1

    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    for url in (kind.url(), kind.detail_url()):
        for method in ("get", "head", "post"):
            response = getattr(client, method)(url)
            assert response.status_code == 404
            assert sign_off.checksum not in response.content.decode()


@pytest.mark.parametrize("changed", ["role removed", "account inactive", "password changed"])
def test_prior_form_respects_current_account(client, kind, changed):
    actor = kind.closer
    client.force_login(actor)
    drawn = client.get(kind.url())
    assert drawn.status_code == 200
    if changed == "role removed":
        actor.groups.remove(Group.objects.get(name="supervisor"))
    elif changed == "account inactive":
        actor.is_active = False
        actor.save(update_fields=["is_active"])
    else:
        actor.set_password(PASSWORD + " changed")
        actor.save(update_fields=["password"])
    failures = SignInEvent.objects.filter(kind="reauth_failed")
    before = failures.count()
    response = client.post(
        kind.url(),
        {
            **hidden(drawn),
            "note": "Reviewed.",
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    if changed == "role removed":
        assert response.status_code == 403
    else:
        assert response.status_code == 302 and response.url.startswith(reverse("account_login"))
    assert failures.count() == before
    assert kind.closings() == [] and not kind.is_closed()


def test_restricted_ticket_fields_and_person_link_are_absent_from_nc_closing(
    ctx,
    restricted_category,
):
    from desk.selectors import staff_requests

    actor = ctx.lead
    actor.user_permissions.add(
        Permission.objects.get(
            codename="view_patient_information", content_type__app_label="accounts"
        )
    )
    template = RequestTemplate.objects.create(
        key="quality-intake", name="Quality intake", category=restricted_category
    )
    template.fields.create(
        key="specimen_contact",
        label="Specimen contact",
        kind=FieldKind.SHORT_TEXT,
        position=10,
        holds_patient_information=True,
    )
    answer = "Synthetic marked intake answer"
    person_identifier = "QA-PERSON-0183"
    ticket = form_services.create_request_with_form(
        actor=actor,
        template=template,
        expected_definition=definition.token(template),
        values={"specimen_contact": answer},
        subject="Restricted intake for quality review",
        first_entry_kind="note",
        channel="phone",
    )
    link, _ = link_services.add_link(
        actor=actor,
        request_id=ticket.pk,
        system=ExternalSystem.objects.get(key="lis"),
        record_type="patient",
        identifier=person_identifier,
    )
    nc = NcKind(ctx, ticket)
    assert not staff_requests(ctx.tech).filter(pk=ticket.pk).exists()
    signer = Client()
    signer.force_login(nc.closer)
    reader = Client()
    reader.force_login(ctx.tech)
    supervisor_detail = signer.get(nc.detail_url())
    assert ticket.number in page_of(supervisor_detail)
    drawn = signer.get(nc.url())
    assert drawn.status_code == 200
    signed = signer.post(
        nc.url(),
        {
            **hidden(drawn),
            "note": "Work checked.",
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )
    assert signed.status_code == 302 and nc.is_closed()
    [sign_off] = nc.closing_sign_offs()
    detail = reader.get(nc.detail_url())
    assert detail.status_code == 200 and sign_off.checksum in detail.content.decode()
    # The page's main part: the help drawer's examples name a ticket number of their own.
    for content in (page_of(drawn), page_of(detail), sign_off.content):
        for protected in (
            ticket.number,
            ticket.subject,
            answer,
            person_identifier,
            link.link.display_label,
        ):
            assert protected not in content


@pytest.mark.parametrize("malformation", ["document", "signer"])
def test_closing_with_unreadable_signature_structure_is_reported_as_a_mismatch(kind, malformation):
    kind.close()
    [closing] = kind.closings()
    stored = SignOff.objects.get(pk=closing.sign_off_id)
    # Model what the reader sees, in memory. The database history stays immutable.
    malformed = [] if malformation == "document" else {**signoffs.signed(stored), "signer": ["?"]}
    stored.content = json.dumps(malformed)
    stored.checksum = signoffs.checksum_of(stored.content)
    assert not signing.closing_holds(closing, stored, kind.record_type, kind.pk, kind.facts_key)


def test_signoff_without_the_required_closing_note_is_marked_as_a_mismatch(kind):
    kind.close()
    [closing] = kind.closings()
    stored = SignOff.objects.get(pk=closing.sign_off_id)
    # Exercise the historical reader with an incomplete in-memory copy.
    document = signoffs.signed(stored)
    del document["record"]["closing"]["note"]
    stored.content = json.dumps(document, sort_keys=True, separators=(",", ":"))
    stored.checksum = signoffs.checksum_of(stored.content)
    assert signoffs.intact(stored)
    assert not signing.closing_holds(closing, stored, kind.record_type, kind.pk, kind.facts_key)


def test_closing_adds_only_the_documented_signature_fields_to_the_audit_snapshot(kind):
    before = snapshot(kind.record())
    kind.close()
    after = snapshot(kind.record())
    [closing] = kind.closings()
    signature = SignOff.objects.get(pk=closing.sign_off_id)
    event = AuditEvent.objects.get(action=kind.event, object_id=str(kind.pk))
    assert event.before == before
    assert event.after == {
        **after,
        "closing": closing.number,
        "sign_off": signature.pk,
        "meaning": "approved",
        "signer_roles": signature.signer_roles,
        "signed_at": signature.signed_at.isoformat(),
        "checksum": signature.checksum,
    }


def test_signed_file_and_label_stay_as_closed_after_withdrawal_and_rename(
    client, ctx, plain_ticket
):
    nc = NcKind(ctx, plain_ticket)
    [attached] = file_cases.add(ctx.agent, nc.record())
    nc.close()
    [signature] = nc.closing_sign_offs()
    signed = signoffs.signed(signature)["record"]
    [signed_file] = signed["files"]
    assert signed_file["sha256"] == attached.sha256
    assert signed_file["withdrawn"] is False
    old_label = signed["records"][0]["label"]
    file_cases.withdraw(ctx.lead, attached)
    nc.change_linked()
    assert nc.facts()["files"][0]["withdrawn"] is True
    assert nc.facts()["records"][0]["label"] != old_label
    client.force_login(ctx.tech)
    [archived] = client.get(nc.detail_url()).context["closings"]
    assert archived.intact and archived.signed == signed
    assert SignOff.objects.get(pk=signature.pk).checksum == signature.checksum


@pytest.mark.parametrize("family", ["capa", "nc"])
@pytest.mark.parametrize("reopened_before_upgrade", [False, True])
def test_0006_upgrades_existing_closed_and_reopened_records_without_inventing_signatures(
    client, ctx, plain_ticket, family, reopened_before_upgrade, lis
):
    kind = CapaKind(ctx, legacy=True) if family == "capa" else NcKind(ctx, plain_ticket)
    old = ("nonconformance", "0005_capa_verification")
    # Upgraded to the latest migrations (0006 and every one after it), as a deployment is.
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    # Migration 0008 is reversed first and refused while a CAPA has a planned check or a check
    # row other than the copy of its current check: the CAPA stands as one from before 0006, its
    # plan approved before checks were planned and its checks never kept as rows (the rows this
    # release's services wrote are taken out, the trigger that keeps them off meanwhile).
    Capa.objects.update(check_plan="", check_from=None)
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE nonconformance_capacheck DISABLE TRIGGER capa_check_immutable")
        cursor.execute("DELETE FROM nonconformance_capacheck")
        cursor.execute("ALTER TABLE nonconformance_capacheck ENABLE TRIGGER capa_check_immutable")
    model, pk = type(kind.record()), kind.pk
    # The columns of the record at 0005: the model's own reads would name the planned check's
    # columns (migration 0008), which do not exist there, so the CAPA is written and read through
    # its columns of 0005 only (its id taken before).
    columns = [
        field.attname
        for field in model._meta.concrete_fields
        if field.attname not in {"check_plan", "check_from"}
    ]

    def stored():
        return model.objects.filter(pk=pk).values(*columns).get()

    MigrationExecutor(connection).migrate([old])
    try:
        if kind.key == "capa":
            # Closed and, for the second case, reopened as the services before 0006 did it.
            Capa.objects.filter(pk=pk).update(
                status=CapaStatus.CLOSED,
                closed_at=timezone.now(),
                closed_by=kind.closer,
                closure_note="Closed long ago.",
            )
            if reopened_before_upgrade:
                approved = Capa.objects.filter(pk=pk).values_list("approved_revision", flat=True)
                Capa.objects.filter(pk=pk).update(
                    status=CapaStatus.IMPLEMENTING if approved.get() else CapaStatus.INVESTIGATING,
                    closed_at=None,
                    closed_by=None,
                    closure_note="",
                    effectiveness="",
                    effectiveness_note="",
                    effectiveness_checked_by=None,
                    effectiveness_checked_at=None,
                    revision=F("revision") + 1,
                )
        else:
            kind.legacy_close()
            if reopened_before_upgrade:
                # Only the fields present at 0005. The current service would also read
                # recurrence marks and links added in later migrations.
                Nonconformance.objects.filter(pk=pk).update(
                    status="investigating",
                    closed_at=None,
                    closed_by=None,
                    closure_note="",
                    effectiveness="",
                    effectiveness_note="",
                    effectiveness_checked_by=None,
                    effectiveness_checked_at=None,
                    revision=F("revision") + 1,
                )
        legacy = stored()
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert stored() == legacy
    assert kind.closings() == []
    client.force_login(kind.closer)
    main = page_of(client.get(kind.detail_url()))
    assert ("Closed before closings were signed" in main) == (not reopened_before_upgrade)
    if not reopened_before_upgrade:
        kind.reopen()
    kind.to_closable()
    kind.close()
    [first] = kind.closings()
    assert first.number == 1
    assert signoffs.intact(SignOff.objects.get(pk=first.sign_off_id))


def test_repeated_demo_seed_and_reset_each_leave_one_intact_closing(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    output = StringIO()

    def read_demo_closing():
        nc = Nonconformance.objects.get(title="Report sent to a former project contact")
        # That record's closings (the seed's recurrence story closes another record too).
        [closing] = signing.closings(
            NonconformanceClosing.objects.filter(nonconformance=nc),
            services.SIGNED_RECORD,
            nc.pk,
            "nonconformance",
        )
        assert closing.number == 1 and closing.intact
        assert closing.sign_off.signer_username == "demo_supervisor"
        assert closing.sign_off.signed_at == nc.closed_at
        assert closing.signed["closing"]["note"] == nc.closure_note
        event = AuditEvent.objects.get(action="nonconformance.closed", object_id=str(nc.pk))
        assert event.after["sign_off"] == closing.sign_off_id
        return closing.sign_off_id, closing.sign_off.checksum

    call_command("seed_demo", verbosity=0, stdout=output)
    initial = read_demo_closing()
    call_command("seed_demo", verbosity=0, stdout=output)
    assert read_demo_closing() == initial
    call_command("reset_demo", interactive=False, verbosity=0, stdout=output)
    read_demo_closing()


def _on_connection(operation, *args, **kwargs):
    """Return the outcome of an ordinary service call and release this worker's connection."""
    try:
        return operation(*args, **kwargs)
    except ValidationError as refusal:
        return refusal
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("paused", ["capa", "nc"])
def test_linked_closings_cannot_both_sign_the_other_as_still_open(ctx, monkeypatch, paused):
    """Both forms name the other's open status. Let one closing commit before the other's
    sign-off is timestamped. A design that holds both records can let the paused one finish
    first instead; whichever signs second must refuse the older digest."""
    capa_kind = CapaKind(ctx)
    nc = plan.ready_nc(ctx)
    plan.link_nc(ctx, nc)
    capa, nc = capa_kind.record(), fresh(nc)
    candidates = {
        "capa": (capa_services, capa, ctx.lead2),
        "nc": (services, nc, ctx.lead),
    }
    capa_facts = capa_services.closing_facts(capa)
    nc_facts = services.closing_facts(nc)
    assert {item["id"]: item["status"] for item in capa_facts["nonconformances"]}[nc.pk] == (
        nc.get_status_display()
    )
    assert {item["id"]: item["status"] for item in nc_facts["capa_decision"]["capas"]}[capa.pk] == (
        capa.get_status_display()
    )
    reads = {
        "capa": signing.facts_digest(capa_facts, ctx.lead2),
        "nc": signing.facts_digest(nc_facts, ctx.lead),
    }
    other = "nc" if paused == "capa" else "capa"
    about_to_sign = Event()
    other_finished = Event()
    real_sign = signoffs.sign

    def synchronized_sign(**kwargs):
        if kwargs["record_type"] == candidates[paused][0].SIGNED_RECORD:
            about_to_sign.set()
            # If the other operation is waiting for this closing's locks, let this one commit.
            other_finished.wait(timeout=3)
        return real_sign(**kwargs)

    def close(key):
        module, record, actor = candidates[key]
        return module.close(
            actor=actor,
            **{key: record},
            expected_revision=record.revision,
            password_hash=actor.password,
            shown_digest=reads[key],
            note="Checked the linked record.",
        )

    monkeypatch.setattr(signoffs, "sign", synchronized_sign)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(_on_connection, close, paused)
        assert about_to_sign.wait(timeout=10)
        second = pool.submit(_on_connection, close, other)
        try:
            second_result = second.result(timeout=20)
        finally:
            other_finished.set()
        results = [first.result(timeout=20), second_result]
    if all(not isinstance(result, ValidationError) for result in results):
        capa_row = capa_kind.closings()[0]
        [nc_row] = nc.closings.all()
        capa_signed = signoffs.signed(SignOff.objects.get(pk=capa_row.sign_off_id))["record"]
        nc_signed = signoffs.signed(SignOff.objects.get(pk=nc_row.sign_off_id))["record"]
        statuses = {
            "CAPA signed its linked NC as": next(
                item["status"] for item in capa_signed["nonconformances"] if item["id"] == nc.pk
            ),
            "NC signed its linked CAPA as": nc_signed["capa_decision"]["capas"][0]["status"],
        }
        pytest.fail(f"Both signed using the old previews: {statuses}")
    signed_records = [result for result in results if not isinstance(result, ValidationError)]
    assert len(signed_records) == 1, [
        (record.number, record.closed_at) for record in signed_records
    ]
    refusal = next(result for result in results if isinstance(result, ValidationError))
    assert (
        signing.SIGNED_CHANGED in refusal.messages or candidates[other][0].STALE in refusal.messages
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_supervisors_with_the_same_closing_number_sign_once(lis, kind):
    """Two browsers independently read closing 2 after a reopening; only the winner writes an
    event and a sign-off. The winner's note, timestamp and signer must agree in all three rows."""
    kind.close()
    kind.reopen()
    kind.to_closable()
    users = (kind.closer, kind.other)
    forms = []
    for user in users:
        viewer = Client()
        viewer.force_login(user)
        drawn = viewer.get(kind.url())
        assert drawn.context["facts"]["closing"]["number"] == 2
        forms.append((viewer, hidden(drawn), user))
    ready = Barrier(2)

    def submit(viewer, fields, user):
        ready.wait(timeout=10)
        return viewer.post(
            kind.url(),
            {
                **fields,
                "note": f"Reviewed by {user.username}.",
                "confirm_username": user.username,
                confirmation.PASSWORD_FIELD: PASSWORD,
            },
        )

    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(_on_connection, submit, *form) for form in forms]
        replies = [job.result(timeout=30) for job in jobs]
    assert sorted(response.status_code for response in replies) == [200, 302]
    winner = users[next(i for i, reply in enumerate(replies) if reply.status_code == 302)]
    assert [row.number for row in kind.closings()] == [1, 2]
    signatures = kind.closing_sign_offs()
    assert len(signatures) == 2
    so = signatures[-1]
    record = kind.record()
    assert (record.closed_by_id, so.signed_by_id) == (winner.pk, winner.pk)
    assert so.signed_at == record.closed_at
    assert signoffs.signed(so)["record"]["closing"] == {
        "number": 2,
        "note": f"Reviewed by {winner.username}.",
    }
    events = AuditEvent.objects.filter(action=kind.event, object_id=str(record.pk)).order_by(
        "after__closing"
    )
    assert [event.after["sign_off"] for event in events] == [sig.pk for sig in signatures]


def _queued_close(module, key, record, actor, change):
    """Hold the completed change uncommitted, start signing in another transaction, and release
    the writer after PostgreSQL reports the signing transaction waiting behind it."""
    earlier = record.revision
    digest = signing.facts_digest(module.closing_facts(record), actor)
    client_pid = Queue()

    def close():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            client_pid.put(cursor.fetchone()[0])
        return module.close(
            actor=actor,
            **{key: record},
            expected_revision=earlier,
            shown_digest=digest,
            password_hash=actor.password,
            note="Checked the current revision.",
        )

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            change()
            result = pool.submit(_on_connection, close)
            pid = client_pid.get(timeout=10)
            deadline = monotonic() + 10
            while True:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                assert not result.done() and monotonic() < deadline, "Close did not wait for change"
                sleep(0.01)
        return result.result(timeout=20)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["effectiveness", "link", "reopen"])
def test_close_waiting_for_an_edit_refuses_the_older_revision(lis, kind, change):
    module = capa_services if kind.key == "capa" else services
    if change == "reopen":
        kind.close()
    before = kind.record()
    count = len(kind.closings())

    def edit():
        if change == "effectiveness":
            return module.record_effectiveness(
                actor=kind.owner,
                **{kind.key: before},
                expected_revision=before.revision,
                result="effective",
                note="Repeated the checks on the next shift.",
            )
        if change == "reopen":
            return kind.reopen()
        if kind.key == "capa":
            return plan.link_nc(kind.w)
        return capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.",
            actor=kind.owner,
            nc=before,
            expected_revision=before.revision,
            capa=kind.w.capa,
        )

    refused = _queued_close(module, kind.key, before, kind.closer, edit)
    assert isinstance(refused, ValidationError) and refused.messages == [kind.stale]
    assert not kind.is_closed() and len(kind.closings()) == count


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transition", ["verify", "return", "grant-extension"])
def test_close_waiting_for_an_action_change_refuses_the_older_revision(ctx, transition):
    plan.to_implementing(ctx)
    if transition == "grant-extension":
        extension = verification_cases.ask(ctx)
    else:
        plan.finish(ctx)
    before = plan.cur(ctx)

    def edit():
        if transition == "grant-extension":
            return verification_cases.decide(ctx, extension)
        if transition == "verify":
            return plan.verify(ctx)
        return plan.verify(ctx, result="not_verified", note="The task needs another check.")

    refused = _queued_close(capa_services, "capa", before, ctx.lead2, edit)
    assert isinstance(refused, ValidationError) and refused.messages == [capa_services.STALE]
    assert not plan.cur(ctx).is_closed
    assert not AuditEvent.objects.filter(action="capa.closed", object_id=str(before.pk)).exists()


CLOSING_NOTE = "Reviewed the records from the afternoon shift."


def signing_data(response, password=PASSWORD):
    return {
        **PostedControls(response).values,
        "note": CLOSING_NOTE,
        "confirm_username": response.wsgi_request.user.username,
        confirmation.PASSWORD_FIELD: password,
    }


def ask_to_sign_again(client, record, drawn):
    """A genuine mismatch must return a current, unsigned form without consuming an attempt."""
    existing = record.closings()
    before = SignInEvent.objects.filter(kind="reauth_failed").count()
    refused = client.post(record.url(), signing_data(drawn, password="incorrect"))
    assert refused.status_code == 200
    assert refused.context["refused"] in (record.stale, signing.SIGNED_CHANGED)
    assert SignInEvent.objects.filter(kind="reauth_failed").count() == before
    fields = PostedControls(refused).values
    assert fields["note"] == CLOSING_NOTE
    assert not fields.get(confirmation.PASSWORD_FIELD)
    assert int(fields["expected_revision"]) == record.record().revision
    assert fields["shown_digest"] == record.digest(record.closer)
    assert record.closings() == existing
    return refused


@pytest.mark.parametrize("result", ["effective", "not_effective"])
def test_a_second_browser_rechecks_effectiveness_while_the_first_reads_the_closing(kind, result):
    signer = browser_for(kind.closer)
    owner = browser_for(kind.owner)
    drawn = signer.get(kind.url())
    route = "capa-effectiveness" if kind.key == "capa" else "effectiveness"
    address = reverse(f"nonconformance:{route}", args=[kind.pk])
    fields = PostedControls(owner.get(address)).values
    note = "Reviewed the second shift after the closing form opened."
    changed = owner.post(address, {**fields, "result": result, "note": note})
    assert changed.status_code == 302
    refused = ask_to_sign_again(signer, kind, drawn)
    assert note in page_of(refused)
    controls = PostedControls(refused).values
    if result == "not_effective":
        assert confirmation.PASSWORD_FIELD not in controls
        assert not kind.closings()
    else:
        assert signer.post(kind.url(), signing_data(refused)).status_code == 302
        [signed] = kind.closing_sign_offs()
        assert signoffs.signed(signed)["record"]["effectiveness"]["note"] == note


@pytest.mark.parametrize("change", ["none", "closed", "supervisor role ended"])
def test_timed_out_closing_restores_its_note_and_only_offers_signing_when_allowed(kind, change):
    actor = kind.closer
    actor.groups.add(Group.objects.get(name="technical"))
    signer = browser_for(actor)
    drawn = signer.get(kind.url())
    assert PostedControls(drawn).keep_names == ["note"]
    keep_page(signer, actor, drawn, {"note": CLOSING_NOTE})
    assert KeptDraft.objects.get(user=actor).values == {"note": CLOSING_NOTE}

    if change == "closed":
        other = browser_for(kind.other)
        assert other.post(kind.url(), signing_data(other.get(kind.url()))).status_code == 302
    if change == "supervisor role ended":
        actor.groups.remove(Group.objects.get(name="supervisor"))
        assert signer.get(kind.detail_url()).status_code == 200
    restored = signer.get(kind.url())
    assert restored.status_code == 200
    controls = PostedControls(restored).values
    assert controls["note"] == CLOSING_NOTE
    assert (confirmation.PASSWORD_FIELD in controls) == (change == "none")
    assert not controls.get(confirmation.PASSWORD_FIELD)
    assert int(controls["expected_revision"]) == int(hidden(drawn)["expected_revision"])
    if change == "closed":
        refused = ask_to_sign_again(signer, kind, restored)
        assert refused.context["unavailable"] and len(kind.closings()) == 1


def test_a_kept_note_of_unknown_revision_is_refused_before_checking_the_password(kind):
    signer = browser_for(kind.closer)
    keep_page(signer, kind.closer, signer.get(kind.url()), {"note": CLOSING_NOTE})
    # A draft from a writer which did not keep a revision (accounts.kept.prepare).
    KeptDraft.objects.filter(user=kind.closer).update(revision=None)
    restored = signer.get(kind.url())
    fields = PostedControls(restored).values
    assert fields["expected_revision"] == "0"
    assert fields["note"] == CLOSING_NOTE
    attempts = SignInEvent.objects.filter(kind="reauth_failed")
    before = attempts.count()
    refused = signer.post(kind.url(), {**fields, confirmation.PASSWORD_FIELD: "incorrect"})
    assert refused.status_code == 200 and not kind.closings()
    assert attempts.count() == before
    assert refused.context["refused"] == kind.stale


@pytest.mark.parametrize("surface", ["preview", "archive"])
def test_nc_file_size_as_signed_can_be_read_to_the_byte(ctx, plain_ticket, surface):
    case = NcKind(ctx, plain_ticket)
    evidence = file_cases.log_file("shift.txt", b"Reading: 4.6\n" * 97)
    [file] = file_cases.add(case.owner, case.record(), files=[evidence])
    signer = browser_for(case.closer)
    preview = signer.get(case.url())
    assert preview.context["facts"]["files"][0]["size"] == file.size == 1261
    if surface == "preview":
        block = page_of(preview).split("<legend>What you sign</legend>")[1].split("</fieldset>")[0]
    else:
        assert signer.post(case.url(), signing_data(preview)).status_code == 302
        [signed] = case.closing_sign_offs()
        assert signoffs.signed(signed)["record"]["files"][0]["size"] == file.size
        block = (
            page_of(signer.get(case.detail_url()))
            .split("<summary>What was signed</summary>")[1]
            .split("</details>")[0]
        )
    row = next(part for part in block.split("<li") if file.sha256 in part)
    assert file.original_name in row
    assert str(file.size) in row or f"{file.size:,}" in row, row


@pytest.mark.parametrize(
    "change",
    [
        "add file",
        "withdraw file",
        "link related NC",
        "unlink external record",
        "link CAPA",
        "unlink CAPA",
        "change owner",
    ],
)
def test_nc_edits_invalidate_the_signing_page(client, ctx, plain_ticket, change):
    case = NcKind(ctx, plain_ticket)
    if change == "withdraw file":
        [file] = file_cases.add(case.owner, case.record())
    if change == "unlink CAPA":
        attached = plan.link_nc(ctx, case.record())
    client.force_login(case.closer)
    drawn = client.get(case.url())
    record = case.record()
    work = {"actor": case.other, "nc": record, "expected_revision": record.revision}
    if change == "add file":
        file_cases.add(case.other, record)
    elif change == "withdraw file":
        file_cases.withdraw(case.other, file)
    elif change == "link related NC":
        services.add_relation(
            reason="Both incidents concern the same process.",
            **work,
            other=plan.make_nc(ctx),
            relation="related",
        )
    elif change == "unlink external record":
        services.unlink_record(**work, external_link=case.external, reason="Reviewed separately.")
    elif change == "link CAPA":
        capa_services.link_from_nonconformance(
            reason="The plan addresses this incident.", **work, capa=ctx.capa
        )
    elif change == "unlink CAPA":
        capa = plan.cur(ctx)
        capa_services.unlink_nonconformance(
            actor=case.other,
            capa=capa,
            expected_revision=capa.revision,
            link=attached,
            reason="This plan belongs to a different record.",
        )
    else:
        case.set_owner(case.closer)
    refused = ask_to_sign_again(client, case, drawn)
    assert refused.context["facts"] == case.facts()
    assert bool(refused.context["unavailable"]) == (change in {"change owner", "unlink CAPA"})


def test_an_action_reworked_after_preview_is_shown_in_its_final_state(client, ctx):
    case = CapaKind(ctx)
    client.force_login(case.closer)
    drawn = client.get(case.url())
    plan.status(ctx, CapaStatus.IMPLEMENTING)
    action = plan.add(ctx, description="Check a second batch.")
    removed = plan.add(ctx, description="A check no longer needed.")
    capa = plan.cur(ctx)
    capa_services.remove_action(
        actor=case.owner,
        capa=capa,
        expected_revision=capa.revision,
        action=removed,
        reason="Duplicated the other check.",
    )
    plan.submit(ctx)
    plan.approve(ctx)
    ctx.action = action
    request = verification_cases.ask(ctx)
    verification_cases.decide(ctx, request)
    plan.finish(ctx)
    plan.verify(ctx, result="not_verified", note="Repeat on the other instrument.")
    plan.finish(ctx, note="Completed the repeat check.")
    plan.verify(ctx, note="Compared both sets of results.")
    plan.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    plan.check(ctx)
    refused = ask_to_sign_again(client, case, drawn)
    assert client.post(case.url(), signing_data(refused)).status_code == 302
    [signed] = case.closing_sign_offs()
    items = {row["id"]: row for row in signoffs.signed(signed)["record"]["actions"]}
    assert items[action.pk]["verified"]["note"] == "Compared both sets of results."
    assert items[action.pk]["done"]["note"] == "Completed the repeat check."
    assert items[action.pk]["extended"]["times"] == 1
    assert items[removed.pk]["removed"]["reason"] == "Duplicated the other check."


def test_close_help_agrees_with_whether_a_related_nc_status_change_requires_a_reread(
    client, ctx, plain_ticket
):
    case = NcKind(ctx, plain_ticket)
    parent = case.record()
    related = plan.make_nc(ctx)
    services.add_relation(
        reason="Both incidents concern the same process.",
        actor=case.other,
        nc=parent,
        expected_revision=parent.revision,
        other=related,
        relation="related",
    )
    client.force_login(case.closer)
    preview = client.get(case.url())
    related.refresh_from_db()
    services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=case.other,
        nc=related,
        expected_revision=related.revision,
        status=Status.INVESTIGATING,
    )
    result = client.post(case.url(), signing_data(preview))
    help_path = Path(__file__).resolve().parents[1] / "docs/pages/nonconformance/close.json"
    help_text = json.loads(help_path.read_text())
    rules = next(section for section in help_text["sections"] if section["title"] == "Rules")
    mismatch = next(item for item in rules["items"] if item["label"] == signing.SIGNED_CHANGED)
    claims_refusal = (
        "title or status of a linked CAPA or related nonconformance" in mismatch["description"]
    )
    if result.status_code == 302:
        [signature] = case.closing_sign_offs()
        assert "status" not in signoffs.signed(signature)["record"]["related"][0]
        assert not claims_refusal, mismatch["description"]
    else:
        assert result.status_code == 200 and result.context["refused"] == signing.SIGNED_CHANGED
        assert not case.closings()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("edit", ["new check", "checker renamed"])
def test_signing_rereads_after_a_change_committed_during_password_confirmation(
    lis, kind, monkeypatch, edit
):
    from nonconformance.forms import CloseForm

    signer = browser_for(kind.closer)
    owner = browser_for(kind.owner)
    preview = signer.get(kind.url())
    route = "capa-effectiveness" if kind.key == "capa" else "effectiveness"
    address = reverse("nonconformance:" + route, args=[kind.pk])
    fields = PostedControls(owner.get(address)).values
    checked = CloseForm.check_signing
    changed_note = "Reviewed the new afternoon control."

    def update():
        if edit == "new check":
            assert (
                owner.post(
                    address, {**fields, "result": "effective", "note": changed_note}
                ).status_code
                == 302
            )
        else:
            checker = kind.record().effectiveness_checked_by
            checker.first_name = "Revised"
            checker.last_name = "Checker"
            checker.save(update_fields=["first_name", "last_name"])

    def confirm(form):
        assert checked(form) and form.proof
        with ThreadPoolExecutor(1) as workers:
            workers.submit(_on_connection, update).result(timeout=15)
        return True

    with monkeypatch.context() as patch:
        patch.setattr(CloseForm, "check_signing", confirm)
        refused = signer.post(kind.url(), signing_data(preview))
    assert refused.status_code == 200
    assert refused.context["refused"] == (
        kind.stale if edit == "new check" else signing.SIGNED_CHANGED
    )
    assert not kind.closings()
    assert PostedControls(refused).values["note"] == CLOSING_NOTE
    assert (changed_note if edit == "new check" else "Revised Checker") in page_of(refused)
    assert signer.post(kind.url(), signing_data(refused)).status_code == 302
    [actual] = kind.closing_sign_offs()
    facts = refused.context["facts"]
    assert signoffs.signed(actual)["record"] == {
        **facts,
        "closing": {**facts["closing"], "note": CLOSING_NOTE},
    }


def test_a_form_drawn_for_the_first_closing_cannot_save_after_a_second_closing(kind):
    signer = browser_for(kind.closer)
    other = browser_for(kind.other)
    drawn = signer.get(kind.url())
    assert other.post(kind.url(), signing_data(other.get(kind.url()))).status_code == 302
    kind.reopen()
    kind.to_closable()
    assert other.post(kind.url(), signing_data(other.get(kind.url()))).status_code == 302
    refused = ask_to_sign_again(signer, kind, drawn)
    assert refused.context["unavailable"]
    assert [row.number for row in kind.closings()] == [1, 2]


def test_a_closing_whose_audit_write_fails_can_be_retried_from_the_same_preview(
    client, kind, monkeypatch
):
    module = capa_services if kind.key == "capa" else services
    client.force_login(kind.closer)
    preview = client.get(kind.url())
    revision = kind.record().revision
    before = SignOff.objects.count()

    def unavailable(**kwargs):
        raise RuntimeError("Audit storage unavailable during this test.")

    with monkeypatch.context() as patch:
        patch.setattr(module, "record_event", unavailable)
        with pytest.raises(RuntimeError, match="Audit storage unavailable"):
            client.post(kind.url(), signing_data(preview))
    assert kind.record().revision == revision and not kind.is_closed()
    assert not kind.closings() and SignOff.objects.count() == before
    assert not AuditEvent.objects.filter(action=kind.event, object_id=str(kind.pk)).exists()

    assert client.post(kind.url(), signing_data(preview)).status_code == 302
    [first] = kind.closings()
    assert first.number == 1
    assert signoffs.intact(SignOff.objects.get(pk=first.sign_off_id))
    event = AuditEvent.objects.get(action=kind.event, object_id=str(kind.pk))
    assert event.after["sign_off"] == first.sign_off_id


def test_expired_submission_with_both_fields_filled_restores_only_the_note(kind):
    actor = kind.closer
    signer = browser_for(actor)
    fields = signing_data(signer.get(kind.url()))
    AccountSession.objects.filter(user=actor, ended_at__isnull=True).update(
        last_active_at=Now() - timedelta(minutes=31)
    )
    refused = signer.post(kind.url(), fields)
    assert refused.status_code == 302 and refused.url.startswith(reverse("account_login"))
    assert not kind.closings()
    assert KeptDraft.objects.get(user=actor).values == {"note": CLOSING_NOTE}
    signer.force_login(actor)
    restored = PostedControls(signer.get(kind.url())).values
    assert restored["note"] == CLOSING_NOTE and restored[confirmation.PASSWORD_FIELD] == ""
