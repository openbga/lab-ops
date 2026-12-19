"""Independent verification of the emergency-access fixes on synthetic records.

Adopted from the independent review's verification round (report
.local/review-history/emergency-access-verify.md, outside the repository). One case is a strict
xfail by decision: a refused start drawn again after its confirmation was accepted shows no
confirmation fields although the account gained an authenticator meanwhile, the documented limit of
accounts.confirmation (the next save asks for what the account has then).
"""

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from html import unescape
from io import StringIO

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections, transaction
from django.test import Client
from django.urls import reverse

from accounts import grant_ends
from accounts.models import CapabilityEnd, User
from audit_review import emergency as review
from audit_review.models import WorkspaceUse
from audit_review.sources import describe_filters
from core.models import AccessRecord, Announcement, AuditEvent
from desk import emergency, emergency_views, story
from desk.models import EmergencyAccess
from desk.tests import test_emergency_access as cases
from jobs import outbox
from jobs.models import Notice, NoticeStatus
from jobs.tests.test_review_outbox_follow_ups_verify import held_open
from links.services import add_link, remove_link
from request_forms.models import Audience, FieldKind, FieldValue
from request_forms.selectors import staff_values
from request_forms.services import correct_values, update_field
from request_forms.tests.conftest import PASSWORD, definition_of
from request_forms.tests.test_pages import raised
from tests import test_review_emergency_access as adopted
from tests.test_review_access_signoff import on_database_connection, waits_for_this_transaction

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
lis = cases.lis
patient_ticket = cases.patient_ticket
eligible = cases.eligible
reviewer = cases.reviewer
supervisor = cases.supervisor
emergency_demo_settings = adopted.emergency_demo_settings


def _change_answer(ticket, prior, actor, value):
    changed = correct_values(
        actor=actor,
        request=ticket,
        expected_definition=definition_of(ticket),
        expected={prior.key: prior.pk},
        values={prior.key: value},
        reason="",
        reason_code="typing",
    )
    assert changed == [prior.key]
    return FieldValue.objects.get(filled_form__request=ticket, key=prior.key, superseded_at=None)


@pytest.mark.parametrize(
    "kind",
    [
        FieldKind.CONFIRMATION,
        FieldKind.ITEMS,
        FieldKind.MULTIPLE_CHOICE,
        FieldKind.YES_NO,
        FieldKind.NUMBER,
    ],
)
def test_ticket_offer_start_and_answer_controls_follow_a_correction_back_from_empty(
    kind, pickup, catalog, eligible, capable, portal_user, client, lis
):
    """Use the input normalizer on create and correction, including a meaningful No and zero."""
    item = catalog.items.filter(is_active=True).first()
    entered, empty = {
        FieldKind.CONFIRMATION: (True, False),
        FieldKind.ITEMS: ({item.pk: 1}, {item.pk: 0}),
        FieldKind.MULTIPLE_CHOICE: (["Morning"], []),
        FieldKind.YES_NO: (False, None),
        FieldKind.NUMBER: (0, ""),
    }[kind]
    field = pickup.fields.create(
        key="handover",
        label="Synthetic handover",
        kind=kind,
        position=90,
        audience=Audience.CLIENT,
        holds_patient_information=True,
        catalog=catalog if kind == FieldKind.ITEMS else None,
        choices=["Morning", "Evening"] if kind == FieldKind.MULTIPLE_CHOICE else [],
    )
    ticket = raised(portal_user, pickup, {"count": 1, field.key: entered})
    row = FieldValue.objects.get(filled_form__request=ticket, field=field)
    client.force_login(eligible)
    url = cases.start_url(ticket)
    ticket_url = reverse("desk:request-detail", args=[ticket.pk])

    def assert_offer(expected):
        details = client.get(ticket_url)
        form = client.get(url)
        assert details.status_code == form.status_code == 200
        assert (url in details.content.decode()) == expected
        assert (b'name="explanation"' in form.content) == expected

    assert_offer(True)
    empty_row = _change_answer(ticket, row, capable, empty)
    assert empty_row.value is None
    assert not any(entry.label == field.label for entry in staff_values(ticket, eligible).rows)
    link, _ = add_link(
        actor=capable,
        request_id=ticket.pk,
        system=lis,
        record_type="patient",
        identifier="Example handover reference",
    )
    assert_offer(True)
    ticket.refresh_from_db()
    remove_link(
        actor=capable,
        attachment_id=link.pk,
        expected_revision=ticket.revision,
        reason_code="entered_in_error",
        note="Synthetic duplicate.",
    )
    assert_offer(False)
    refused = client.post(url, adopted.START_FIELDS)
    assert refused.status_code == 200 and b"Nothing to reveal" in refused.content
    assert not EmergencyAccess.objects.exists()
    assert not Notice.objects.filter(topic=emergency.TOPIC).exists()

    restored = _change_answer(ticket, empty_row, capable, entered)
    assert_offer(True)
    assert client.post(url, adopted.START_FIELDS).status_code == 302
    assert [entry.reveal_id for entry in staff_values(ticket, eligible).rows if entry.patient] == [
        restored.pk
    ]
    assert client.post(reverse("request_details:reveal", args=[row.pk])).status_code == 404
    assert client.post(reverse("request_details:reveal", args=[restored.pk])).status_code == 200


def test_current_cleared_answer_is_not_recorded_as_a_reveal(
    eligible, capable, patient_ticket, client
):
    ticket, prior, link = patient_ticket
    cleared = _change_answer(ticket, prior, capable, "")
    assert cleared.value is None and link.removed_at is None
    use = cases.started(eligible, ticket)
    assert all(entry.reveal_id != cleared.pk for entry in staff_values(ticket, eligible).rows)
    client.force_login(eligible)
    response = client.post(reverse("request_details:reveal", args=[cleared.pk]))
    assert (
        response.status_code,
        review.reveals(use),
        AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).count(),
    ) == (404, [], 0)


@pytest.mark.parametrize("register", ["empty", "one-active", "all-statuses"])
@pytest.mark.parametrize("status", [None, "", "in_force", "waiting", "reviewed", "obsolete"])
def test_register_rows_empty_state_and_workspace_record_agree(
    register, status, eligible, reviewer, patient_ticket, client
):
    ticket = patient_ticket[0]
    by_status = {}
    if register != "empty":
        by_status["in_force"] = cases.started(eligible, ticket)
    if register == "all-statuses":
        by_status["waiting"] = cases.ended_use(eligible, ticket)
        completed = cases.ended_use(eligible, ticket, minutes_ago=180)
        review.record_review(actor=reviewer, use_id=completed.pk, **adopted.REVIEW_FIELDS)
        by_status["reviewed"] = completed
    client.force_login(reviewer)
    params = {} if status is None else {"status": status}
    response = client.get(reverse("access_review:emergency"), params)
    assert response.status_code == 200
    visible = sorted(
        (use.pk for key, use in by_status.items() if not status or key == status), reverse=True
    )
    assert [use.pk for use in response.context["page_obj"]] == visible
    html = response.content.decode()
    assert ('aria-label="Uses of emergency access"' in html) == bool(visible)
    for use in by_status.values():
        href = reverse("access_review:emergency-use", args=[use.pk])
        assert (f'href="{href}"' in html) == (use.pk in visible)
    recorded = WorkspaceUse.objects.get(request_ref=response["X-Request-ID"])
    assert (recorded.source, recorded.kind, recorded.rows, recorded.account_id) == (
        "emergency",
        "viewed",
        len(visible),
        reviewer.pk,
    )
    if status == "obsolete":
        assert 'data-kind="error"' in html
        assert recorded.filters.get("invalid")
        assert "A filter was not accepted" in describe_filters(recorded, {}, {}, {})
    else:
        filters = {"page": "1"}
        if status:
            filters["emergency_status"] = status
        assert recorded.filters == filters
        if not visible:
            expected = "No use has this status" if by_status else "No emergency access used yet"
            assert f'<p class="vr-empty-title">{expected}</p>' in html


def test_next_page_excludes_a_start_begun_after_the_first_page(
    client, eligible, reviewer, patient_ticket
):
    ticket = patient_ticket[0]
    for age in range(51):
        cases.ended_use(eligible, ticket, minutes_ago=120 + age)
    client.force_login(reviewer)
    url = reverse("access_review:emergency")
    first = client.get(url)
    assert first.status_code == 200 and first.context["total"] == 51
    ids = [u.pk for u in first.context["page_obj"]]
    boundary = max(ids)
    assert f"upto={boundary}" in first.content.decode()
    extra = cases.started(eligible, ticket)
    later = client.get(url, {"page": "2", "upto": boundary})
    assert later.status_code == 200 and later.context["total"] == 51
    last = [u.pk for u in later.context["page_obj"]]
    assert len(last) == 1 and last[0] not in ids and extra.pk not in last
    assert client.get(url).context["page_obj"][0].pk == extra.pk


def test_historical_reveal_label_follows_only_its_field_across_correction_and_retirement(
    eligible, reviewer, make_user, capable, patient_ticket, client
):
    ticket, answer, link = patient_ticket
    use = cases.started(eligible, ticket)
    client.force_login(eligible)
    for address in cases.reveal_urls(answer, link):
        assert client.post(address).status_code == 200
    _change_answer(ticket, answer, capable, "Synthetic replacement")
    new_label = "Retired example reference"
    update_field(
        actor=make_user("verify_form_owner", "admin"),
        field_id=answer.field_id,
        expected_revision=answer.field.revision,
        label=new_label,
        is_active=False,
        reason="Retire the old reference.",
    )
    client.force_login(reviewer)
    response = client.get(reverse("access_review:emergency-use", args=[use.pk]))
    assert response.status_code == 200
    assert [label for _, label in response.context["reveals"]] == [
        f"Patient-marked answer: {new_label}",
        f"Person-level key: {link.link.get_record_type_display()}",
    ]
    assert all(
        text.encode() not in response.content
        for text in (answer.value, "Synthetic replacement", link.link.identifier)
    )


@pytest.mark.parametrize("actor_type", ["anonymous", "unsaved", "none"])
def test_a_start_without_a_persisted_actor_refuses_even_invalid_input(actor_type, patient_ticket):
    actor = {
        "anonymous": AnonymousUser(),
        "unsaved": User(username="unsaved_operator"),
        "none": None,
    }[actor_type]
    with pytest.raises(PermissionDenied):
        emergency.start(actor=actor, ticket_id=patient_ticket[0].pk, reason="", explanation="")
    assert not EmergencyAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="emergency_access.started").exists()


def test_standalone_grants_with_only_the_emergency_demo_holder(make_user):
    admin = make_user("demo_admin", "admin")
    holder = make_user("demo_client_services", "client_services")
    with transaction.atomic():
        story.grant_capability()
        story.grant_capability()
    assert emergency.is_eligible(holder)
    granted = AuditEvent.objects.get(action="account.capability_granted")
    assert (granted.object_id, granted.actor_id, granted.after) == (
        str(holder.pk),
        admin.pk,
        {"capability": "use_emergency_access"},
    )


def test_announcement_checks_every_demo_account_at_expiry_and_after_restoration(
    emergency_demo_settings,
):
    from core.management.commands.seed_demo import held_reach, seeded_reach

    call_command("seed_demo", stdout=StringIO())
    staff = {"demo_supervisor", "demo_account_manager", "demo_client_services", "demo_technical"}
    portal = {"demo_client", "demo_client_water"}
    holder = User.objects.get(username="demo_client_services")
    permission = holder.user_permissions.get(codename="use_emergency_access")
    CapabilityEnd.objects.create(
        user=holder,
        permission=permission,
        ends_at=grant_ends.end_of(grant_ends.database_today() - timedelta(days=1)),
    )

    def compare_all(expired):
        for account in User.objects.filter(username__in=staff | portal | {"demo_admin"}):
            if account.username == "demo_admin":
                assert not emergency.is_eligible(account)
                continue
            expected = seeded_reach(account.username)
            if account.username in portal:
                assert "emergency access" not in expected
            else:
                assert expected["emergency access"] == (account.pk == holder.pk)
            if expired and account.pk == holder.pk:
                expected["emergency access"] = False
            assert held_reach(account) == expected

    compare_all(expired=True)
    with pytest.raises(CommandError, match="demo_client_services"):
        call_command("seed_demo", announce_accounts=True, stdout=StringIO())
    assert not Announcement.objects.exists()
    holder.user_permissions.remove(permission)
    holder.user_permissions.add(permission)
    assert not CapabilityEnd.objects.filter(user=holder, permission=permission).exists()
    compare_all(expired=False)
    call_command("seed_demo", announce_accounts=True, stdout=StringIO())
    published = Announcement.objects.get(title="Demo accounts")
    # Adapted (coordinator): the notice now writes each username in bold, as **name**:.
    lines = {
        line.split(":", 1)[0].strip("*"): line
        for line in published.body.splitlines()
        if line.startswith("**demo_")
    }
    assert set(lines) == staff | portal
    assert {name for name, line in lines.items() if "emergency access" in line} == {holder.username}


@pytest.mark.xfail(
    strict=True,
    reason="Documented limit (accounts.confirmation): a form drawn again once its confirmation "
    "was accepted asks for nothing; the next save asks for what the account has then.",
)
@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
def test_refused_post_keeps_typed_reason_and_draws_current_confirmation_controls(
    client, eligible, patient_ticket, monkeypatch
):
    """The password succeeded. A missing reason alone caused the form to be redrawn."""
    from threading import Event

    from tests.test_review_reveal_and_notices_confirm2 import factor_form

    address = cases.start_url(patient_ticket[0])
    client.force_login(eligible)
    writer = Client()
    route = "mfa_activate_totp"
    enrollment = factor_form(writer, eligible, route)
    ready, finished = Event(), Event()
    original_draw = emergency_views._draw

    def before_redraw(request, pk, form):
        if request.method == "POST":
            assert form.has_error("reason") and form.confirmed_now
            ready.set()
            assert finished.wait(12)
        return original_draw(request, pk, form)

    monkeypatch.setattr(emergency_views, "_draw", before_redraw)
    note = "Synthetic handover on the evening shift."

    def submit():
        try:
            return client.post(
                address, {"reason": "", "explanation": note, "confirm_password": PASSWORD}
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(submit)
        try:
            assert ready.wait(12)
            enrolled = writer.post(reverse(route), enrollment)
            assert enrolled.status_code == 302 and enrolled.url == reverse(
                "mfa_view_recovery_codes"
            )
        finally:
            finished.set()
        redrawn = pending.result(timeout=15)
    assert redrawn.status_code == 200 and note.encode() in redrawn.content
    assert redrawn.context["form"].has_error("reason")
    assert not EmergencyAccess.objects.exists()
    next_reading = client.get(address)
    assert b'name="confirm_code"' in next_reading.content
    assert b'name="confirm_code"' in redrawn.content


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("request_atomic", [False, True], ids=["default", "request-transaction"])
def test_refused_post_reads_the_ticket_and_offer_again_after_another_browser_starts(
    client, eligible, patient_ticket, monkeypatch, request_atomic
):
    from threading import Event

    address = cases.start_url(patient_ticket[0])
    second = Client()
    for session in (client, second):
        session.force_login(eligible)
        assert b'name="explanation"' in session.get(address).content
    pending_redraw, started = Event(), Event()
    original_draw = emergency_views._draw

    def before_redraw(request, pk, form):
        if request.method == "POST":
            pending_redraw.set()
            assert started.wait(10)
        return original_draw(request, pk, form)

    monkeypatch.setitem(connection.settings_dict, "ATOMIC_REQUESTS", request_atomic)
    monkeypatch.setattr(emergency_views, "_draw", before_redraw)

    def submit():
        try:
            return client.post(address, {"explanation": "Synthetic overlap."})
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(submit)
        try:
            assert pending_redraw.wait(10)
            saved = second.post(address, adopted.START_FIELDS)
            assert saved.status_code == 302
        finally:
            started.set()
        redrawn = pending.result(timeout=12)
    use = EmergencyAccess.objects.get()
    assert redrawn.status_code == 200 and redrawn.context["use"] == use
    assert redrawn.context["form"] is None and b'name="explanation"' not in redrawn.content
    assert use.explanation == adopted.START_FIELDS["explanation"]


@pytest.fixture
def pending_notice(eligible, patient_ticket, settings, monkeypatch):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

    def record(recipient):
        # Keep the initial notice pending so the test controls its first delivery attempt.
        with monkeypatch.context() as patch:
            patch.setattr(outbox, "send_after_commit", lambda ids: None)
            use = cases.started(eligible, patient_ticket[0])
        return use, Notice.objects.get(topic=emergency.TOPIC, recipient=recipient)

    return record


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "changed", ["supervisor-role", "direct-review", "group-review", "last-staff-role"]
)
def test_notice_defers_without_waiting_for_a_role_or_review_grant_being_changed(
    changed, make_user, pending_notice, mailoutbox, monkeypatch
):
    recipient = make_user(
        "verify_recipient", "supervisor" if changed == "supervisor-role" else "technical"
    )
    role = recipient.groups.get()
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="review_audit_records"
    )
    if changed == "group-review":
        role.permissions.add(permission)
    elif changed != "supervisor-role":
        recipient.user_permissions.add(permission)
    _, notice = pending_notice(recipient)

    def change():
        if changed == "group-review":
            role.permissions.remove(permission)
        elif changed == "direct-review":
            recipient.user_permissions.remove(permission)
        else:
            recipient.groups.remove(role)

    # A blocking read would hit the statement deadline before the outbox's ordinary lock wait.
    monkeypatch.setattr(outbox, "LOCK_WAIT", "5s")
    with held_open(change), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout = '1s'")
        assert outbox.attempt(notice.pk) == "busy"
    notice.refresh_from_db()
    assert notice.attempts == 0 and notice.status == NoticeStatus.WAITING and not mailoutbox
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    assert not mailoutbox


@pytest.mark.django_db(transaction=True)
def test_delivery_holds_existing_group_grant_and_retry_uses_supervisor_destination(
    supervisor, pending_notice, mailoutbox
):
    from urllib.parse import unquote

    role = supervisor.groups.get()
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="review_audit_records"
    )
    role.permissions.add(permission)
    use, notice = pending_notice(supervisor)
    with held_open(lambda: role.permissions.remove(permission)):
        assert outbox.attempt(notice.pk) == "busy"
    assert not mailoutbox
    notice.refresh_from_db()
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "sent"
    assert len(mailoutbox) == 1 and mailoutbox[0].to == [supervisor.email]
    body = unquote(mailoutbox[0].body)
    assert reverse("desk:request-access", args=[use.ticket_id]) in body
    assert reverse("access_review:emergency-use", args=[use.pk]) not in body


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("assignment", ["direct", "group", "role"])
def test_change_started_after_notice_preparation_waits_for_the_senders_transaction(
    supervisor, pending_notice, assignment
):
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="review_audit_records"
    )
    role = supervisor.groups.get()
    if assignment == "group":
        role.permissions.add(permission)
    elif assignment == "direct":
        supervisor.user_permissions.add(permission)
    _, notice = pending_notice(supervisor)

    def remove_assignment():
        if assignment == "direct":
            supervisor.user_permissions.remove(permission)
        elif assignment == "group":
            role.permissions.remove(permission)
        else:
            supervisor.groups.remove(role)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            assert outbox.attempt(notice.pk) == "sent"
            pid = Future()
            removing = pool.submit(on_database_connection, pid, remove_assignment)
            assert waits_for_this_transaction(pid.result(timeout=5), removing)
        removing.result(timeout=10)


@pytest.mark.django_db(transaction=True)
def test_notice_uses_only_a_reviewer_destination_whose_group_grant_it_holds(
    supervisor, make_user, pending_notice, monkeypatch
):
    """A supervisor is an addressee throughout. Check the decision about which page to link."""
    from urllib.parse import unquote

    from tests.test_review_access_report_verify import group_save

    owner = make_user("verify_group_owner", is_superuser=True, is_staff=True)
    administrator = Client()
    administrator.force_login(owner)
    group = Group.objects.create(name="Synthetic review rotation")
    supervisor.groups.add(group)
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="review_audit_records"
    )
    use, notice = pending_notice(supervisor)
    original = emergency._hold_recipient
    with ThreadPoolExecutor(max_workers=1) as pool:

        def save_group(*permissions):
            pid = Future()
            pending = pool.submit(
                on_database_connection,
                pid,
                lambda: group_save(administrator, group, group.name, *permissions),
            )
            return pending, waits_for_this_transaction(pid.result(timeout=5), pending)

        additions = []

        def grant_during_preparation(recipient_id):
            reading = original(recipient_id)
            additions.append(save_group(permission))
            return reading

        monkeypatch.setattr(emergency, "_hold_recipient", grant_during_preparation)
        with transaction.atomic():
            prepared = emergency.prepare_emergency_notice(notice)
            assert prepared.to == supervisor.email
            destination = unquote(prepared.body)
            if reverse("access_review:emergency-use", args=[use.pk]) in destination:
                assert not additions[0][1]
                removal, waited = save_group()
                if not waited:
                    assert not group.permissions.filter(pk=permission.pk).exists()
                assert waited, (
                    "The group save completed while its review link was still being prepared"
                )
            else:
                assert reverse("desk:request-access", args=[use.ticket_id]) in destination
                removal = None
        additions[0][0].result(timeout=10)
        if removal is not None:
            removal.result(timeout=10)


@pytest.mark.parametrize("route,disabled", [("field-create", False), ("field-edit", True)])
def test_field_setup_names_emergency_readers_on_new_and_already_used_fields(
    route, disabled, make_user, patient_ticket, client
):
    field = patient_ticket[1].field
    client.force_login(make_user("example_template_owner", "admin"))
    target = field.pk if disabled else field.template_id
    response = client.get(reverse(f"request_forms:{route}", args=[target]))
    assert response.status_code == 200
    control = response.context["form"].fields["holds_patient_information"]
    assert control.disabled is disabled
    assert "emergency access" in control.help_text.lower()
    assert control.help_text in unescape(response.content.decode())
    reference = [
        item["description"]
        for section in response.context["page_documentation"]["sections"]
        for item in section["items"]
        if item["label"] == control.label
    ]
    assert len(reference) == 1 and "emergency access" in reference[0].lower()


def test_correction_note_readership_tracks_the_grant_during_the_same_use(
    patient_ticket, eligible, capable, client
):
    ticket, answer, _ = patient_ticket
    note = "Verified with the synthetic sending clinic."
    replacement = "Updated synthetic value"
    adopted._scope_correct_patient(capable, ticket, answer, replacement, note)
    use = cases.started(eligible, ticket)
    permission = eligible.user_permissions.get(codename="use_emergency_access")
    client.force_login(eligible)
    url = reverse("request_details:edit", args=[ticket.number])
    for granted in (True, False, True):
        if granted:
            eligible.user_permissions.add(permission)
        else:
            eligible.user_permissions.remove(permission)
        response = client.get(url)
        assert response.status_code == 200
        assert (note.encode() in response.content) == granted
        for private in (answer.value, replacement, 'name="field-patient"', 'name="patient_note"'):
            assert private.encode() not in response.content
    assert list(EmergencyAccess.objects.values_list("pk", flat=True)) == [use.pk]


@pytest.mark.parametrize("assignment", ["direct", "last-day", "group", "ended-and-group"])
def test_deactivation_keeps_emergency_grant_sources_but_no_ticket_information(
    assignment, patient_ticket, eligible, make_user
):
    from accounts import deactivation

    ticket, answer, attachment = patient_ticket
    permission = eligible.user_permissions.get(codename="use_emergency_access")
    label = "Can use emergency access"
    expected = []
    if assignment in ("group", "ended-and-group"):
        rotation = Group.objects.create(name="Example evening staff")
        eligible.groups.add(rotation)
        rotation.permissions.add(permission)
        expected.append({"text": label, "note": "Through the group “Example evening staff”"})
    if assignment == "group":
        eligible.user_permissions.remove(permission)
    elif assignment in ("last-day", "ended-and-group"):
        today = grant_ends.database_today()
        last = today if assignment == "last-day" else today - timedelta(days=1)
        CapabilityEnd.objects.create(
            user=eligible, permission=permission, ends_at=grant_ends.end_of(last)
        )
        direct = (
            {"text": label, "note": f"Directly, last day {last}"}
            if assignment == "last-day"
            else {
                "text": f"{label} (ended)",
                "note": f"Directly, ended after {last}, gives nothing",
            }
        )
        expected.insert(0, direct)
    else:
        expected.append({"text": label, "note": "Directly"})

    before_start = deactivation.holdings(eligible.pk)
    assert before_start["capabilities"] == expected
    use = cases.started(eligible, ticket)
    owner = make_user("example_owner", is_superuser=True, is_staff=True)
    record = deactivation.deactivate(
        actor=owner,
        account_id=eligible.pk,
        reason="Synthetic staff departure.",
        drawn=deactivation.fingerprint(before_start),
    )
    assert record.held == before_start and record.deactivated_by_id == owner.pk
    assert record.held["capabilities"] == expected
    for private in (ticket.number, answer.value, attachment.link.identifier, use.explanation):
        assert private not in str(record.held)
    eligible.user_permissions.remove(permission)
    if assignment in ("group", "ended-and-group"):
        rotation.permissions.remove(permission)
    record.refresh_from_db()
    assert record.held["capabilities"] == expected


def test_deactivation_ends_session_and_stops_both_reveals_during_a_use(
    patient_ticket, eligible, client
):
    from accounts.models import AccountSession, Deactivation
    from links.services import reveal_person_key
    from request_forms.services import reveal_value

    ticket, answer, attachment = patient_ticket
    client.force_login(eligible)
    use = cases.started(eligible, ticket)
    addresses = cases.reveal_urls(answer, attachment)
    for address in addresses:
        assert client.post(address).status_code == 200
    assert len(review.reveals(use)) == 2
    reads = AccessRecord.objects.filter(account=eligible, ticket_id=ticket.pk)
    assert reads.count() == 2
    current = User.objects.get(pk=eligible.pk)
    current.is_active = False
    current.save(update_fields=["is_active"])
    assert Deactivation.objects.filter(user=eligible).count() == 1
    ended = AccountSession.objects.get(user=eligible)
    assert ended.ending == AccountSession.Ending.DEACTIVATED and ended.ended_at is not None

    # Both the existing browser and callers holding the old active instance lose access.
    for address in addresses:
        response = client.post(address)
        assert response.status_code == 302 and "login" in response.url
    with pytest.raises(PermissionDenied):
        reveal_value(actor=eligible, value_id=answer.pk)
    with pytest.raises(PermissionDenied):
        reveal_person_key(actor=eligible, attachment_id=attachment.pk)
    assert len(review.reveals(use)) == reads.count() == 2
    assert not emergency.is_eligible(current)

    current.is_active = True
    current.save(update_fields=["is_active"])
    client.force_login(current)
    for address in addresses:
        assert client.post(address).status_code == 200
    assert len(review.reveals(use)) == reads.count() == 4


def test_review_preserves_the_identities_of_deactivated_starter_and_reviewer(
    patient_ticket, eligible, reviewer, make_user, client
):
    ticket = patient_ticket[0]
    past = cases.ended_use(eligible, ticket)
    original_username = eligible.username
    eligible.username = "former_example_operator"
    eligible.is_active = False
    eligible.save(update_fields=["is_active", "username"])
    reviewer.first_name = "Synthetic Reviewer"
    reviewer.save(update_fields=["first_name"])
    reviewer_username = reviewer.username
    recorded = review.record_review(actor=reviewer, use_id=past.pk, **adopted.REVIEW_FIELDS)
    reviewer.first_name = "Changed later"
    reviewer.username = "former_example_reviewer"
    reviewer.is_active = False
    reviewer.save(update_fields=["first_name", "username", "is_active"])

    observer = make_user("example_audit_reader", "technical")
    cases.grant(observer, "review_audit_records")
    client.force_login(observer)
    response = client.get(reverse("access_review:emergency-use", args=[past.pk]))
    assert response.status_code == 200
    for original in (original_username, reviewer_username, "Synthetic Reviewer", recorded.note):
        assert original.encode() in response.content
    for changed in (eligible.username, reviewer.username, reviewer.first_name):
        assert changed.encode() not in response.content
    assert response.context["use"].user_id == eligible.pk
    assert response.context["review"].reviewed_by_id == reviewer.pk


@pytest.mark.django_db(transaction=True)
def test_deactivation_then_emergency_migrations_in_both_directions_preserve_earlier_data(
    patient_ticket, capable
):
    from django.db.migrations.executor import MigrationExecutor

    from accounts.deactivation import holdings
    from accounts.models import Deactivation
    from desk.models import ServiceRequest

    ticket, answer, _ = patient_ticket
    user_id = capable.pk
    patient = capable.user_permissions.get(codename="view_patient_information")
    permission = Permission.objects.filter(
        content_type__app_label="accounts",
        content_type__model="user",
        codename="use_emergency_access",
    )
    held = holdings(user_id)
    before = "0011_grant_ends"
    record_step = "0012_deactivation"
    access_step = "0013_emergency_access_capability"

    def migrate_to(step):
        call_command("migrate", "accounts", step, verbosity=0, interactive=False)
        applied = MigrationExecutor(connection).loader.applied_migrations
        assert (("accounts", record_step) in applied) == (step != before)
        assert (("accounts", access_step) in applied) == (step == access_step)
        assert ("accounts_deactivation" in connection.introspection.table_names()) == (
            step != before
        )
        assert permission.exists() == (step == access_step)
        # Ask only for the original fields. This schema predates the duplicate ticket link.
        assert (
            ServiceRequest.objects.values_list("number", flat=True).get(pk=ticket.pk)
            == ticket.number
        )
        assert FieldValue.objects.values_list("value", flat=True).get(pk=answer.pk) == answer.value
        # The user table at 0011 predates machine accounts. Query just the grant.
        assert User.objects.filter(pk=user_id, user_permissions=patient).exists()

    try:
        migrate_to(before)
        migrate_to(record_step)
        assert not Deactivation.objects.exists()
        # A record made by the pre-emergency version persists across the capability migration.
        # Write through the schema that existed before the capability. Today's
        # User.save reads machine and region metadata introduced later.
        apps = MigrationExecutor(connection).loader.project_state([("accounts", record_step)]).apps
        with transaction.atomic():
            assert (
                apps.get_model("accounts", "User")
                .objects.filter(pk=user_id)
                .update(is_active=False)
                == 1
            )
            apps.get_model("accounts", "Deactivation").objects.create(user_id=user_id, held=held)
        snapshot = Deactivation.objects.values().get(user_id=user_id)
        migrate_to(access_step)
        grant = permission.get()
        assert not grant.user_set.exists() and not grant.group_set.exists()
        group = Group.objects.create(name="Synthetic migration rotation")
        group.permissions.add(grant, patient)
        capable.user_permissions.add(grant)
        with transaction.atomic():
            CapabilityEnd.objects.create(
                user=capable,
                permission=grant,
                ends_at=grant_ends.end_of(grant_ends.database_today()),
            )
        migrate_to(record_step)
        assert Deactivation.objects.values().get(user_id=user_id) == snapshot
        assert not CapabilityEnd.objects.filter(permission_id=grant.pk).exists()
        assert list(group.permissions.all()) == [patient]
        migrate_to(before)
        migrate_to(record_step)
        migrate_to(access_step)
        assert not Deactivation.objects.exists()
        assert not permission.get().group_set.exists() and not permission.get().user_set.exists()
    finally:
        call_command("migrate", verbosity=0, interactive=False)


@pytest.mark.django_db(transaction=True)
def test_start_accepts_a_ticket_that_continuously_holds_hidden_information(
    portal_user, pickup, capable, eligible, lis
):
    """An answer alone, then an answer and a link, then a link alone are all eligible."""
    from links.models import LinkAttachment

    ticket = raised(portal_user, pickup, {"count": 1, "patient": cases.PATIENT_SENTINEL})
    answer = FieldValue.objects.get(filled_form__request=ticket, key="patient")
    assert emergency.has_hidden_patient_information(ticket)

    def change_ticket():
        attachment, _ = add_link(
            actor=capable,
            request_id=ticket.pk,
            system=lis,
            record_type="patient",
            identifier="Example evening reference",
        )
        _change_answer(ticket, answer, capable, "")
        return attachment.pk

    tables = (LinkAttachment._meta.db_table, FieldValue._meta.db_table)
    with ThreadPoolExecutor(max_workers=1) as pool:
        changes = []

        def after_first_read(execute, sql, params, many, execution_info):
            result = execute(sql, params, many, execution_info)
            if not changes and sql.startswith("SELECT") and any(table in sql for table in tables):
                pid = Future()
                change = pool.submit(on_database_connection, pid, change_ticket)
                changes.append(change)
                # A single reading, or a lock keeping the changes until after the start, also works.
                waits_for_this_transaction(pid.result(timeout=5), change)
            return result

        with connection.execute_wrapper(after_first_read):
            try:
                use = cases.started(eligible, ticket)
            except ValidationError as refusal:
                use = refusal
        assert len(changes) == 1
        assert LinkAttachment.objects.filter(
            pk=changes[0].result(timeout=10), removed_at=None
        ).exists()
    assert emergency.has_hidden_patient_information(ticket)
    assert (
        FieldValue.objects.get(
            filled_form__request=ticket, key=answer.key, superseded_at=None
        ).value
        is None
    )
    assert isinstance(use, EmergencyAccess), str(use)
    assert EmergencyAccess.objects.get(ticket=ticket, user=eligible) == use
