"""Synthetic regressions for the second set of emergency-access fixes.

Adopted from the independent review's confirmation round (report
.local/review-history/emergency-access-confirm.md, outside the repository). One expectation is
adapted: a start refused at its final confirmation check is drawn asking for what the account has
then (accounts.confirmation), not what the form asked for when it was sent.
"""

import re
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from urllib.parse import unquote, urlsplit

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection, transaction
from django.test import Client
from django.urls import reverse

from accounts import grant_ends
from accounts.models import CapabilityEnd, User
from audit_review import emergency as review
from core.models import AccessKind, AccessRecord, AuditEvent
from desk import emergency, story
from desk.forms import EmergencyAccessForm
from desk.models import EmergencyAccess
from desk.tests import test_emergency_access as cases
from jobs import locks, outbox
from jobs.models import NoticeStatus
from links.models import LinkAttachment
from links.services import remove_link
from request_forms.models import Audience, FieldKind, FieldValue
from request_forms.tests.conftest import PASSWORD
from request_forms.tests.test_pages import raised
from tests import test_review_emergency_access_verify as verified
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction
from tests.test_review_emergency_access import START_FIELDS

pytestmark = pytest.mark.django_db
make_user = cases.make_user
catalog = cases.catalog
group = cases.group
logistics = cases.logistics
pickup_category = cases.pickup_category
pickup = cases.pickup
clinic = cases.clinic
portal_user = cases.portal_user
capable = cases.capable
eligible = cases.eligible
patient_ticket = cases.patient_ticket
lis = cases.lis
supervisor = cases.supervisor
pending_notice = verified.pending_notice


def ticket_offers(http, ticket):
    url = cases.start_url(ticket)
    detail = http.get(reverse("desk:request-detail", args=[ticket.pk]))
    form = http.get(url)
    assert detail.status_code == form.status_code == 200
    offers = re.findall(
        r'<a\b[^>]*href="([^"]+)"[^>]*>Use emergency access</a>', detail.content.decode()
    )
    return (
        any(urlsplit(link).path == url for link in offers),
        b'name="explanation"' in form.content,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["fill-then-remove-link", "replace-answer"])
def test_ticket_offer_start_form_and_save_agree_during_answer_corrections(
    change, eligible, capable, patient_ticket, make_user, client, monkeypatch
):
    ticket, answer, link = patient_ticket

    def remove():
        remove_link(actor=capable, attachment_id=link.pk, reason_code="entered_in_error")

    if change == "fill-then-remove-link":
        answer = verified._change_answer(ticket, answer, capable, "")
    else:
        remove()
    client.force_login(eligible)
    assert ticket_offers(client, ticket) == (True, True)

    def edit():
        replacement = verified._change_answer(ticket, answer, capable, "Updated example")
        if change == "fill-then-remove-link":
            remove()
        return replacement.pk

    tables = (LinkAttachment._meta.db_table, FieldValue._meta.db_table)
    with ThreadPoolExecutor(max_workers=1) as pool:
        writes = []

        def during_read(execute, sql, params, many, execution_info):
            result = execute(sql, params, many, execution_info)
            if not writes and sql.startswith("SELECT") and any(table in sql for table in tables):
                pid = Future()
                write = pool.submit(on_database_connection, pid, edit)
                writes.append(write)
                waits_for_this_transaction(pid.result(timeout=5), write)
            return result

        check = emergency.has_hidden_patient_information

        def read_while_editing(current_ticket):
            with connection.execute_wrapper(during_read):
                return check(current_ticket)

        with monkeypatch.context() as patch:
            patch.setattr(emergency, "has_hidden_patient_information", read_while_editing)
            saved = client.post(cases.start_url(ticket), START_FIELDS)
        assert len(writes) == 1
        replacement_id = writes[0].result(timeout=15)
    assert saved.status_code == 302
    assert EmergencyAccess.objects.get(user=eligible).ticket_id == ticket.pk
    assert FieldValue.objects.get(pk=replacement_id).superseded_at is None
    link.refresh_from_db()
    assert link.removed_at is not None
    assert ticket_offers(client, ticket) == (False, False)
    second = make_user("confirm_shift_colleague", "technical")
    cases.grant(second, "use_emergency_access")
    colleague = Client()
    colleague.force_login(second)
    assert ticket_offers(colleague, ticket) == (True, True)


@pytest.mark.parametrize("reader", ["usual-capability", "emergency-use"])
def test_drawn_reveal_actions_after_clear_and_replacement_leave_no_disclosure(
    reader, capable, eligible, patient_ticket, make_user, client
):
    ticket, old, link = patient_ticket
    use = cases.started(eligible, ticket) if reader == "emergency-use" else None
    actor = eligible if use else capable
    client.force_login(actor)
    url, key_url = cases.reveal_urls(old, link)
    drawn = client.get(reverse("desk:request-detail", args=[ticket.pk]))
    assert drawn.status_code == 200 and f'action="{url}"' in drawn.content.decode()
    assert f'action="{key_url}"' in drawn.content.decode()

    editor = make_user("confirm_form_editor", "technical")
    cases.grant(editor, "view_patient_information")
    editor_http = Client()
    editor_http.force_login(editor)
    edit_url = reverse("request_details:edit", args=[ticket.number])
    form = editor_http.get(edit_url).context["form"]
    fields = {f.name: f.value() or "" for f in form.hidden_fields()}
    fields.update({"field-patient": "Revised synthetic value", "reason_code": "typing"})
    assert editor_http.post(edit_url, fields).status_code == 302
    replaced = FieldValue.objects.get(filled_form__request=ticket, key=old.key, superseded_at=None)
    new_url = reverse("request_details:reveal", args=[replaced.pk])
    assert (
        f'action="{new_url}"'
        in client.get(reverse("desk:request-detail", args=[ticket.pk])).content.decode()
    )
    # Blanking the masked input on the edit page keeps it. Clear through the correction service.
    cleared = verified._change_answer(ticket, replaced, editor, "")
    history = client.get(edit_url)
    assert history.status_code == 200 and len(history.context["earlier"]) == 2
    for prior in (old, replaced):
        address = reverse("request_details:reveal", args=[prior.pk])
        assert (
            address not in history.content.decode() and prior.value not in history.content.decode()
        )
    for row in (old, replaced, cleared):
        refused = client.post(reverse("request_details:reveal", args=[row.pk]))
        assert refused.status_code == 404
        assert not AccessRecord.objects.filter(request_ref=refused["X-Request-ID"]).exists()
    assert not AuditEvent.objects.filter(action="request_form.value_revealed").exists()

    response = client.post(key_url)
    assert response.status_code == 200 and link.link.identifier in response.content.decode()
    event = AuditEvent.objects.get(action="external_link.person_revealed", actor=actor)
    assert event.after["attachment"] == link.pk
    assert event.after.get("emergency") == (use.pk if use else None)
    assert AccessRecord.objects.get(request_ref=response["X-Request-ID"]).account_id == actor.pk
    if use:
        assert [label for _, label in review.reveals(use)] == [
            f"Person-level key: {link.link.get_record_type_display()}"
        ]


@pytest.mark.parametrize("reader", ["usual-capability", "emergency-use"])
def test_no_and_zero_reveal_their_displayed_values_and_an_unticked_confirmation_records_nothing(
    reader, eligible, capable, portal_user, pickup, client
):
    for position, (key, kind) in enumerate(
        [
            ("verified", FieldKind.CONFIRMATION),
            ("called", FieldKind.YES_NO),
            ("remaining", FieldKind.NUMBER),
        ],
        start=90,
    ):
        pickup.fields.create(
            key=key,
            label=key.title(),
            position=position,
            kind=kind,
            holds_patient_information=True,
            audience=Audience.CLIENT,
        )
    ticket = raised(
        portal_user, pickup, {"count": 1, "verified": True, "called": False, "remaining": 0}
    )
    rows = {row.key: row for row in FieldValue.objects.filter(filled_form__request=ticket)}
    unticked = verified._change_answer(ticket, rows["verified"], capable, False)
    use = cases.started(eligible, ticket) if reader == "emergency-use" else None
    actor = eligible if use else capable
    client.force_login(actor)
    for key, displayed in (("called", "No"), ("remaining", "0")):
        response = client.post(reverse("request_details:reveal", args=[rows[key].pk]))
        assert response.status_code == 200 and response.context["lines"] == [displayed]
        assert f">{displayed}</span>" in response.content.decode()
        assert (
            AccessRecord.objects.get(request_ref=response["X-Request-ID"]).kind
            == AccessKind.PATIENT_ANSWER
        )
    assert client.post(reverse("request_details:reveal", args=[unticked.pk])).status_code == 404
    assert AccessRecord.objects.filter(account=actor, kind=AccessKind.PATIENT_ANSWER).count() == 2
    events = AuditEvent.objects.filter(action="request_form.value_revealed", actor=actor)
    assert sorted(
        (event.after["value_id"], event.after.get("emergency")) for event in events
    ) == sorted((rows[key].pk, use.pk if use else None) for key in ("called", "remaining"))


@pytest.fixture
def review_permission():
    return Permission.objects.get(
        codename="review_audit_records",
        content_type__app_label="accounts",
        content_type__model="user",
    )


def assert_destination(body, use, reviewer):
    destinations = (
        reverse("access_review:emergency-use", args=[use.pk]),
        reverse("desk:request-access", args=[use.ticket_id]),
    )
    assert tuple(path in unquote(body) for path in destinations) == (reviewer, not reviewer)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["given", "removed"])
def test_direct_grant_changed_during_preparation_counts_only_if_held(
    change, supervisor, pending_notice, review_permission, monkeypatch, mailoutbox
):
    if change == "removed":
        supervisor.user_permissions.add(review_permission)
    use, notice = pending_notice(supervisor)
    original = locks.share_lock
    operations = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def decide(model, pks, **options):
            if model is not User.user_permissions.through:
                return original(model, pks, **options)
            candidates = list(pks)
            assert bool(candidates) == (change == "removed")
            pid = Future()
            update = (
                supervisor.user_permissions.add
                if change == "given"
                else supervisor.user_permissions.remove
            )
            operation = pool.submit(on_database_connection, pid, lambda: update(review_permission))
            waited = waits_for_this_transaction(pid.result(timeout=5), operation)
            operations.append((operation, waited))
            return original(model, candidates, **options)

        with monkeypatch.context() as patch:
            patch.setattr(locks, "share_lock", decide)
            assert outbox.attempt(notice.pk) == "sent"
        assert len(operations) == 1
        operation, waited = operations[0]
        operation.result(timeout=15)
    assert supervisor.user_permissions.filter(pk=review_permission.pk).exists() == (
        change == "given"
    )
    assert len(mailoutbox) == 1
    assert_destination(mailoutbox[0].body, use, reviewer=(change == "removed" and waited))


def test_ended_direct_review_grant_and_independent_group_membership_route_the_notice(
    supervisor, review_permission, pending_notice
):
    rotation = Group.objects.create(name="Synthetic reference reviewers")
    rotation.permissions.add(review_permission)
    supervisor.groups.add(rotation)
    supervisor.user_permissions.add(review_permission)
    CapabilityEnd.objects.create(
        user=supervisor,
        permission=review_permission,
        ends_at=grant_ends.end_of(grant_ends.database_today() - timedelta(days=1)),
    )
    use, notice = pending_notice(supervisor)
    assert_destination(emergency.prepare_emergency_notice(notice).body, use, reviewer=True)
    supervisor.groups.remove(rotation)
    assert_destination(emergency.prepare_emergency_notice(notice).body, use, reviewer=False)
    assert supervisor.user_permissions.filter(pk=review_permission.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_sender_holds_nonrole_membership_until_delivery(
    supervisor, pending_notice, review_permission, monkeypatch, mailoutbox
):
    rotation = Group.objects.create(name="Example review team")
    rotation.permissions.add(review_permission)
    supervisor.groups.add(rotation)
    use, notice = pending_notice(supervisor)
    original = locks.hold_group_names
    writers = []
    with ThreadPoolExecutor(max_workers=1) as pool:

        def leave_after_read(user_id, **options):
            names = original(user_id, **options)
            assert rotation.name in names
            pid = Future()
            writer = pool.submit(
                on_database_connection, pid, lambda: supervisor.groups.remove(rotation)
            )
            writers.append(writer)
            assert waits_for_this_transaction(pid.result(timeout=5), writer)
            return names

        with monkeypatch.context() as patch:
            patch.setattr(locks, "hold_group_names", leave_after_read)
            assert outbox.attempt(notice.pk) == "sent"
        assert len(writers) == 1
        writers[0].result(timeout=15)
    assert len(mailoutbox) == 1
    assert_destination(mailoutbox[0].body, use, reviewer=True)
    assert not supervisor.groups.filter(pk=rotation.pk).exists()
    with transaction.atomic():
        assert_destination(emergency.prepare_emergency_notice(notice).body, use, reviewer=False)


@pytest.mark.django_db(transaction=True)
def test_busy_group_membership_defers_and_releases_the_account_needed_by_the_writer(
    supervisor, pending_notice, review_permission, monkeypatch, mailoutbox
):
    from threading import Event

    rotation = Group.objects.create(name="Example review shift")
    supervisor.groups.add(rotation)
    rotation.permissions.add(review_permission)
    use, notice = pending_notice(supervisor)
    removed, continue_edit = Event(), Event()

    def edit():
        with transaction.atomic():
            supervisor.groups.remove(rotation)
            removed.set()
            assert continue_edit.wait(12)
            # The sender's conflict must also have released its earlier account lock.
            current = User.objects.select_for_update(nowait=True).get(pk=supervisor.pk)
            current.first_name = "Synthetic recipient"
            current.save(update_fields=["first_name"])

    monkeypatch.setattr(outbox, "LOCK_WAIT", "5s")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(on_database_connection, Future(), edit)
        try:
            assert removed.wait(10)
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '1s'")
                assert outbox.attempt(notice.pk) == "busy"
                continue_edit.set()
                pending.result(timeout=10)
        finally:
            continue_edit.set()
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.WAITING and notice.attempts == 0
    assert not mailoutbox
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "sent"
    assert len(mailoutbox) == 1
    assert_destination(mailoutbox[0].body, use, reviewer=False)


@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("enroll", ["after-acceptance", "before-final-factor-check"])
def test_refused_start_shows_the_documented_confirmation_fields_and_rechecks_next_save(
    enroll, eligible, patient_ticket, client, monkeypatch
):
    from desk import emergency_views
    from tests.test_review_reveal_and_notices_confirm2 import factor_form

    address = cases.start_url(patient_ticket[0])
    client.force_login(eligible)
    other = Client()
    activate = "mfa_activate_totp"
    data = factor_form(other, eligible, activate)
    original_draw = emergency_views._draw
    original_confirm = EmergencyAccessForm._confirm
    initial = client.get(address)
    password, code = b'name="confirm_password"', b'name="confirm_code"'
    assert password in initial.content and code not in initial.content

    def enroll_in_other_browser():
        answer = other.post(reverse(activate), data)
        assert answer.status_code == 302 and answer.url == reverse("mfa_view_recovery_codes")

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:

        def enroll_now():
            pool.submit(on_database_connection, Future(), enroll_in_other_browser).result(
                timeout=15
            )

        if enroll == "after-acceptance":

            def before_redraw(request, pk, form):
                assert form.confirmed_now and form.has_error("reason")
                enroll_now()
                return original_draw(request, pk, form)

            patch.setattr(emergency_views, "_draw", before_redraw)
        else:

            def before_check(form):
                assert form.confirm_with == (True, False)
                enroll_now()
                return original_confirm(form)

            patch.setattr(EmergencyAccessForm, "_confirm", before_check)
        submitted = {**START_FIELDS, "confirm_password": PASSWORD}
        if enroll == "after-acceptance":
            submitted["reason"] = ""
        refused = client.post(address, submitted)

    assert refused.status_code == 200
    assert not EmergencyAccess.objects.exists()
    assert START_FIELDS["explanation"].encode() in refused.content
    retry = client.post(address, {**START_FIELDS, "confirm_password": PASSWORD})
    assert retry.status_code == 200 and retry.context["form"].has_error("confirm_code")
    assert code in retry.content and not EmergencyAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="emergency_access.started").exists()
    # Accepted, then refused for its own field: no confirmation fields. Refused at the final
    # check, which reads the account again: it asks for what the account has then (adopted: the
    # reviewer's expectation followed a sentence corrected after the confirmation round).
    expected = (False, False) if enroll == "after-acceptance" else (True, True)
    assert (password in refused.content, code in refused.content) == expected


# Only these three demo accounts participate in the grant steps, as recipients or audit actor.
SEED_SUBSETS = [
    (),
    ("admin",),
    ("supervisor",),
    ("client_services",),
    ("admin", "supervisor"),
    ("admin", "client_services"),
    ("supervisor", "client_services"),
    ("admin", "supervisor", "client_services"),
]


def seed_accounts(make_user, roles):
    return {role: make_user(f"demo_{role}", role) for role in roles}


def assert_seed_grants(accounts, day, *, expected=None):
    if expected is None:
        expected = set()
        if "supervisor" in accounts:
            expected.update(
                (accounts["supervisor"].pk, cap)
                for cap in (story.CAPABILITY, story.REVIEW_CAPABILITY)
            )
        if "client_services" in accounts:
            expected.add((accounts["client_services"].pk, story.EMERGENCY_CAPABILITY))
    grants = User.objects.filter(
        pk__in=[u.pk for u in accounts.values()], user_permissions__isnull=False
    )
    assert set(grants.values_list("pk", "user_permissions__codename")) == expected
    # Adapted (controlled documents): the grants of the accounts given, as the query above; the
    # demonstration also gives demo_technical the approval capabilities (documents.seed).
    events = AuditEvent.objects.filter(
        action="account.capability_granted",
        object_id__in=[str(u.pk) for u in accounts.values()],
    )
    assert Counter((int(e.object_id), e.after["capability"]) for e in events) == Counter(expected)
    assert all(e.actor_id == accounts["admin"].pk for e in events)
    ends = CapabilityEnd.objects.filter(permission__codename=story.CAPABILITY)
    end_events = AuditEvent.objects.filter(action="account.capability_end_set")
    if "supervisor" in accounts:
        assert ends.get().user_id == accounts["supervisor"].pk
        assert ends.get().ends_at == grant_ends.end_of(day + timedelta(days=story.CAPABILITY_DAYS))
        event = end_events.get()
        assert (event.actor_id, event.object_id) == (
            accounts["admin"].pk,
            str(accounts["supervisor"].pk),
        )
    else:
        assert not ends.exists() and not end_events.exists()


@pytest.mark.parametrize("roles", SEED_SUBSETS, ids=lambda roles: "-".join(roles) or "empty")
def test_grant_steps_in_the_seed_transaction_cover_each_subset_and_allow_retry(roles, make_user):
    accounts = seed_accounts(make_user, roles)
    day = grant_ends.database_today()

    def seed():
        with transaction.atomic():
            story.grant_capability(day)
            story.end_capability(day)

    if accounts and "admin" not in accounts:
        # With no actor a refusal is acceptable, provided no unattributed grant survives it.
        try:
            seed()
        except User.DoesNotExist:
            pass
        assert not User.objects.filter(
            user_permissions__codename__in=[
                story.CAPABILITY,
                story.REVIEW_CAPABILITY,
                story.EMERGENCY_CAPABILITY,
            ]
        ).exists()
        assert not AuditEvent.objects.filter(action="account.capability_granted").exists()
        accounts.update(seed_accounts(make_user, ["admin"]))
    seed()
    seed()
    assert_seed_grants(accounts, day)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("roles", SEED_SUBSETS, ids=lambda roles: "-".join(roles) or "empty")
def test_standalone_grant_step_keeps_each_written_permission_with_its_audit_event(roles, make_user):
    """Observe real commits when the grant helper is run by itself, including on refusal."""
    accounts = seed_accounts(make_user, roles)
    day = grant_ends.database_today()
    assert not connection.in_atomic_block
    try:
        story.grant_capability(day)
    except RuntimeError, User.DoesNotExist:
        # Compare the durable facts independently of whether the helper refused the call.
        writes = User.user_permissions.through.objects.filter(
            user_id__in=[u.pk for u in accounts.values()]
        )
        recorded = AuditEvent.objects.filter(action="account.capability_granted")
        assert Counter(writes.values_list("user_id", "permission__codename")) == Counter(
            (int(event.object_id), event.after["capability"]) for event in recorded
        )
    else:
        assert_seed_grants(accounts, day)


def test_hidden_information_on_a_second_ticket_does_not_offer_a_start_on_an_empty_ticket(
    eligible, capable, patient_ticket, portal_user, pickup, client
):
    populated, _, _ = patient_ticket
    cleared_ticket = raised(portal_user, pickup, {"count": 1, "patient": "Older example"})
    prior = FieldValue.objects.get(filled_form__request=cleared_ticket, key="patient")
    verified._change_answer(cleared_ticket, prior, capable, "")
    client.force_login(eligible)
    assert ticket_offers(client, populated) == (True, True)
    assert ticket_offers(client, cleared_ticket) == (False, False)
    refused = client.post(cases.start_url(cleared_ticket), START_FIELDS)
    assert refused.status_code == 200 and b"Nothing to reveal" in refused.content
    assert not EmergencyAccess.objects.exists()
    assert client.post(cases.start_url(populated), START_FIELDS).status_code == 302
    assert EmergencyAccess.objects.get(user=eligible).ticket_id == populated.pk


@pytest.mark.parametrize("roles", SEED_SUBSETS, ids=lambda roles: "-".join(roles) or "empty")
def test_standalone_end_date_step_only_dates_an_existing_supervisor_grant(roles, make_user):
    accounts = seed_accounts(make_user, roles)
    day = grant_ends.database_today()
    story.end_capability(day)
    assert not CapabilityEnd.objects.exists()
    if "supervisor" in accounts:
        holder = accounts["supervisor"]
        cases.grant(holder, story.CAPABILITY)
        if "admin" not in accounts:
            # A missing audit actor cannot leave an end behind. Supply it and retry.
            try:
                story.end_capability(day)
            except User.DoesNotExist:
                pass
            assert not CapabilityEnd.objects.exists()
            assert not AuditEvent.objects.filter(action="account.capability_end_set").exists()
            accounts.update(seed_accounts(make_user, ["admin"]))
        story.end_capability(day)
        story.end_capability(day + timedelta(days=1))
        end = CapabilityEnd.objects.get()
        event = AuditEvent.objects.get(action="account.capability_end_set")
        assert end.user_id == holder.pk and end.permission.codename == story.CAPABILITY
        assert end.ends_at == grant_ends.end_of(day + timedelta(days=story.CAPABILITY_DAYS))
        assert (event.actor_id, event.object_id) == (accounts["admin"].pk, str(holder.pk))
    else:
        assert not AuditEvent.objects.filter(action="account.capability_end_set").exists()
