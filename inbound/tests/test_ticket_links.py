"""Real HTTPS adapter, authorization, shared links, staff projection and PostgreSQL locks."""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.db import connection, connections, transaction
from django.template import Context, Template
from django.test import Client as Browser
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite
from core.models import AuditEvent
from desk.models import RequestEntry, ServiceRequest, Status
from inbound.models import Activity, Receipt, Scope, TicketSnapshot
from inbound.services import connect, issue_token, set_policy
from inbound.snapshots import delete_expired
from links.access import client_shown_links
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from links.services import add_link, remove_link, set_shown_to_client
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db
ORDER = {"record_type": "order", "identifier": "ORDER-TEST-001"}
PERSON = {"record_type": "patient", "identifier": "PT-TEST-00004821"}


@pytest.fixture
def api():
    admin = User.objects.create_user("link_admin", "admin@example.invalid")
    admin.groups.add(Group.objects.get_or_create(name="admin")[0])
    system = ExternalSystem.objects.create(
        key="test-orders", name="Test orders", base_url="https://orders.example.invalid"
    )
    connected = connect(actor=admin, system_id=system.pk)
    _, secret = issue_token(
        actor=admin,
        connection_id=connected.pk,
        scopes=[Scope.LINKS],
        expires_at=timezone.now() + timedelta(days=1),
    )
    org = Client.objects.create(name="Synthetic clinic", account_number="TEST-1")
    site = ClientSite.objects.create(client=org, name="Synthetic site")
    group = RequestCategory.objects.create(name="Test group", key="test-group")
    category = RequestCategory.objects.create(parent=group, name="Test forms", key="test-forms")
    team = Team.objects.filter(is_default=True).first() or Team.objects.create(
        slug="test-team", name="Test team", is_default=True
    )

    def ticket(index, **changes):
        values = dict(client=org, site=site, category=category)
        return ServiceRequest.objects.create(
            number=f"REQ-{index:06}",
            subject="Synthetic ticket",
            team=team,
            created_by=admin,
            channel="email",
            **(values | changes),
        )

    def policy(**changes):
        connected.refresh_from_db()
        defaults = dict(clients=[org], sites=[site], categories=[category])
        return set_policy(
            actor=admin,
            connection_id=connected.pk,
            expected_revision=connected.revision,
            reason="Review synthetic scope",
            **(defaults | changes),
        )

    browser = Browser()

    def post(data, key="first", *, path=""):
        headers = {"authorization": f"Bearer {secret}"}
        if key:
            headers["idempotency-key"] = key
        return browser.post(
            "/api/v1/ticket-links/" + path,
            data,
            secure=True,
            headers=headers,
            content_type="application/json",
        )

    return SimpleNamespace(
        ticket=ticket,
        post=post,
        policy=policy,
        find=lambda data: post(data, None, path="find/"),
        batch=lambda *items: post({"links": list(items)}, path="batch/"),
        system=system,
        actor=connected.account,
        admin=admin,
        org=org,
        site=site,
        category=category,
    )


def panel(api, ticket):
    return Template("{% load record_links %}{% request_links t u %}").render(
        Context({"t": ticket, "u": api.admin})
    )


def history():
    return str(
        [list(model.objects.values()) for model in [Activity, Receipt, AuditEvent, RequestEntry]]
    )


def test_write_refresh_and_expiry_are_local_to_one_attachment(api):
    api.policy(snapshot_keys=["phase", "bay"], snapshot_days=3)
    a, b = api.ticket(1), api.ticket(2)
    first = dict(ORDER, ticket=a.number, display_label="Original", snapshot={"phase": "<test>"})
    second = dict(ORDER, ticket=b.number, display_label="Other", snapshot={"bay": "south"})
    assert api.batch(first, second).json() == {"accepted": 2}
    assert api.batch(first, second).json() == {"accepted": 2}
    assert set(Activity.objects.get(outcome="replayed").ticket_ids) == {a.pk, b.pk}
    assert ExternalRecordLink.objects.get().display_label == "Original"
    assert a.link_attachments.get().added_by == api.actor
    assert not client_shown_links(a)
    assert "&lt;test&gt;" in panel(api, a)
    assert "south" not in panel(api, a)
    assert "<test>" not in history()

    payload = dict(first, role="primary", display_label="New", snapshot={"phase": "dispatched"})
    assert api.post(payload, "refresh").json() == {"accepted": 1}
    assert a.link_attachments.get().role == "primary"
    assert b.link_attachments.get().role == "related"
    assert ExternalRecordLink.objects.get().display_label == "Original"
    a.refresh_from_db()
    assert a.revision == 3
    assert a.entries.filter(event_action="link.updated", author=api.actor).count() == 1
    assert AuditEvent.objects.get(action="external_link.attachment_updated").reason
    assert "dispatched" not in history()
    snapshot = TicketSnapshot.objects.get(attachment__request=a)
    assert snapshot.expires_at - snapshot.received_at == timedelta(days=3)
    set_shown_to_client(actor=api.admin, attachment_id=a.link_attachments.get().pk, shown=True)
    assert "dispatched" not in str(client_shown_links(a))
    assert "dispatched" in panel(api, a)
    api.policy(snapshot_keys=["bay"])
    assert "dispatched" not in panel(api, a)
    assert api.post(payload, "refresh").status_code == 400
    assert "south" in panel(api, b)
    api.policy(sites=[], snapshot_keys=["bay"])
    assert "south" not in panel(api, b)
    api.policy(snapshot_keys=["bay"])
    RequestCategory.objects.filter(pk=api.category.pk).update(is_restricted=True)
    assert "south" not in panel(api, b)
    RequestCategory.objects.filter(pk=api.category.pk).update(is_restricted=False)
    assert "south" in panel(api, b)
    now = timezone.now()
    TicketSnapshot.objects.filter(attachment__request=b).update(
        received_at=now - timedelta(days=1), expires_at=now
    )
    assert "south" not in panel(api, b)
    assert delete_expired() == 1
    assert TicketSnapshot.objects.get() == snapshot
    assert api.post(dict(first, snapshot={}), "clear").status_code == 200
    assert not TicketSnapshot.objects.exists()


def test_person_keys_are_write_only_and_opt_in_even_on_replay(api):
    api.policy()
    ticket = api.ticket(1)
    item = dict(PERSON, ticket=ticket.number)
    assert api.post(item).status_code == 403
    api.policy(allow_person_links=True, snapshot_keys=["phase"])
    for field, value in [
        ("display_label", "Alias"),
        ("identifier_scheme", "alias"),
        ("url", "https://orders.example.invalid"),
        ("shown_to_client", True),
        ("snapshot", {"phase": "entered"}),
    ]:
        assert api.post(item | {field: value}).status_code == 400
    assert api.post(item).json() == api.post(item).json() == {"accepted": 1}
    assert api.post(item, "new-key").status_code == 400
    assert api.post(dict(item, identifier="SYNTH-OTHER"), "different").status_code == 400
    assert api.find(PERSON).status_code == 400
    assert api.find(ORDER).json() == {"tickets": [], "next_cursor": None}
    attachment = ticket.link_attachments.get()
    assert attachment.link.display_label == "Patient ····4821"
    assert not attachment.shown_to_client
    assert "Patient linked" in panel(api, ticket)
    api.policy()
    assert api.post(item).status_code == 403
    assert PERSON["identifier"] not in history()
    event = AuditEvent.objects.get(action="external_link.created")
    assert set(event.after) == {"system", "record_type", "identifier_scheme", "is_person"}


def test_exact_active_reference_is_scoped_and_ambiguous_updates_are_refused(api):
    ticket = api.ticket(1)
    reference = dict(ORDER, identifier_scheme="typed")
    item = dict(reference, ticket=ticket.number)
    assert api.post(item).status_code == 404
    api.policy()
    assert api.post(item).status_code == 200
    same, _ = add_link(
        actor=api.admin, system=api.system, request_id=ticket.pk, role="primary", **reference
    )
    assert api.find(reference).json() == {
        "tickets": [{"number": ticket.number}],
        "next_cursor": None,
    }
    assert Activity.objects.get(outcome="read").ticket_ids == [ticket.pk]
    assert api.post(dict(item, role="original"), "ambiguous").status_code == 400
    for ref in [
        ORDER,
        dict(reference, identifier="order-test-001"),
        dict(reference, record_type="sample"),
    ]:
        assert not api.find(ref).json()["tickets"]
    remove_link(actor=api.admin, attachment_id=same.pk, reason="No longer needed")
    other = ExternalSystem.objects.create(key="test-other", name="Other orders")
    add_link(actor=api.admin, system=other, request_id=ticket.pk, **reference)
    for attachment in ticket.link_attachments.filter(link__system=api.system, removed_at=None):
        remove_link(actor=api.admin, attachment_id=attachment.pk, reason="Other system")
    assert not api.find(reference).json()["tickets"]


def test_grants_and_restriction_are_live_for_reads_batches_and_replay(api):
    api.policy()
    first = api.ticket(1)
    valid = dict(ORDER, ticket=first.number)
    assert api.post(valid).status_code == 200
    elsewhere = ClientSite.objects.create(client=api.org, name="Another site")
    org = Client.objects.create(name="Other clinic", account_number="OTHER")
    for t in [
        api.ticket(2, site=None),
        api.ticket(3, site=elsewhere),
        api.ticket(4, client=org, site=None),
        api.ticket(5, client=None, site=None),
    ]:
        assert api.post(dict(ORDER, ticket=t.number), "other").status_code == 404
    api.policy(sites=[])
    assert not api.find(ORDER).json()["tickets"]
    assert api.post(valid).status_code == 404
    api.policy()
    RequestCategory.objects.filter(pk=api.category.pk).update(is_restricted=True)
    assert api.post(valid).status_code == 404
    assert api.post(valid, "new").status_code == 404
    assert not api.find(ORDER).json()["tickets"]
    assert Activity.objects.filter(outcome="changed").count() == 1


def test_batch_validation_and_rollback_cover_all_targets(api):
    api.policy(snapshot_keys=["phase"])
    first = api.ticket(1)
    now = timezone.now()
    last = api.ticket(2, status=Status.CLOSED, closed_at=now, resolved_at=now)
    item = dict(ORDER, ticket=first.number, snapshot={"phase": "sent"})
    assert api.batch().status_code == 400
    assert api.batch(*[dict(item, identifier=str(i)) for i in range(51)]).status_code == 400
    assert api.batch(item, item).status_code == 400
    for invalid in [
        {"snapshot": {"phase": True}},
        {"snapshot": {"phase": "s" * 201}},
        {"snapshot": {"unlisted": "value"}},
        {"snapshot": {"phase": {"patient": True, "value": "unknown"}}},
        {"holds_patient_information": True},
        {"record_type": "unknown"},
        {"url": "https://other.example.invalid"},
        {"role": "unknown"},
        {"system": "other"},
    ]:
        assert api.post(item | invalid).status_code == 400
    assert api.batch(item, dict(ORDER, ticket=last.number)).status_code == 400
    first.refresh_from_db()
    assert first.revision == 1
    assert not first.entries.exists()
    assert not AuditEvent.objects.filter(action__startswith="external_link").exists()
    assert not ExternalRecordLink.objects.exists()
    assert not TicketSnapshot.objects.exists()
    assert not Receipt.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_batch_rechecks_a_category_which_changed_while_waiting(api):
    api.policy()
    items = [dict(ORDER, ticket=api.ticket(i).number) for i in (1, 2)]

    def submit():
        try:
            return api.batch(*items)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            RequestCategory.objects.filter(pk=api.category.pk).update(is_restricted=True)
            result = pool.submit(submit)
            with connection.cursor() as cursor:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    cursor.execute(
                        "SELECT 1 FROM pg_locks WHERE NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
                    )
                    if cursor.fetchone():
                        break
                    time.sleep(0.02)
                else:
                    pytest.fail("The batch did not wait for the category edit")
        assert result.result(timeout=10).status_code == 404
    assert not LinkAttachment.objects.exists()


def test_lookup_pages_recheck_scope_and_bind_the_cursor_to_the_reference(api):
    api.policy()
    rows = [api.ticket(i) for i in range(51)]
    assert api.batch(*[dict(ORDER, ticket=t.number) for t in rows[:50]]).json() == {"accepted": 50}
    assert api.post(dict(ORDER, ticket=rows[-1].number), "more").status_code == 200
    page = api.find(ORDER).json()
    assert page["tickets"] == [{"number": t.number} for t in rows[:50]]
    next_page = dict(ORDER, cursor=page["next_cursor"])
    assert api.find(next_page).json() == {
        "tickets": [{"number": rows[-1].number}],
        "next_cursor": None,
    }
    assert api.find(dict(next_page, identifier="other")).status_code == 400
    assert api.find(dict(ORDER, cursor="bad")).status_code == 400
    api.policy(sites=[])
    assert api.find(next_page).json() == {"tickets": [], "next_cursor": None}
