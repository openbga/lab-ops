"""Independent regression checks for a documented restricted-ticket opening on synthetic data."""

import csv
import io
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import quote

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse

from accounts.roles import ROLES
from audit_review import emergency as review
from audit_review.models import Source, WorkspaceUse
from audit_review.tests.test_people import counts
from core.models import AccessKind, AccessRecord, AuditEvent
from desk import emergency, notifications, services
from desk.models import EmergencyAccess, EmergencyKind, SavedView, ServiceRequest
from desk.tests import test_emergency_restricted as sample
from jobs.actor import system_account
from jobs.models import Notice, NoticeStatus
from links.tests.conftest import PATIENT_KEY
from request_forms.forms import CorrectionForm
from request_forms.selectors import staff_values
from request_forms.tests.conftest import PASSWORD
from teams.models import Team, TeamMembership

pytestmark = pytest.mark.django_db

make_user = sample.make_user
catalog = sample.catalog
group = sample.group
logistics = sample.logistics
pickup_category = sample.pickup_category
pickup = sample.pickup
clinic = sample.clinic
portal_user = sample.portal_user
capable = sample.capable
lis = sample.lis
restricted = sample.restricted
eligible = sample.eligible
reviewer = sample.reviewer
supervisor = sample.supervisor


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("holds_grant", [False, True], ids=["ordinary", "eligible"])
def test_role_decides_what_find_and_the_start_surface_offer(
    client, make_user, restricted, role, holds_grant
):
    ticket, _, _ = restricted
    account = make_user("review_role", role)
    if holds_grant:
        sample.grant(account, "use_emergency_access")
    client.force_login(account)
    ordinary_read = role in {"admin", "supervisor"}
    response = sample.find(client, str(ticket.pk))
    if ordinary_read:
        assert response.status_code == 302 and response.url == sample.detail_url(ticket)
    else:
        assert response.status_code == 200
        offered = response.context["restricted"]
        assert (offered.pk if offered else None) == (ticket.pk if holds_grant else None)
    start_url = sample.open_url(ticket)
    expected = 200 if holds_grant else (403 if ordinary_read else 404)
    response = client.get(start_url)
    assert response.status_code == expected
    if expected == 200:
        assert response.context["readable"] == ordinary_read
        assert (response.context["form"] is None) == ordinary_read
    header = client.head(start_url)
    assert header.status_code == expected and header.content == b""
    assert client.post(start_url, {"explanation": "", "reason": ""}).status_code == expected
    assert not EmergencyAccess.objects.exists()


def test_jobs_portal_roleless_and_inactive_accounts_do_not_qualify(make_user, portal_user):
    inactive = make_user("review_inactive", "technical", is_active=False)
    for account in (system_account(), portal_user, make_user("review_roleless"), inactive):
        sample.grant(account, "use_emergency_access")
        assert not emergency.is_eligible(account)
        # Adapted (coordinator): eligibility is decided inside the subquery when it runs (round 1
        # finding on a query built before a grant changes), so it may exist and yield nothing.
        ids = emergency.opened_ticket_ids(account)
        assert ids is None or not ids.exists()


@pytest.mark.confirmation
@pytest.mark.parametrize(
    "change", ["joined team", "category unrestricted", "started in other browser"]
)
def test_redundant_start_is_settled_before_password_verification(
    client, eligible, restricted, logistics, change
):
    from allauth.account.adapter import get_adapter

    ticket, _, _ = restricted
    url = sample.open_url(ticket)
    client.force_login(eligible)
    form = client.get(url).context["form"]
    assert "confirm_password" in form.fields
    data = {"reason": "other", "explanation": sample.EXPLANATION, "confirm_password": PASSWORD}
    other_use = change == "started in other browser"
    if other_use:
        second = Client()
        second.force_login(eligible)
        assert second.post(url, data).status_code == 302
    elif change == "joined team":
        TeamMembership.objects.create(team=logistics, user=eligible)
    else:
        ticket.category.is_restricted = False
        ticket.category.save(update_fields=["is_restricted"])

    adapter = type(get_adapter())
    with patch.object(
        adapter, "reauthenticate", autospec=True, side_effect=adapter.reauthenticate
    ) as check:
        response = client.post(url, data)
    if other_use:
        assert response.status_code == 302 and response.url == sample.detail_url(ticket)
    else:
        assert response.status_code == 200 and response.context["readable"]
    assert EmergencyAccess.objects.count() == int(other_use)
    assert check.call_count == 0


def test_find_notice_followed_after_eligibility_changes(client, eligible, restricted):
    ticket, _, _ = restricted
    client.force_login(eligible)
    offer = sample.find(client, ticket.number)
    assert offer.context["restricted"] == ticket
    sample.revoke(eligible, "use_emergency_access")
    assert client.get(sample.open_url(ticket)).status_code == 404
    assert not EmergencyAccess.objects.exists()


@pytest.mark.confirmation
def test_forbidden_start_does_not_call_the_password_verifier(client, eligible, restricted):
    from allauth.account.adapter import get_adapter

    ticket, _, _ = restricted
    client.force_login(eligible)
    assert client.get(sample.open_url(ticket)).context["form"].confirming
    sample.revoke(eligible, "use_emergency_access")
    with patch.object(type(get_adapter()), "reauthenticate", autospec=True) as check:
        response = client.post(
            sample.open_url(ticket),
            {"reason": "other", "explanation": sample.EXPLANATION, "confirm_password": PASSWORD},
        )
    assert response.status_code == 404
    assert check.call_count == 0


def test_correction_surface_final_scope_requires_ordinary_ticket_access(eligible, restricted):
    """Compare the correction form's render-time selector with the read-only embedded panel."""
    ticket, answer, _ = restricted
    sample.opened(eligible, ticket)
    # Adapted (coordinator): the ticket page's panel asks for the opened reading explicitly.
    assert not staff_values(ticket, eligible, opened=True).can_edit
    assert staff_values(ticket, eligible) is None
    form = CorrectionForm(answer.filled_form, user=eligible)
    assert staff_values(ticket, eligible, defn=form.definition, current=form.current) is None


def test_two_browsers_and_ticket_team_changes_use_the_current_reading(
    client, eligible, restricted, supervisor
):
    ticket, _, _ = restricted
    other = Client()
    other.force_login(supervisor)
    client.force_login(eligible)
    use = sample.opened(eligible, ticket)
    url = sample.detail_url(ticket)
    assert client.get(url).context["read_only"]
    assert not other.get(url).context["read_only"]
    new_team = Team.objects.create(slug="receiving", name="Receiving")
    TeamMembership.objects.create(team=new_team, user=eligible)
    ticket.refresh_from_db()
    services.assign(
        actor=supervisor,
        request=ticket,
        expected_revision=ticket.revision,
        team=new_team,
        reason="Synthetic routing change.",
    )
    assert not client.get(url).context["read_only"]
    assert list(
        AccessRecord.objects.filter(account=eligible, kind=AccessKind.TICKET)
        .order_by("pk")
        .values_list("emergency_use_id", flat=True)
    ) == [use.pk, None]
    assert list(
        AccessRecord.objects.filter(account=supervisor, kind=AccessKind.TICKET).values_list(
            "emergency_use_id", flat=True
        )
    ) == [None]


def test_marked_and_ordinary_reads_flow_into_export_counts_and_workspace_use(
    client, eligible, restricted, supervisor, reviewer, logistics
):
    ticket, answer, link = restricted
    attachment = sample.with_file(supervisor, ticket)
    sample.grant(eligible, "view_patient_information")
    use = sample.opened(eligible, ticket)
    client.force_login(eligible)
    url = sample.detail_url(ticket)
    assert client.head(url).status_code == 200
    assert not AccessRecord.objects.filter(account=eligible).exists()
    assert client.get(url).status_code == 200
    assert client.get(reverse("attachments:download", args=[attachment.pk])).content == sample.PDF
    for name, pk in (
        ("request_details:reveal", answer.pk),
        ("link_records:attachment-reveal", link.pk),
    ):
        assert client.post(reverse(name, args=[pk])).status_code == 200
    TeamMembership.objects.create(team=logistics, user=eligible)
    assert client.get(url).status_code == 200
    records = AccessRecord.objects.filter(account=eligible).order_by("pk")
    assert list(records.values_list("kind", "emergency_use_id")) == [
        (AccessKind.TICKET, use.pk),
        (AccessKind.FILE, use.pk),
        (AccessKind.PATIENT_ANSWER, use.pk),
        (AccessKind.PERSON_KEY, use.pk),
        (AccessKind.TICKET, None),
    ]
    client.force_login(reviewer)
    report_filter = {"person": eligible.pk}
    listing = client.get(reverse("audit_review:access"), report_filter)
    assert listing.status_code == 200 and listing.content.count(use.number.encode()) == 4
    export = client.get(reverse("audit_review:access-export"), report_filter)
    rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
    marker = f"Laboratory staff, emergency access {use.number}"
    assert [r["Capacity"] for r in rows] == ["Laboratory staff", *([marker] * 4)]
    assert all(r["Ticket"] == ticket.number for r in rows)
    total = counts(client.get(reverse("audit_review:people")), eligible)
    assert [total[key] for key in ("tickets", "downloads", "shown")] == [2, 1, 2]
    use_page = client.get(reverse("access_review:emergency-use", args=[use.pk]))
    assert use_page.status_code == 200 and len(use_page.context["reveals"]) == 4
    visit = WorkspaceUse.objects.get(account=reviewer, source=Source.EMERGENCY)
    assert visit.filters == {"emergency_use": str(use.pk)} and visit.rows == 4


def test_opened_review_filters_the_person_ticket_and_use(eligible, restricted, reviewer):
    ticket, _, _ = restricted
    use = sample.opened(eligible, ticket)
    visits = AccessRecord.objects
    for who, ticket_id, marker in (
        (eligible.pk, ticket.pk, use.pk),
        (reviewer.pk, ticket.pk, use.pk),
        (eligible.pk, ticket.pk + 1000, use.pk),
        (eligible.pk, ticket.pk, None),
    ):
        visits.create(
            account_id=who,
            capacity="laboratory",
            ticket_id=ticket_id,
            kind=AccessKind.TICKET,
            emergency_use_id=marker,
        )
    expected = visits.get(account=eligible, ticket_id=ticket.pk, emergency_use_id=use.pk)
    assert review.opened(use) == [(expected.occurred_at, "Opened the ticket")]


def test_queue_counts_saved_view_followups_and_identifier_search_keep_ordinary_scope(
    client, eligible, restricted, portal_user, pickup
):
    ticket, _, _ = restricted
    child = sample.raised(portal_user, pickup, {"count": 2}, subject="Synthetic follow-up")
    ServiceRequest.objects.filter(pk=child.pk).update(follow_up_of=ticket)
    saved = SavedView.objects.create(owner=eligible, name="All pickups", filters={"view": "all"})
    sample.grant(eligible, "view_patient_information")
    client.force_login(eligible)

    def dashboard_counts():
        response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        return [row["count"] for row in response.context["queues"]]

    before = dashboard_counts()
    sample.opened(eligible, ticket)
    assert dashboard_counts() == before
    listing = client.get(reverse("desk:request-list"), {"saved": saved.pk})
    assert listing.status_code == 200
    assert ticket.number.encode() not in listing.content
    assert child.number.encode() not in client.get(sample.detail_url(ticket)).content
    assert client.get(sample.detail_url(child)).status_code == 404
    assert not list(sample.find(client, PATIENT_KEY).context["results"])
    assert (
        client.post(reverse("link_records:person-search"), {"key": PATIENT_KEY}).context["results"]
        == []
    )
    assert not notifications._staff_can_read(eligible, ticket)


def test_notice_snapshot_routing_delivery_text_and_jobs_label(
    client, eligible, restricted, supervisor, reviewer, make_user
):
    ticket, _, _ = restricted
    eligible.first_name, eligible.last_name = "Avery", "Review"
    eligible.save(update_fields=["first_name", "last_name"])
    sample.grant(eligible, "review_audit_records")
    use = sample.opened(eligible, ticket)
    eligible.first_name = "Renamed"
    eligible.save(update_fields=["first_name"])
    use.refresh_from_db()
    assert (use.user_name, use.user_username, use.user_roles) == (
        "Avery Review",
        eligible.username,
        "Client services",
    )
    assert use.ends_at - use.started_at == timedelta(hours=1)
    event = AuditEvent.objects.get(action="emergency_access.started")
    assert event.after == {
        "ticket": ticket.pk,
        "kind": "restricted_ticket",
        "reason": "other",
        "started_at": use.started_at.isoformat(),
        "ends_at": use.ends_at.isoformat(),
    }
    notices = Notice.objects.filter(topic=emergency.TOPIC, object_id=use.pk)
    assert not notices.filter(recipient=eligible).exists()
    for recipient, path in (
        (reviewer, reverse("access_review:emergency-use", args=[use.pk])),
        (supervisor, reverse("desk:request-access", args=[ticket.pk])),
    ):
        notice = notices.get(recipient=recipient)
        assert notice.data == {"use": use.pk} and notice.reference == ticket.number
        assert notice.events == ["emergency_ticket"]
        prepared = emergency.prepare_emergency_notice(notice)
        assert quote(path, safe="") in prepared.body
        assert notifications.PHRASES["emergency_ticket"] in prepared.body
        for private in (
            use.user_name,
            use.user_username,
            use.explanation,
            sample.SUBJECT,
            sample.PATIENT_SENTINEL,
        ):
            assert private not in prepared.body + prepared.subject
    sample.revoke(reviewer, "review_audit_records")
    assert emergency.prepare_emergency_notice(notices.get(recipient=reviewer)) is None
    notices.update(status=NoticeStatus.FAILED, attempts=1, last_error="Synthetic mail failure.")
    client.force_login(make_user("review_jobs", "admin"))
    response = client.get(reverse("jobs:overview"))
    assert response.status_code == 200 and ticket.number.encode() in response.content
    assert b"Emergency access used to open a restricted ticket" in response.content


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("second_kind", EmergencyKind.values)
def test_simultaneous_starts_keep_one_use_per_kind(eligible, restricted, second_kind):
    ticket, _, _ = restricted
    beginning = threading.Barrier(2)

    def start(kind):
        try:
            actor = type(eligible).objects.get(pk=eligible.pk)
            beginning.wait(timeout=10)
            try:
                use = emergency.start(
                    actor=actor,
                    ticket_id=ticket.pk,
                    kind=kind,
                    reason="other",
                    explanation=sample.EXPLANATION,
                )
                return "started", use.kind
            except emergency.AlreadyInForce as exc:
                return "existing", exc.use.kind
            except ServiceRequest.DoesNotExist:
                return "not yet open", kind
        finally:
            connection.close()

    opening = EmergencyKind.RESTRICTED_TICKET
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(start, opening)
        second = pool.submit(start, second_kind)
        outcomes = [first.result(timeout=25), second.result(timeout=25)]
    if second_kind == opening:
        assert sorted(outcomes) == [("existing", opening), ("started", opening)]
    else:
        assert outcomes[0] == ("started", opening)
        assert outcomes[1] in [("started", second_kind), ("not yet open", second_kind)]
    kinds = [kind for outcome, kind in outcomes if outcome == "started"]
    assert sorted(EmergencyAccess.objects.values_list("kind", flat=True)) == sorted(kinds)
    assert AuditEvent.objects.filter(action="emergency_access.started").count() == len(kinds)


@pytest.mark.django_db(transaction=True)
def test_ending_between_the_page_and_its_reads_uses_the_database_clock(
    client, eligible, restricted, supervisor
):
    from django.db import transaction

    ticket, answer, link = restricted
    attachment = sample.with_file(supervisor, ticket)
    sample.grant(eligible, "view_patient_information")
    client.force_login(eligible)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp() + interval '1 microsecond'")
        end = cursor.fetchone()[0]
        use = EmergencyAccess.objects.create(
            user=eligible,
            user_name=eligible.username,
            user_username=eligible.username,
            user_roles="Client services",
            ticket=ticket,
            kind=EmergencyKind.RESTRICTED_TICKET,
            reason="other",
            explanation=sample.EXPLANATION,
            ends_at=end,
            started_at=end - timedelta(hours=1),
        )
        response = client.get(sample.detail_url(ticket))
        assert response.status_code == 200 and response.context["emergency"]["opened"] == use
        reads = (
            (client.get, reverse("attachments:download", args=[attachment.pk])),
            (client.post, reverse("request_details:reveal", args=[answer.pk])),
            (client.post, reverse("link_records:attachment-reveal", args=[link.pk])),
        )
        for _, url in reads:
            assert url.encode() in response.content
    for send, url in reads:
        assert send(url).status_code == 404
    assert list(
        AccessRecord.objects.filter(account=eligible).values_list("kind", "emergency_use_id")
    ) == [(AccessKind.TICKET, use.pk)]
    assert not AuditEvent.objects.filter(actor=eligible, action__in=review.REVEAL_ACTIONS).exists()


def test_selector_sees_a_restored_grant_when_the_ticket_query_executes(eligible, restricted):
    from desk.selectors import openable_requests

    ticket, _, _ = restricted
    use = sample.opened(eligible, ticket)
    sample.revoke(eligible, "use_emergency_access")
    tickets = openable_requests(eligible)
    sample.grant(eligible, "use_emergency_access")
    assert emergency.opening(eligible, ticket.pk) == use
    assert tickets.filter(pk=ticket.pk).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("read", ["ticket", "file", "answer", "key"])
@pytest.mark.parametrize("joins", [True, False], ids=["joins", "leaves"])
def test_a_record_keeps_the_grant_of_the_read_when_team_membership_changes(
    client, eligible, restricted, supervisor, logistics, monkeypatch, read, joins
):
    from attachments import views as file_views
    from core import access
    from desk import views as desk_views

    ticket, answer, link = restricted
    attachment = sample.with_file(supervisor, ticket)
    sample.grant(eligible, "view_patient_information")
    use = sample.opened(eligible, ticket)
    if not joins:
        TeamMembership.objects.create(team=logistics, user=eligible)
    client.force_login(eligible)

    # Both states allow the read. Commit the membership from a separate connection,
    # while the page/file is being read or after the reveal service returns its grant.
    def change_team():
        try:
            if joins:
                TeamMembership.objects.create(team_id=logistics.pk, user_id=eligible.pk)
            else:
                TeamMembership.objects.filter(team_id=logistics.pk, user_id=eligible.pk).delete()
        finally:
            connection.close()

    reads = {
        "ticket": (
            desk_views,
            "_detail_context",
            client.get,
            sample.detail_url(ticket),
            AccessKind.TICKET,
        ),
        "file": (
            file_views,
            "file_bytes",
            client.get,
            reverse("attachments:download", args=[attachment.pk]),
            AccessKind.FILE,
        ),
        "answer": (
            access,
            "note",
            client.post,
            reverse("request_details:reveal", args=[answer.pk]),
            AccessKind.PATIENT_ANSWER,
        ),
        "key": (
            access,
            "note",
            client.post,
            reverse("link_records:attachment-reveal", args=[link.pk]),
            AccessKind.PERSON_KEY,
        ),
    }
    module, name, send, url, kind = reads[read]
    original = getattr(module, name)
    with ThreadPoolExecutor(1) as workers, monkeypatch.context() as scoped:

        def during_read(*args, **kwargs):
            workers.submit(change_team).result(timeout=10)
            return original(*args, **kwargs)

        scoped.setattr(module, name, during_read)
        response = send(url)
    assert response.status_code == 200
    if read == "ticket":
        assert response.context["read_only"] == joins
    assert TeamMembership.objects.filter(team=logistics, user=eligible).exists() == joins
    assert send(url).status_code == 200
    markers = AccessRecord.objects.filter(account=eligible, kind=kind).order_by("pk")
    assert list(markers.values_list("emergency_use_id", flat=True)) == (
        [use.pk, None] if joins else [None, use.pk]
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["revoke", "deactivate"])
def test_opening_queued_behind_an_account_change_uses_the_committed_account(
    eligible, restricted, change
):
    from django.core.exceptions import PermissionDenied

    from accounts.acting import ACCESS_GATE
    from tests.test_review_emergency_access import _commit_while_emergency_operation_waits

    ticket, _, _ = restricted

    def change_account():
        actor = type(eligible).objects.get(pk=eligible.pk)
        if change == "revoke":
            sample.revoke(actor, "use_emergency_access")
        else:
            actor.is_active = False
            actor.save(update_fields=["is_active"])

    def attempt():
        with pytest.raises(PermissionDenied):
            sample.opened(eligible, ticket)

    _commit_while_emergency_operation_waits(change_account, attempt, (ACCESS_GATE, eligible.pk))
    assert not EmergencyAccess.objects.exists()
    assert not AuditEvent.objects.filter(action="emergency_access.started").exists()


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_old_rows_and_reverses_only_before_restricted_history(
    eligible, restricted
):
    from django.db import IntegrityError
    from django.db.migrations.executor import MigrationExecutor
    from django.utils import timezone

    ticket, _, _ = restricted
    previous = [("core", "0010_recent_history_indexes"), ("desk", "0008_emergency_access")]
    current = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(previous)
        state = MigrationExecutor(connection).loader.project_state(previous)
        old_records = state.apps.get_model("core", "AccessRecord").objects
        old_uses = state.apps.get_model("desk", "EmergencyAccess").objects
        read = old_records.create(
            account_id=eligible.pk, capacity="laboratory", kind="ticket", ticket_id=ticket.pk
        )
        now = timezone.now()
        old = old_uses.create(
            user_id=eligible.pk,
            ticket_id=ticket.pk,
            user_name="Earlier name",
            user_username=eligible.username,
            user_roles="Client services",
            kind="patient_information",
            reason="other",
            explanation="Earlier synthetic use.",
            started_at=now - timedelta(hours=2),
            ends_at=now - timedelta(hours=1),
        )
        read_before = old_records.values().get(pk=read.pk)
        use_before = old_uses.values().get(pk=old.pk)
        MigrationExecutor(connection).migrate(current)
        assert AccessRecord.objects.values().get(pk=read.pk) == {
            **read_before,
            "emergency_use_id": None,
            "assistant_connection_id": None,
        }
        assert EmergencyAccess.objects.values().get(pk=old.pk) == use_before
        MigrationExecutor(connection).migrate(previous)
        assert old_records.values().get(pk=read.pk) == read_before
        assert old_uses.values().get(pk=old.pk) == use_before
        MigrationExecutor(connection).migrate(current)
        opening = sample.opened(eligible, ticket)
        with pytest.raises(IntegrityError, match="emergency_kind"):
            MigrationExecutor(connection).migrate([previous[1]])
        assert ("desk", "0009_emergency_restricted_ticket") in MigrationExecutor(
            connection
        ).loader.applied_migrations
        assert EmergencyAccess.objects.get(pk=opening.pk).kind == "restricted_ticket"
    finally:
        MigrationExecutor(connection).migrate(current)


def test_demo_reseed_preserves_opening_until_reset(client, monkeypatch, settings):
    from django.core.management import call_command

    from accounts.models import User
    from core.seed import EXPLANATION as DEMO_EXPLANATION
    from desk.selectors import staff_requests
    from tests.test_demo_seed import ADMIN_ONLY, SHARED

    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", ADMIN_ONLY)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    options = {"stdout": io.StringIO(), "announce_accounts": True}
    call_command("seed_demo", **options)
    holder = User.objects.get(username="demo_client_services")
    ticket = (
        ServiceRequest.objects.filter(category__is_restricted=True)
        .exclude(category__preset="privacy")
        .exclude(pk__in=staff_requests(holder).values("pk"))
        .first()
    )
    assert ticket and emergency.may_offer_opening(holder, ticket.pk)
    use = sample.opened(holder, ticket)
    client.force_login(holder)
    assert client.get(sample.detail_url(ticket)).status_code == 200
    record = AccessRecord.objects.get(
        account=holder, ticket_id=ticket.pk, kind="ticket", emergency_use_id=use.pk
    )
    call_command("seed_demo", **options)
    assert EmergencyAccess.objects.filter(pk=use.pk, kind="restricted_ticket").exists()
    assert AccessRecord.objects.get(pk=record.pk).emergency_use_id == use.pk
    call_command("reset_demo", interactive=False, **options)
    assert EmergencyAccess.objects.get().explanation == DEMO_EXPLANATION
    assert not AccessRecord.objects.filter(emergency_use_id__isnull=False).exists()
    holder = User.objects.get(username="demo_client_services")
    restored = (
        ServiceRequest.objects.filter(category__is_restricted=True)
        .exclude(category__preset="privacy")
        .exclude(pk__in=staff_requests(holder).values("pk"))
        .first()
    )
    assert restored and emergency.may_offer_opening(holder, restored.pk)


@pytest.mark.parametrize(
    "state", ["visitor", "portal", "roleless", "inactive", "jobs", "patient_only"]
)
def test_start_surface_methods_for_accounts_without_emergency_access(
    client, restricted, portal_user, make_user, state
):
    ticket, _, _ = restricted
    if state == "portal":
        account = portal_user
    elif state == "jobs":
        account = system_account()
    elif state == "visitor":
        account = None
    elif state == "inactive":
        account = make_user("inactive_reader", "technical", is_active=False)
    elif state == "patient_only":
        account = make_user("patient_reader", "account_manager")
        sample.grant(account, "view_patient_information")
    else:
        account = make_user("no_role")
    if account:
        if state != "patient_only":
            sample.grant(account, "use_emergency_access")
        client.force_login(account)
    expected = {
        "visitor": 302,
        "portal": 403,
        "roleless": 403,
        "inactive": 302,
        "jobs": 302,
        "patient_only": 404,
    }[state]
    for url in (
        sample.open_url(ticket),
        reverse("desk:request-emergency-open", args=[ticket.pk + 1000]),
    ):
        for method in (client.get, client.head, client.post):
            response = method(url)
            assert response.status_code == expected, (state, method.__name__, url)
    assert not EmergencyAccess.objects.exists()


@pytest.mark.parametrize("state", ["before opening", "opening only", "opening and patient grant"])
def test_ticket_change_forms_require_ordinary_scope_even_when_the_ticket_opens(
    client, eligible, restricted, supervisor, state
):
    from core.models import LabModule

    ticket, _, link = restricted
    LabModule.objects.update_or_create(key="nonconformance", defaults={"is_enabled": True})
    ServiceRequest.objects.filter(pk=ticket.pk).update(is_complaint=True)
    attachment = sample.with_file(supervisor, ticket)
    reply = ticket.entries.get(kind="reply")
    if state != "before opening":
        sample.opened(eligible, ticket)
    if state == "opening and patient grant":
        sample.grant(eligible, "view_patient_information")
    client.force_login(eligible)
    revision = ServiceRequest.objects.get(pk=ticket.pk).revision
    # The controls whose GET also draws a form (including the separate form editor).
    forms = [
        reverse(name, args=[ticket.pk])
        for name in (
            "desk:request-assign",
            "desk:request-status",
            "desk:request-properties",
            "desk:complaint-mark",
            "desk:complaint-decision",
            "desk:complaint-record",
            "desk:complaint-review",
            "nonconformance:from-ticket",
            "link_records:request-link-add",
        )
    ] + [
        reverse("desk:entry-withdraw", args=[ticket.pk, reply.pk]),
        reverse("attachments:withdraw", args=[attachment.pk]),
        reverse("link_records:attachment-remove", args=[link.pk]),
        reverse("request_details:edit", args=[ticket.number]),
    ]
    for url in forms:
        assert client.get(url).status_code == 404, url
        assert client.post(url).status_code == 404, url
    for name, pk in (
        ("desk:request-take", ticket.pk),
        ("desk:request-entry", ticket.pk),
        ("link_records:attachment-shown", link.pk),
    ):
        assert client.post(reverse(name, args=[pk])).status_code == 404, name
    ticket.refresh_from_db()
    assert ticket.revision == revision
    assert not AccessRecord.objects.filter(account=eligible).exists()


def test_portal_reads_and_normal_notices_remain_in_their_own_scope(
    client, restricted, eligible, supervisor, portal_user, make_user, clinic
):
    from clients.models import PortalAccess

    ticket, _, _ = restricted
    other = make_user("portal_colleague", client=clinic)
    PortalAccess.objects.create(user=other, client=clinic, whole_organization=True)
    sample.grant(other, "use_emergency_access")
    sample.opened(eligible, ticket)
    url = reverse("portal:request-detail", args=[ticket.number])
    client.force_login(other)
    assert client.get(url).status_code == 404
    client.force_login(portal_user)
    assert client.get(url).status_code == 200
    portal_visits = AccessRecord.objects.filter(account=portal_user, ticket_id=ticket.pk)
    assert portal_visits.filter(capacity="client", kind=AccessKind.TICKET).exists()
    assert not portal_visits.filter(emergency_use_id__isnull=False).exists()

    ticket.refresh_from_db()
    services.add_entry(
        actor=supervisor,
        request=ticket,
        kind="reply",
        body="Pickup confirmed.",
        expected_revision=ticket.revision,
    )
    assert Notice.objects.filter(recipient=portal_user, events=["reply"]).exists()
    assert not Notice.objects.filter(recipient=eligible).exists()


def test_opening_without_hidden_patient_material_offers_no_patient_start(
    client, eligible, restricted, pickup, portal_user
):
    ticket = sample.raised(portal_user, pickup, {"count": 2}, subject="Synthetic routine pickup")
    sample.opened(eligible, ticket)
    client.force_login(eligible)
    response = client.get(sample.detail_url(ticket))
    assert response.status_code == 200 and response.context["read_only"]
    assert not response.context["emergency"]["offer"]
    patient_start = reverse("desk:request-emergency", args=[ticket.pk])
    assert patient_start.encode() not in response.content


def test_opening_alone_keeps_the_person_link_a_placeholder(eligible, restricted):
    from links.templatetags.record_links import request_links

    ticket, _, _ = restricted
    sample.opened(eligible, ticket)
    [row] = request_links(ticket, eligible)["current"]
    assert row.placeholder and not row.can_reveal


@pytest.mark.django_db(transaction=True)
def test_in_force_uses_the_start_as_well_as_the_end_of_the_interval(eligible, restricted):
    """Check the interval lookup itself using two independent database clocks."""
    from django.db import transaction

    ticket, _, _ = restricted

    def start_later():
        try:
            return sample.opened(type(eligible).objects.get(pk=eligible.pk), ticket)
        finally:
            connection.close()

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp()")
        earlier = cursor.fetchone()[0]
        with ThreadPoolExecutor(1) as pool:
            use = pool.submit(start_later).result(timeout=15)
        assert earlier < use.started_at
        assert emergency.in_force(eligible, ticket.pk, EmergencyKind.RESTRICTED_TICKET) is None
    assert emergency.in_force(eligible, ticket.pk, EmergencyKind.RESTRICTED_TICKET) == use


@pytest.mark.django_db(transaction=True)
def test_download_reads_account_activity_in_its_authorization_snapshot(
    client, eligible, restricted, supervisor
):
    """Observe an ordinary successful download without changing the reader's access."""
    from django.test.utils import CaptureQueriesContext

    ticket, _, _ = restricted
    attachment = sample.with_file(supervisor, ticket)
    sample.opened(eligible, ticket)
    client.force_login(eligible)
    with CaptureQueriesContext(connection) as observed:
        response = client.get(reverse("attachments:download", args=[attachment.pk]))
    assert response.status_code == 200
    statements = [query["sql"] for query in observed]
    start = statements.index("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    end = statements.index("COMMIT", start)
    reading = statements[start + 1 : end]
    account_table = connection.ops.quote_name(eligible._meta.db_table)
    assert any(account_table in sql and '"is_active"' in sql for sql in reading), (
        "File authorization did not read the account's active state in its snapshot."
    )


@pytest.mark.parametrize("state", ["ordinary", "emergency", "team member", "supervisor"])
def test_http_methods_on_ticket_reads_and_panels(
    client, eligible, restricted, logistics, supervisor, state
):
    ticket, answer, link = restricted
    attachment = sample.with_file(supervisor, ticket)
    account = supervisor if state == "supervisor" else eligible
    sample.grant(account, "view_patient_information")
    if state == "emergency":
        sample.opened(account, ticket)
    if state == "team member":
        TeamMembership.objects.create(team=logistics, user=account)
    client.force_login(account)
    opens = state != "ordinary"
    ordinary_scope = state in ("team member", "supervisor")
    allowed = 200 if opens else 404
    editor = 200 if ordinary_scope else 404
    number = sample.detail_url(ticket)
    for method in (client.get, client.head, client.post):
        assert method(number).status_code == allowed
    download = reverse("attachments:download", args=[attachment.pk])
    assert client.get(download).status_code == allowed
    assert client.head(download).status_code == client.post(download).status_code == 405
    for name, pk in (
        ("request_details:reveal", answer.pk),
        ("link_records:attachment-reveal", link.pk),
    ):
        url = reverse(name, args=[pk])
        assert client.get(url).status_code == client.head(url).status_code == 405
        assert client.post(url).status_code == allowed
    for name, pk in (
        ("request_details:edit", ticket.number),
        ("link_records:link-detail", link.link_id),
    ):
        url = reverse(name, args=[pk])
        assert client.get(url).status_code == client.head(url).status_code == editor
    find_url = reverse("desk:request-find")
    assert client.head(find_url).status_code == client.post(find_url).status_code == 405
    assert sample.find(client, ticket.number).status_code == (302 if opens else 200)


def test_normal_identifier_search_sees_the_shared_identifier_only_on_ordinary_tickets(
    client, eligible, restricted, supervisor, lis, portal_user, pickup
):
    from links.services import add_link
    from taxonomy.models import RequestCategory

    ticket, _, _ = restricted
    identifier = "SAMPLE-ROUND-ONE"
    second = sample.raised(portal_user, pickup, {"count": 2}, subject="Visible specimen pickup")
    ordinary = RequestCategory.objects.create(
        key="review-standard",
        name="Standard pickup",
        parent=ticket.category.parent,
        default_team=ticket.team,
    )
    ServiceRequest.objects.filter(pk=second.pk).update(category=ordinary)
    for carrier in (ticket, second):
        add_link(
            actor=supervisor,
            request_id=carrier.pk,
            system=lis,
            record_type="sample",
            identifier=identifier,
        )
    sample.opened(eligible, ticket)
    client.force_login(eligible)
    results = sample.find(client, identifier).context["results"]
    assert [row.pk for row in results] == [second.pk]


@pytest.mark.parametrize("change", ["role", "deactivation"])
def test_restoring_the_account_resumes_the_original_unexpired_opening(
    client, eligible, restricted, change
):
    ticket, _, _ = restricted
    use = sample.opened(eligible, ticket)
    if change == "role":
        role = eligible.groups.get(name="client_services")
        eligible.groups.remove(role)
    else:
        eligible.is_active = False
        eligible.save(update_fields=["is_active"])
    eligible.refresh_from_db()
    assert emergency.opening(eligible, ticket.pk) is None
    if change == "role":
        eligible.groups.add(role)
    else:
        eligible.is_active = True
        eligible.save(update_fields=["is_active"])
    client.force_login(eligible)
    assert client.get(sample.detail_url(ticket)).context["emergency"]["opened"] == use
    assert (
        AccessRecord.objects.get(account=eligible, kind=AccessKind.TICKET).emergency_use_id
        == use.pk
    )
    assert EmergencyAccess.objects.filter(user=eligible).count() == 1


@pytest.mark.confirmation
def test_already_open_ticket_redirects_a_second_browsers_stale_form(client, eligible, restricted):
    ticket, _, _ = restricted
    first = Client()
    first.force_login(eligible)
    client.force_login(eligible)
    url = sample.open_url(ticket)
    data = {"reason": "other", "explanation": sample.EXPLANATION}
    assert client.get(url).context["form"].confirming
    assert first.post(url, data | {"confirm_password": PASSWORD}).status_code == 302
    response = client.post(url, data)
    assert EmergencyAccess.objects.filter(ticket=ticket, user=eligible).count() == 1
    assert response.status_code == 302 and response.url == sample.detail_url(ticket)


def test_both_reveal_events_and_records_keep_the_two_uses_distinct(client, eligible, restricted):
    ticket, answer, link = restricted
    opening = sample.opened(eligible, ticket)
    patient = emergency.start(
        actor=eligible,
        ticket_id=ticket.pk,
        reason="other",
        explanation="Separate synthetic patient-information request.",
    )
    client.force_login(eligible)
    for name, pk in (
        ("request_details:reveal", answer.pk),
        ("link_records:attachment-reveal", link.pk),
    ):
        assert client.post(reverse(name, args=[pk])).status_code == 200
    events = AuditEvent.objects.filter(actor=eligible, action__in=review.REVEAL_ACTIONS).order_by(
        "pk"
    )
    # Adapted (coordinator): change events have UUID keys, so compare without their order.
    assert sorted((event.action, event.after["emergency"]) for event in events) == [
        ("external_link.person_revealed", patient.pk),
        ("request_form.value_revealed", patient.pk),
    ]
    assert not any(
        value in str(event.after)
        for event in events
        for value in (sample.PATIENT_SENTINEL, PATIENT_KEY)
    )
    visits = AccessRecord.objects.filter(account=eligible).order_by("pk")
    assert list(visits.values_list("kind", "emergency_use_id")) == [
        (AccessKind.PATIENT_ANSWER, opening.pk),
        (AccessKind.PERSON_KEY, opening.pk),
    ]
    assert len(review.activity(patient)) == len(review.activity(opening)) == 2


def test_only_the_dedicated_search_matches_a_patient_key_on_an_ordinary_readable_ticket(
    client, supervisor, restricted
):
    ticket, _, _ = restricted
    sample.grant(supervisor, "view_patient_information")
    client.force_login(supervisor)
    assert sample.find(client, ticket.number).url == sample.detail_url(ticket)
    ordinary_find = sample.find(client, PATIENT_KEY)
    assert ordinary_find.status_code == 200 and not list(ordinary_find.context["results"])
    exact = client.post(reverse("link_records:person-search"), {"key": PATIENT_KEY})
    assert [row.pk for row in exact.context["results"]] == [ticket.pk]


@pytest.mark.parametrize("state", ["visitor", "portal", "roleless", "inactive", "jobs"])
def test_nonstaff_ticket_pages_keep_their_account_and_method_gates(
    client, restricted, make_user, portal_user, supervisor, state
):
    ticket, answer, link = restricted
    attachment = sample.with_file(supervisor, ticket)
    account = None
    if state == "portal":
        account = portal_user
    if state == "roleless":
        account = make_user("roleless_viewer")
    if state == "inactive":
        account = make_user("inactive_viewer", "technical", is_active=False)
    if state == "jobs":
        account = system_account()
    if account:
        sample.grant(account, "use_emergency_access")
        client.force_login(account)
    # An internal note's file has no portal audience. The staff-only views require
    # a laboratory role. Method decorators can answer before those checks.
    urls = [
        (sample.detail_url(ticket), (403, 403, 403)),
        (reverse("desk:request-find"), (403, 405, 405)),
        (
            reverse("attachments:download", args=[attachment.pk]),
            (404 if state == "portal" else 403, 405, 405),
        ),
        (reverse("request_details:reveal", args=[answer.pk]), (405, 405, 403)),
        (reverse("link_records:attachment-reveal", args=[link.pk]), (405, 405, 403)),
        (reverse("link_records:link-detail", args=[link.link_id]), (403, 403, 403)),
        (reverse("link_records:person-search"), (403, 403, 403)),
        (reverse("request_details:edit", args=[ticket.number]), (403, 403, 403)),
    ]
    for url, signed_in in urls:
        expected = (302, 302, 302) if state in ("visitor", "inactive", "jobs") else signed_in
        actual = tuple(method(url).status_code for method in (client.get, client.head, client.post))
        assert actual == expected, (state, url)
    assert not AccessRecord.objects.filter(ticket_id=ticket.pk).exists()
