"""Independent regression checks for linked quality records, using synthetic laboratory data."""

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from io import StringIO
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.urls import reverse

from core.models import AuditEvent, LabModule
from jobs.actor import system_account
from links import services as link_services
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from nonconformance import capa_services, selectors, services
from nonconformance.models import (
    ExternalLink,
    Nonconformance,
    RecordFile,
    RecordFileBlob,
    Relation,
    Status,
)
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.conftest import admin as admin
from nonconformance.tests.conftest import agent as agent
from nonconformance.tests.conftest import clinic as clinic
from nonconformance.tests.conftest import group as group
from nonconformance.tests.conftest import lead as lead
from nonconformance.tests.conftest import make_user as make_user
from nonconformance.tests.conftest import module_on as module_on
from nonconformance.tests.conftest import no_role as no_role
from nonconformance.tests.conftest import plain_category as plain_category
from nonconformance.tests.conftest import plain_ticket as plain_ticket
from nonconformance.tests.conftest import portal as portal
from nonconformance.tests.conftest import quick_password_hasher as quick_password_hasher
from nonconformance.tests.conftest import tech as tech
from nonconformance.tests.test_capa_pages import hidden_fields
from nonconformance.tests.test_files import add as add_files
from nonconformance.tests.test_kept_typing import (
    CHANGED,
    browser_for,
    drawn_revision,
    kept_then_signed_in,
)
from nonconformance.tests.test_links import (
    audit_state,
    fresh,
    link,
    nc_url,
    raise_record,
    relate,
)
from nonconformance.tests.test_links import (
    lis as lis,
)
from nonconformance.tests.test_links import (
    owned as owned,
)
from nonconformance.tests.test_links import (
    second as second,
)
from nonconformance.tests.test_review_kept_typing_nonconformance import (
    PostedControls,
    ready_to_close,
)
from tests.test_demo_seed import SHARED

pytestmark = pytest.mark.django_db

AUDIENCE = (
    "agent",
    "tech",
    "manager",
    "lead",
    "admin",
    "no_role",
    "portal",
    "anonymous",
    "inactive",
    "job",
)


@pytest.fixture
def manager(make_user):
    return make_user("link-review-manager", "account_manager")


@pytest.fixture
def inactive(make_user):
    return make_user("link-review-inactive", "technical", is_active=False)


@pytest.fixture
def job(db):
    return system_account()


def sign_in_as(client, request, audience):
    if audience != "anonymous":
        client.force_login(request.getfixturevalue(audience))


def record_input(system, identifier, **fields):
    return {
        "reason": "Link the supporting records.",
        "system": system.pk,
        "record_type": "order",
        "identifier": identifier,
        "role": "involved",
        **fields,
    }


def relation_input(other):
    return {
        "other": other.number,
        "relation": "related",
        "reason": "Both incidents concern the same process.",
    }


@pytest.mark.parametrize("audience", AUDIENCE)
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_four_quality_forms_by_account(
    client, request, audience, enabled, owned, second, agent, lead, lis
):
    # The technical user owns the other record, not the record whose controls we are using.
    row = link(agent, owned)
    pair = relate(agent, owned, second)
    third = raise_record(lead, title="Replacement label stock")
    routes = [
        (nc_url("record-link", owned.pk), record_input(lis, "SYN-ADDITIONAL-ORDER")),
        (nc_url("relation-add", owned.pk), relation_input(third)),
        (nc_url("record-unlink", owned.pk, row.pk), {"reason": "Wrong order."}),
        (nc_url("relation-remove", owned.pk, pair.pk), {"reason": "Different issue."}),
    ]
    LabModule.objects.filter(key="nonconformance").update(is_enabled=enabled)
    sign_in_as(client, request, audience)
    worker = audience in {"agent", "lead", "admin"}
    signed_out = audience in {"anonymous", "job", "inactive"}
    expected = 404 if not enabled else 302 if signed_out else 200 if worker else 403
    can_save = enabled and worker
    revision = fresh(owned).revision
    events = AuditEvent.objects.filter(action__startswith="nonconformance.").count()
    for address, data in routes:
        assert client.get(address).status_code == expected
        head = client.head(address)
        assert head.status_code == expected
        assert head.content == b""
        assert fresh(owned).revision == revision
        response = client.post(address, {"expected_revision": revision, **data})
        assert response.status_code == (302 if can_save else expected)
        if can_save:
            assert response.url == nc_url("detail", owned.pk)
            revision += 1
        elif expected == 302:
            assert response.url.startswith(reverse("account_login"))
        assert fresh(owned).revision == revision
    assert AuditEvent.objects.filter(action__startswith="nonconformance.").count() == (
        events + (6 if can_save else 0)
    )
    assert (fresh(row).removed_at is not None) == can_save
    assert (fresh(pair).removed_at is not None) == can_save


@pytest.mark.parametrize("audience", (*AUDIENCE, "permitted"))
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_shared_link_pages_by_account_and_module_state(
    client, request, audience, enabled, owned, agent, lead, lis, plain_ticket
):
    row = link(agent, owned)
    lead.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    person, _ = link_services.add_link(
        actor=lead,
        request_id=plain_ticket.pk,
        system=lis,
        record_type="patient",
        identifier="SYN-PERSON-0012345",
    )
    # Give the regular supervisor its ordinary role only; 'permitted' explicitly has the grant.
    if audience != "permitted":
        lead.user_permissions.clear()
    LabModule.objects.filter(key="nonconformance").update(is_enabled=enabled)
    sign_in_as(client, request, "lead" if audience == "permitted" else audience)
    signed_out = audience in {"anonymous", "job", "inactive"}
    staff = audience in {"agent", "tech", "manager", "lead", "admin", "permitted"}
    for attachment, person_level in ((row, False), (person, True)):
        address = reverse("link_records:link-detail", args=[attachment.link_id])
        if signed_out:
            expected = 302
        elif not staff:
            expected = 403
        elif person_level and audience != "permitted":
            expected = 404
        else:
            expected = 200
        for method in (client.get, client.head, client.post):
            response = method(address)
            assert response.status_code == expected
            if method == client.get and expected == 200:
                assert (owned.number.encode() in response.content) == (enabled and not person_level)
                assert b"SYN-PERSON-0012345" not in response.content
        assert fresh(row).removed_at is None


@pytest.mark.parametrize("change", ["role_removed", "account_deactivated"])
def test_owner_session_after_account_change(client, owned, second, agent, lead, lis, change):
    row = link(agent, owned)
    pair = relate(agent, owned, second)
    expected_revision = fresh(owned).revision
    client.force_login(agent)
    other = raise_record(lead, title="Separate label issue")
    addresses = [
        (nc_url("record-link", owned.pk), record_input(lis, "SYN-REVIEW-CHANGE")),
        (nc_url("record-unlink", owned.pk, row.pk), {"reason": "Wrong sample."}),
        (nc_url("relation-add", owned.pk), relation_input(other)),
        (nc_url("relation-remove", owned.pk, pair.pk), {"reason": "Wrong pair."}),
    ]
    for address, _ in addresses:
        assert client.get(address).context["form"]["expected_revision"].value() == expected_revision
    if change == "role_removed":
        agent.groups.clear()
    else:
        agent.is_active = False
        agent.save(update_fields=["is_active"])
    for address, data in addresses:
        response = client.post(address, {"expected_revision": expected_revision, **data})
        assert response.status_code == (403 if change == "role_removed" else 302)
        if change == "account_deactivated":
            assert response.url.startswith(reverse("account_login"))
    assert fresh(owned).revision == expected_revision
    assert fresh(row).removed_at is None
    assert fresh(pair).removed_at is None


def test_remove_addresses_only_name_rows_on_that_record(client, owned, second, agent, lead):
    row = link(agent, owned)
    pair = relate(agent, owned, second)
    third = raise_record(lead, title="Sample temperature check")
    client.force_login(lead)
    revision = fresh(owned).revision
    reason = {"reason": "Separate quality record.", "expected_revision": revision}
    for address in (
        nc_url("record-unlink", third.pk, row.pk),
        nc_url("relation-remove", third.pk, pair.pk),
        nc_url("record-unlink", owned.pk, row.pk + 1),
        nc_url("relation-remove", owned.pk, pair.pk + 1),
    ):
        assert client.get(address).status_code == 404
        assert client.head(address).status_code == 404
        assert client.post(address, reason).status_code == 404
    assert fresh(owned).revision == revision
    assert fresh(row).removed_at is None
    assert fresh(pair).removed_at is None
    for name, item in (("record-unlink", row), ("relation-remove", pair)):
        address = nc_url(name, owned.pk, item.pk)
        assert (
            client.post(address, {**reason, "expected_revision": fresh(owned).revision}).status_code
            == 302
        )
        assert client.get(address).status_code == 404
        assert client.head(address).status_code == 404
        assert (
            client.post(address, {**reason, "expected_revision": fresh(owned).revision}).status_code
            == 404
        )


def test_full_length_new_identifier_needs_a_label_for_a_new_link(client, owned, agent, lis):
    """Adapted (coordinator, confirmation round): a full-length identifier is accepted; for a new
    link it needs a label (refused with the reason and the input kept, then saved with one)."""
    identifier = "ORDER-" + "X" * 194
    client.force_login(agent)
    address = nc_url("record-link", owned.pk)
    form = client.get(address).context["form"]
    assert form.fields["identifier"].max_length == len(identifier)
    assert not form.fields["display_label"].required
    data = record_input(lis, identifier, expected_revision=form["expected_revision"].value())
    response = client.post(address, data)
    assert response.status_code == 200
    assert response.context["form"].errors["display_label"] == [
        "Give a label of up to 120 characters: the identifier is longer than a label holds."
    ]
    assert response.context["form"]["identifier"].value() == identifier
    response = client.post(address, {**data, "display_label": "Full-length order"})
    assert response.status_code == 302, response.context["form"].errors.as_text()
    assert owned.external_links.get().link.identifier == identifier


def test_new_link_refuses_an_https_address_with_uppercase_scheme(client, owned, agent, lis):
    """Adapted (coordinator, verification round): the resolved contract is a refusal with its
    reason on every path, never a server error; the input is kept and nothing is saved."""
    client.raise_request_exception = False
    client.force_login(agent)
    address = nc_url("record-link", owned.pk)
    data = record_input(
        lis,
        "SYN-ARCHIVE-45",
        expected_revision=owned.revision,
        url="HTTPS://lis.example.invalid/archive/45",
    )
    response = client.post(address, data)
    assert response.status_code == 200
    assert response.context["form"].errors["url"] == [
        "Start the address with https:// in lower case."
    ]
    assert not owned.external_links.exists()


def test_link_correction_on_its_own_page_reaches_each_carrier(
    client, owned, second, agent, tech, manager, plain_ticket, lis
):
    stored_address = f"{lis.base_url}orders/30"
    attachment, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=lis,
        record_type="order",
        identifier="SYN-ORDER-30",
        display_label="First label",
        url=stored_address,
    )
    for operator, carrier in ((agent, owned), (tech, second)):
        linked = link(
            operator,
            carrier,
            identifier="SYN-ORDER-30",
            display_label="Supplied label",
            url=f"{lis.base_url}another-path",
        )
        assert linked.link_id == attachment.link_id
        assert linked.link.url == stored_address
    revisions = tuple(fresh(c).revision for c in (owned, second, plain_ticket))
    client.force_login(manager)
    edit = reverse("link_records:link-edit", args=[attachment.link_id])
    form = client.get(edit).context["form"]
    corrected = f"{lis.base_url}orders/reissued/30"
    response = client.post(
        edit,
        {
            "display_label": "Reissued record",
            "url": corrected,
            "reason": "Archive moved.",
            "expected_revision": form["expected_revision"].value(),
        },
    )
    assert response.status_code == 302
    for carrier in (owned, second):
        response = client.get(nc_url("detail", carrier.pk))
        assert b"Reissued record" in response.content
        assert f'href="{corrected}"'.encode() in response.content
    ticket = client.get(reverse("desk:request-detail", args=[plain_ticket.pk]))
    assert b"Reissued record" in ticket.content
    assert f'href="{corrected}"'.encode() in ticket.content
    assert tuple(fresh(c).revision for c in (owned, second, plain_ticket)) == revisions


FORM_ACTIONS = ("record-link", "record-unlink", "relation-add", "relation-remove")
RECORD_CHANGES = ("closed", "reopened", "transferred", "linked", "unlinked")


def quality_action_form(action, nc, other, actor, system):
    """An address with its live removal target, if any, plus what the operator types."""
    if action == "record-link":
        return nc_url(action, nc.pk), {
            "reason": "Review the affected lot.",
            "system": str(system.pk),
            "record_type": "lot",
            "identifier": "LOT-REVIEW-28",
            "identifier_scheme": "printed lot",
            "display_label": "Lot on the receipt",
            "url": f"{system.base_url}lots/28",
            "role": "affected",
        }
    if action == "relation-add":
        return nc_url(action, nc.pk), relation_input(other)
    row = link(actor, nc) if action == "record-unlink" else relate(actor, nc, other)
    return nc_url(action, nc.pk, row.pk), {"reason": "Matched the wrong receipt."}


def quality_post_drawn(client, address, values):
    response = client.get(address)
    assert response.status_code == 200
    revision = drawn_revision(response)
    assert revision is not None
    if address.endswith("/close/"):
        values = {
            **hidden_fields(response),
            "confirm_username": response.wsgi_request.user.username,
            **values,
        }
    saved = client.post(address, {**values, "expected_revision": revision})
    assert saved.status_code == 302, saved.context["form"].errors if saved.context else saved
    return saved


def prepare_quality_intervention(transition, nc, owner):
    if transition in ("closed", "reopened"):
        ready_to_close(fresh(nc), owner)
    if transition == "unlinked":
        return link(owner, nc, identifier="LOT-REVIEW-INTERVENING")


def intervene_on_quality_record(transition, nc, new_owner, system, operator, removable):
    if transition in ("closed", "reopened"):
        quality_post_drawn(
            operator,
            nc_url("close", nc.pk),
            {"note": "Review complete.", "confirm_password": PASSWORD},
        )
        if transition == "reopened":
            quality_post_drawn(operator, nc_url("reopen", nc.pk), {"reason": "Another receipt."})
    elif transition == "transferred":
        quality_post_drawn(
            operator, nc_url("owner", nc.pk), {"owner": new_owner.pk, "reason": "Shift handoff."}
        )
    elif transition == "linked":
        quality_post_drawn(
            operator,
            nc_url("record-link", nc.pk),
            {
                "system": system.pk,
                "record_type": "lot",
                "identifier": "LOT-REVIEW-INTERVENING",
                "reason": "Include the lot just reviewed.",
                "role": "reviewed",
            },
        )
    elif transition == "unlinked":
        quality_post_drawn(
            operator, nc_url("record-unlink", nc.pk, removable.pk), {"reason": "Rechecked lot."}
        )
    else:
        raise ValueError(transition)


@pytest.mark.parametrize("action", FORM_ACTIONS)
@pytest.mark.parametrize("transition", RECORD_CHANGES)
def test_older_work_form_keeps_input_after_this_record_changes(
    action, transition, owned, second, agent, tech, lead, lis
):
    address, fields = quality_action_form(action, owned, second, agent, lis)
    removable = prepare_quality_intervention(transition, owned, agent)
    operator = browser_for(agent)
    supervisor = browser_for(lead)
    revision = drawn_revision(operator.get(address))
    assert revision == fresh(owned).revision
    intervene_on_quality_record(transition, owned, tech, lis, supervisor, removable)
    assert fresh(owned).revision > revision
    before = audit_state()
    refused = operator.post(address, {**fields, "expected_revision": revision})
    assert refused.status_code == 200
    assert services.STALE in refused.context["form"].non_field_errors()
    returned = PostedControls(refused).values
    assert {field: returned.get(field) for field in fields} == fields
    assert drawn_revision(refused) == revision
    assert audit_state() == before


@pytest.mark.parametrize("action", ("relation-add", "relation-remove"))
@pytest.mark.parametrize("transition", RECORD_CHANGES)
def test_partner_only_change_allows_form_drawn_on_the_open_origin(
    action, transition, owned, second, agent, tech, lead, lis
):
    address, fields = quality_action_form(action, owned, second, agent, lis)
    removable = prepare_quality_intervention(transition, second, tech)
    operator = browser_for(agent)
    supervisor = browser_for(lead)
    revision = drawn_revision(operator.get(address))
    intervene_on_quality_record(transition, second, lead, lis, supervisor, removable)
    partner_before = fresh(second)
    assert fresh(owned).revision == revision
    saved = operator.post(address, {**fields, "expected_revision": revision})
    assert saved.status_code == 302
    assert Relation.objects.filter(removed_at__isnull=True).exists() == (action == "relation-add")
    assert fresh(owned).revision == revision + 1
    partner_after = fresh(second)
    assert partner_after.revision == partner_before.revision + 1
    assert (partner_after.owner_id, partner_after.status) == (
        partner_before.owner_id,
        partner_before.status,
    )


@pytest.mark.parametrize("action", FORM_ACTIONS)
def test_timed_out_work_form_restores_real_controls_at_the_original_revision(
    action, owned, second, agent, tech, lead, lis
):
    address, fields = quality_action_form(action, owned, second, agent, lis)
    operator, previous = kept_then_signed_in(agent, address, fields)
    supervisor = browser_for(lead)
    intervene_on_quality_record("transferred", owned, tech, lis, supervisor, None)
    restored = operator.get(address)
    assert restored.status_code == 200 and CHANGED in restored.text
    returned = PostedControls(restored).values
    assert {field: returned.get(field) for field in fields} == fields
    assert int(returned["expected_revision"]) == previous["v"] < fresh(owned).revision
    before = audit_state()
    refused = operator.post(address, returned)
    assert refused.status_code == 200
    assert services.STALE in refused.context["form"].non_field_errors()
    assert audit_state() == before


@pytest.mark.parametrize("change", ("inactive", "new_host"))
def test_link_form_uses_the_system_configuration_in_force_at_submit(
    change, owned, second, agent, admin, lis
):
    address, fields = quality_action_form("record-link", owned, second, agent, lis)
    operator = browser_for(agent)
    revision = drawn_revision(operator.get(address))
    updates = (
        {"is_active": False}
        if change == "inactive"
        else {"base_url": "https://new.example.invalid/"}
    )
    link_services.update_system(
        actor=admin,
        system_id=lis.pk,
        expected_revision=lis.revision,
        reason="System maintenance.",
        **updates,
    )
    response = operator.post(address, {**fields, "expected_revision": revision})
    assert response.status_code == 200
    assert ("system" if change == "inactive" else "url") in response.context["form"].errors
    assert PostedControls(response).values["identifier"] == fields["identifier"]
    assert fresh(owned).revision == revision and not ExternalLink.objects.exists()
    if change == "new_host":
        saved = operator.post(
            address,
            {**fields, "url": "https://new.example.invalid/lots/28", "expected_revision": revision},
        )
        assert saved.status_code == 302
        assert ExternalLink.objects.get().link.url == "https://new.example.invalid/lots/28"


@pytest.mark.parametrize("target", ("unknown", "origin"))
def test_mistyped_partner_on_an_old_form_tells_the_operator_to_reload(
    target, owned, agent, lead, lis
):
    owner_client = browser_for(agent)
    address = nc_url("relation-add", owned.pk)
    revision = drawn_revision(owner_client.get(address))
    supervisor = browser_for(lead)
    intervene_on_quality_record("linked", owned, None, lis, supervisor, None)
    other = "NC-999999" if target == "unknown" else owned.number
    before = audit_state()
    refused = owner_client.post(
        address,
        {
            "reason": "These incidents concern the same process.",
            "other": other,
            "relation": "related",
            "expected_revision": revision,
        },
    )
    assert refused.status_code == 200
    assert drawn_revision(refused) == revision < fresh(owned).revision
    assert PostedControls(refused).values["other"] == other
    assert audit_state() == before
    assert services.STALE in refused.context["form"].non_field_errors()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commits", ["before-the-read", "after-the-read"])
def test_both_owners_submitting_the_same_removal_keep_the_second_reason(
    owned, second, agent, tech, monkeypatch, commits
):
    """Adapted (coordinator): the form now reads the link and its record in one statement
    (selectors.related_record), so the pause is placed before or after that reading. Committed
    before it, the form says the link is gone; after it, the service refuses the page as stale.
    Either way the second reason is kept on the form."""

    row = relate(agent, owned, second)
    first_client, second_client = browser_for(agent), browser_for(tech)
    first_address = nc_url("relation-remove", owned.pk, row.pk)
    second_address = nc_url("relation-remove", second.pk, row.pk)
    revisions = (
        drawn_revision(first_client.get(first_address)),
        drawn_revision(second_client.get(second_address)),
    )
    assert revisions == (fresh(owned).revision, fresh(second).revision)
    origin_read = threading.Event()
    opposite_committed = threading.Event()
    actual_read = selectors.related_record

    def pause_around_the_read(user, pk, *args, **kwargs):
        if pk != owned.pk:
            return actual_read(user, pk, *args, **kwargs)
        if commits == "before-the-read":
            origin_read.set()
            assert opposite_committed.wait(15)
            return actual_read(user, pk, *args, **kwargs)
        found = actual_read(user, pk, *args, **kwargs)
        origin_read.set()
        assert opposite_committed.wait(15)
        return found

    monkeypatch.setattr(selectors, "related_record", pause_around_the_read)
    held_reason = "After checking the second receipt."

    def submit_first():
        try:
            return first_client.post(
                first_address, {"reason": held_reason, "expected_revision": revisions[0]}
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(submit_first)
        try:
            assert origin_read.wait(15)
            winner = second_client.post(
                second_address,
                {"reason": "Reviewed on the later record.", "expected_revision": revisions[1]},
            )
            assert winner.status_code == 302
        finally:
            opposite_committed.set()
        refused = pending.result(timeout=20)
    assert fresh(row).removal_reason == "Reviewed on the later record."
    assert (fresh(owned).revision, fresh(second).revision) == (revisions[0] + 1, revisions[1] + 1)
    assert refused.status_code == 200
    expected = (
        "These nonconformances are no longer linked."
        if commits == "before-the-read"
        else services.STALE
    )
    assert expected in refused.text
    assert PostedControls(refused).values["reason"] == held_reason


@pytest.fixture
def race_pair(module_on, lead, agent, tech):
    return (
        raise_record(lead, title="Earlier synthetic quality record", owner=agent),
        raise_record(lead, title="Later synthetic quality record", owner=tech),
    )


@pytest.fixture
def race_system(db):
    return ExternalSystem.objects.create(
        key="review-orders",
        name="Synthetic order register",
        base_url="https://orders.example.invalid/",
    )


def while_uncommitted(first, second):
    """Hold the first normal write until PostgreSQL confirms the second is waiting on it."""
    waiter = Future()

    def write_in_other_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '15s'")
                cursor.execute("SELECT pg_backend_pid()")
                waiter.set_result(cursor.fetchone()[0])
            try:
                return second()
            except ValidationError as refused:
                return refused
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            committed = first()
            writing = pool.submit(write_in_other_connection)
            pid = waiter.result(timeout=10)
            deadline = monotonic() + 10
            with connection.cursor() as cursor:
                while monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    if writing.done():
                        pytest.fail(f"Second write ended before waiting: {writing.result()!r}")
                    sleep(0.01)
                else:
                    pytest.fail("PostgreSQL did not observe the second writer waiting on the first")
        return committed, writing.result(timeout=20)


def relation_from(actor, record, other):
    return services.add_relation(
        reason="Both incidents concern the same process.",
        actor=actor,
        nc=record,
        expected_revision=record.revision,
        other=other,
        relation="related",
    )


@pytest.mark.django_db(transaction=True)
def test_opposite_record_waits_for_relation_removal_before_relinking(race_pair, agent, tech):
    earlier, later = race_pair
    row = relation_from(agent, earlier, later)
    earlier, later = fresh(earlier), fresh(later)

    def remove():
        return services.remove_relation(
            actor=agent,
            nc=earlier,
            expected_revision=earlier.revision,
            relation=row,
            reason="Different incidents",
        )

    _, refused = while_uncommitted(remove, lambda: relation_from(tech, later, earlier))
    assert isinstance(refused, ValidationError) and refused.messages == [services.STALE]
    assert fresh(row).removal_reason == "Different incidents"
    assert Relation.objects.count() == 1
    assert fresh(earlier).revision == earlier.revision + 1
    assert fresh(later).revision == later.revision + 1
    assert AuditEvent.objects.filter(action="nonconformance.relation_removed").count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("close_first", [True, False], ids=["close-first", "remove-first"])
@pytest.mark.parametrize("which", ["origin", "other"])
def test_relation_removal_and_closing_either_record_serialize(
    race_pair, lead, agent, which, close_first
):
    origin, other = race_pair
    row = relation_from(agent, origin, other)
    target = fresh(origin if which == "origin" else other)
    target = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=lead,
        nc=target,
        expected_revision=target.revision,
        status=Status.VERIFICATION,
    )
    target = services.record_impact(
        reason="Document the results review.",
        actor=lead,
        nc=target,
        expected_revision=target.revision,
        impact="none",
        impact_assessment="Checked the synthetic orders.",
    )
    target = services.record_effectiveness(
        actor=lead,
        nc=target,
        expected_revision=target.revision,
        result="effective",
        note="Checked the correction.",
    )
    capa_services.record_no_capa(
        actor=lead,
        nc=target,
        expected_revision=target.revision,
        note="No CAPA needed: synthetic example.",
    )
    target = fresh(target)
    origin, other = fresh(origin), fresh(other)

    def remove():
        return services.remove_relation(
            actor=agent,
            nc=origin,
            expected_revision=origin.revision,
            relation=row,
            reason="Separate events",
        )

    def close_record():
        return services.close(
            actor=lead,
            nc=target,
            expected_revision=target.revision,
            note="Reviewed and closed.",
        )

    _, result = (
        while_uncommitted(close_record, remove)
        if close_first
        else while_uncommitted(remove, close_record)
    )
    removed = not close_first or which == "other"
    if close_first and which == "other":
        assert isinstance(result, Relation)
    else:
        assert isinstance(result, ValidationError) and result.messages == [services.STALE]
    assert (fresh(row).removed_at is not None) == removed
    assert (fresh(target).status == Status.CLOSED) == close_first
    assert fresh(origin).revision == origin.revision + int(removed) + int(
        close_first and which == "origin"
    )
    assert fresh(other).revision == other.revision + int(removed) + int(
        close_first and which == "other"
    )
    assert AuditEvent.objects.filter(action="nonconformance.closed").count() == int(close_first)
    assert AuditEvent.objects.filter(action="nonconformance.relation_removed").count() == 2 * int(
        removed
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first_carrier", ["ticket", "quality"])
def test_simultaneous_ticket_and_quality_links_share_the_first_label(
    race_pair, race_system, agent, plain_ticket, first_carrier
):
    nc, _ = race_pair
    fields = dict(
        system=race_system,
        record_type="order",
        identifier_scheme="placer",
        identifier="ORD-SYN-PAIR",
    )

    def ticket_link():
        attachment, _ = link_services.add_link(
            actor=agent, request_id=plain_ticket.pk, display_label="ticket", **fields
        )
        return attachment

    def quality_link():
        return services.link_record(
            reason="Include the record reviewed.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            role="involved",
            display_label="quality",
            **fields,
        )

    first, second = (
        while_uncommitted(ticket_link, quality_link)
        if first_carrier == "ticket"
        else (while_uncommitted(quality_link, ticket_link))
    )
    assert first.link_id == second.link_id
    assert ExternalRecordLink.objects.get().display_label == first_carrier
    assert fresh(plain_ticket).revision == plain_ticket.revision + 1
    assert fresh(nc).revision == nc.revision + 1
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["ticket", "external"])
def test_pair_waits_for_other_record_changing_its_links(
    race_pair, race_system, agent, tech, plain_ticket, kind
):
    origin, other = race_pair

    def change_other():
        if kind == "ticket":
            return services.link_ticket(
                reason="The ticket reports the same incident.",
                actor=tech,
                nc=other,
                expected_revision=other.revision,
                request=plain_ticket,
            )
        return services.link_record(
            reason="Include the record reviewed.",
            actor=tech,
            nc=other,
            expected_revision=other.revision,
            role="involved",
            system=race_system,
            record_type="order",
            identifier="ORD-SYN-SHARED",
        )

    _, row = while_uncommitted(change_other, lambda: relation_from(agent, origin, other))
    assert (row.earlier_id, row.later_id) == (origin.pk, other.pk)
    assert fresh(origin).revision == origin.revision + 1
    assert fresh(other).revision == other.revision + 2
    assert AuditEvent.objects.filter(action="nonconformance.relation_added").count() == 2


@pytest.mark.django_db
def test_long_existing_ticket_identifier_reuses_its_short_label_without_retyping_it(
    race_pair, race_system, agent, plain_ticket, client
):
    nc, _ = race_pair
    identifier = "SYN-" + "A" * 196
    previous, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=race_system,
        record_type="order",
        identifier=identifier,
        display_label="Order from the ticket",
    )
    client.force_login(agent)
    url = reverse("nonconformance:record-link", args=[nc.pk])
    form = client.get(url).context["form"]
    response = client.post(
        url,
        {
            "reason": "Link the supporting records.",
            "expected_revision": form["expected_revision"].value(),
            "system": race_system.pk,
            "record_type": "order",
            "identifier": identifier,
            "role": "reviewed",
        },
    )
    assert response.status_code == 302, response.context["form"].errors.as_text()
    row = ExternalLink.objects.get(nonconformance=nc)
    assert row.link_id == previous.link_id
    assert row.link.display_label == "Order from the ticket"


@pytest.mark.django_db
def test_shared_label_correction_reaches_both_records_and_preserves_case_exact_search(
    race_pair, race_system, lead, tech, client
):
    identifier = "ORD-%_77"
    for nc in race_pair:
        services.link_record(
            reason="Include the record reviewed.",
            actor=lead,
            nc=nc,
            expected_revision=nc.revision,
            system=race_system,
            record_type="order",
            identifier=identifier,
            display_label="First label",
            role="involved",
        )
    shared = ExternalRecordLink.objects.get()
    revisions = [fresh(nc).revision for nc in race_pair]
    link_services.update_link(
        actor=tech,
        link_id=shared.pk,
        expected_revision=shared.revision,
        display_label="Corrected synthetic order",
        url=race_system.base_url + "order/77",
        reason="Corrected order description",
    )
    client.force_login(tech)
    for nc, revision in zip(race_pair, revisions, strict=True):
        body = client.get(reverse("nonconformance:detail", args=[nc.pk])).content.decode()
        assert "Corrected synthetic order" in body
        assert "First label" not in body
        assert race_system.base_url + "order/77" in body
        assert fresh(nc).revision == revision
    records = selectors.staff_nonconformances(tech)
    assert set(selectors.matching(records, identifier.lower())) == set(race_pair)
    assert not selectors.matching(records, "ord-77").exists()
    assert not selectors.matching(records, "Corrected synthetic order").exists()
    assert not selectors.matching(records, "ord-%").exists()


@pytest.mark.django_db(transaction=True)
def test_opposite_page_addition_waits_then_refuses_the_older_revision(race_pair, agent, tech):
    earlier, later = race_pair
    row, refused = while_uncommitted(
        lambda: relation_from(tech, later, earlier),
        lambda: relation_from(agent, earlier, later),
    )
    assert isinstance(refused, ValidationError) and refused.messages == [services.STALE]
    assert Relation.objects.get() == row
    assert fresh(earlier).revision == earlier.revision + 1
    assert fresh(later).revision == later.revision + 1
    assert set(
        AuditEvent.objects.filter(action="nonconformance.relation_added").values_list(
            "object_id", "actor_id"
        )
    ) == {(str(earlier.pk), tech.pk), (str(later.pk), tech.pk)}


def test_record_events_and_both_histories_survive_removal_and_label_correction(
    client, owned, second, agent, tech, lis
):
    row = link(agent, owned, display_label="First tube label", url=f"{lis.base_url}tube/7")
    relation = relate(tech, second, owned, services.RECURRENCE_OF)
    services.unlink_record(
        actor=agent,
        nc=owned,
        expected_revision=fresh(owned).revision,
        external_link=row,
        reason="Entry reconciled",
    )
    services.remove_relation(
        actor=tech,
        nc=second,
        expected_revision=fresh(second).revision,
        relation=relation,
        reason="Investigations distinguished",
    )
    snapshots = (fresh(owned).revision, fresh(second).revision)
    link_services.update_link(
        actor=tech,
        link_id=row.link_id,
        expected_revision=row.link.revision,
        display_label="Corrected tube label",
        url=f"{lis.base_url}tube/9",
        reason="Label and location corrected",
    )
    assert (fresh(owned).revision, fresh(second).revision) == snapshots

    external_values = {
        "external_link_id": row.pk,
        "link": str(row.link_id),
        "record_type": "order",
        "role": "reviewed",
    }
    related_values = {
        "relation_id": relation.pk,
        "earlier_id": owned.pk,
        "later_id": second.pk,
        "kind": "recurrence",
    }
    client.force_login(tech)
    for nc, direction in (
        (owned, f"Recurred in {second.number}"),
        (second, f"Recurrence of {owned.number}"),
    ):
        events = AuditEvent.objects.filter(
            object_type="nonconformance.nonconformance", object_id=str(nc.pk)
        )
        expected = {
            "relation_added": (
                {},
                related_values,
                tech,
                "Both incidents concern the same process.",
            ),
            "relation_removed": (related_values, {}, tech, "Investigations distinguished"),
        }
        if nc == owned:
            expected.update(
                record_linked=({}, external_values, agent, "Include the record reviewed."),
                record_unlinked=(external_values, {}, agent, "Entry reconciled"),
            )
        for action, state in expected.items():
            event = events.get(action=f"nonconformance.{action}")
            assert (event.before, event.after, event.actor, event.reason) == state

        response = client.get(reverse("nonconformance:detail", args=[nc.pk]))
        assert response.status_code == 200
        history = {item["title"]: item for item in response.context["history"]}
        assert history["Nonconformance linked"]["detail"] == direction
        removal = history["Linked nonconformance removed"]
        assert (removal["detail"], removal["reason"]) == (direction, "Investigations distinguished")
        if nc == owned:
            for title in ("Record linked", "Linked record removed"):
                assert (
                    history[title]["detail"]
                    == "Order Corrected tube label (Reviewed, not affected)"
                )
            assert history["Linked record removed"]["reason"] == "Entry reconciled"


def test_second_relation_event_failure_rolls_back_both_records_and_the_relation(
    owned, second, agent, monkeypatch
):
    written = []
    original = services.record_event
    revisions = (fresh(owned).revision, fresh(second).revision)

    def refuse_second(**kwargs):
        if kwargs["action"] == "nonconformance.relation_added":
            written.append(kwargs["obj"].pk)
            if len(written) == 2:
                raise DatabaseError("Synthetic event writer unavailable")
        return original(**kwargs)

    monkeypatch.setattr(services, "record_event", refuse_second)
    with pytest.raises(DatabaseError, match="Synthetic event writer unavailable"):
        relate(agent, owned, second)
    assert written == [owned.pk, second.pk]
    assert not Relation.objects.exists()
    assert not AuditEvent.objects.filter(action="nonconformance.relation_added").exists()
    assert (fresh(owned).revision, fresh(second).revision) == revisions


@pytest.mark.parametrize("record_type", ["patient", "participant", "donor"])
def test_installed_trigger_refuses_each_person_record_type(owned, agent, lis, record_type):
    reference = ExternalRecordLink.objects.create(
        system=lis,
        record_type=record_type,
        is_person=True,
        identifier="SYNTHETIC-REFERENCE",
        display_label="Synthetic masked label",
        created_by=agent,
    )
    with pytest.raises(DatabaseError, match="Quality records take no person-level links"):
        with transaction.atomic():
            ExternalLink.objects.create(
                nonconformance=owned, link=reference, role="involved", added_by=agent
            )
    assert not ExternalLink.objects.filter(nonconformance=owned).exists()


def test_shared_record_classification_has_database_protection_for_quality_carriers():
    """Inspect the installed schema for enforcement when the referenced row changes.

    PostgreSQL checks the child foreign key on changes to the referenced key. A foreign key on
    the UUID alone does not guard a change to the classification. A user-defined UPDATE trigger
    on the referenced table could also maintain the invariant. This is a read-only schema check.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT t.tgname
            FROM pg_trigger t
            WHERE t.tgrelid = 'links_externalrecordlink'::regclass
              AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A') AND t.tgtype & 16 <> 0
            """
        )
        update_triggers = [name for (name,) in cursor.fetchall()]
        cursor.execute(
            """
            SELECT a.attname
            FROM pg_constraint c
            JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = ANY(c.confkey)
            WHERE c.contype = 'f' AND c.conrelid = 'nonconformance_externallink'::regclass
              AND c.confrelid = 'links_externalrecordlink'::regclass
            """
        )
        referenced_columns = {name for (name,) in cursor.fetchall()}

    assert update_triggers or referenced_columns.intersection({"record_type", "is_person"}), (
        f"Shared-row UPDATE triggers: {update_triggers}; referenced columns: {referenced_columns}"
    )


@pytest.mark.parametrize("only_row_kind", ["linked record", "related nonconformance"])
@pytest.mark.parametrize("removed", [False, True], ids=["current", "removed"])
def test_populated_0003_refuses_reversal_and_retains_each_history(
    owned, second, agent, only_row_kind, removed
):
    if only_row_kind == "linked record":
        row = link(agent, owned)
        guard_message = "Linked records of a nonconformance"
        if removed:
            services.unlink_record(
                actor=agent,
                nc=owned,
                expected_revision=fresh(owned).revision,
                external_link=row,
                reason="Synthetic correction",
            )
    else:
        row = relate(agent, owned, second)
        guard_message = "Links between nonconformances"
        if removed:
            services.remove_relation(
                actor=agent,
                nc=owned,
                expected_revision=fresh(owned).revision,
                relation=row,
                reason="Synthetic correction",
            )
    rows = type(row).objects.filter(pk=row.pk)
    original = rows.values().get()
    with pytest.raises(DatabaseError, match="Linked records exist"), transaction.atomic():
        # Reversing 0005 first alters tables this test's rows still hold deferred triggers on.
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0002_files")])
    assert ("nonconformance", "0003_links_and_relations") in MigrationRecorder(
        connection
    ).applied_migrations()
    with pytest.raises(DatabaseError, match=guard_message), transaction.atomic():
        rows.delete()
    with pytest.raises(DatabaseError, match=guard_message), transaction.atomic():
        rows.update(removal_reason="Later wording")
    assert rows.values().get() == original


@pytest.mark.django_db(transaction=True)
def test_upgrade_from_0002_preserves_file_contents_and_existing_quality_history(owned, agent):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    # Write the file before downgrading. The current service reads all the record's
    # children, including links whose tables do not yet exist at 0002.
    file = add_files(agent, owned)[0]

    def original_values():
        return (
            previous.objects.values().get(pk=owned.pk),
            RecordFile.objects.values().get(pk=file.pk),
            bytes(RecordFileBlob.objects.get(file_id=file.pk).data),
            list(AuditEvent.objects.order_by("pk").values()),
        )

    try:
        old = MigrationExecutor(connection).migrate([("nonconformance", "0002_files")])
        assert ExternalLink._meta.db_table not in connection.introspection.table_names()
        # Compare every field that existed before performing laboratories were recorded.
        previous = old.apps.get_model("nonconformance", "Nonconformance")
        original = original_values()
        assert original[2] and original[3]
    finally:
        MigrationExecutor(connection).migrate(leaves)
    assert original_values() == original
    assert Nonconformance.objects.get(pk=owned.pk).laboratory_id is None
    assert not ExternalLink.objects.exists() and not Relation.objects.exists()
    system = ExternalSystem.objects.get_or_create(key="review", defaults={"name": "Review"})[0]
    assert link(agent, owned, system=system).nonconformance_id == owned.pk


def test_seed_twice_keeps_shared_order_and_reset_replaces_removed_links(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    output = StringIO()
    call_command("seed_demo", stdout=output)
    tracked = (ExternalLink, Relation, ExternalRecordLink, AuditEvent)

    def snapshot():
        return [list(model.objects.order_by("pk").values()) for model in tracked]

    first = snapshot()
    call_command("seed_demo", stdout=output)
    assert snapshot() == first

    [row] = ExternalLink.objects.filter(link__identifier="ORD-TEST-000042")
    assert LinkAttachment.objects.filter(
        link_id=row.link_id, request__isnull=False, removed_at__isnull=True
    ).exists()
    nc = row.nonconformance
    services.unlink_record(
        actor=nc.owner,
        nc=nc,
        expected_revision=nc.revision,
        external_link=row,
        reason="Demonstration correction",
    )
    services.remove_relation(
        actor=nc.owner,
        nc=nc,
        expected_revision=fresh(nc).revision,
        relation=Relation.objects.get(),
        reason="Demonstration correction",
    )
    call_command("reset_demo", interactive=False, stdout=output)
    assert set(ExternalLink.objects.values_list("nonconformance__number", "link__identifier")) == {
        ("NC-000001", "ACC-TEST-000301"),
        ("NC-000002", "ORD-TEST-000042"),
        ("NC-000003", "RPT-TEST-000210"),
    }
    assert ExternalLink.objects.count() == 3 and not ExternalLink.objects.exclude(removed_at=None)
    relation = Relation.objects.get()
    assert (relation.earlier.number, relation.later.number) == ("NC-000002", "NC-000003")
    assert relation.removed_at is None
    restored = ExternalLink.objects.get(link__identifier="ORD-TEST-000042")
    assert LinkAttachment.objects.filter(link_id=restored.link_id, request__isnull=False).exists()
    assert not AuditEvent.objects.filter(reason="Demonstration correction").exists()


def test_recurrence_refusal_agrees_with_the_raised_dates_in_the_demo(client, monkeypatch):
    # In this week's demonstration the late-results complaint is raised several days after
    # the former-contact complaint. The operator can still change their link from the open one.
    from datetime import UTC, datetime
    from unittest.mock import patch

    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    with patch("django.utils.timezone.now", return_value=datetime(2026, 12, 2, 5, tzinfo=UTC)):
        call_command("seed_demo", stdout=StringIO())
    pair = Relation.objects.select_related("earlier__owner", "later").get()
    origin, other = pair.earlier, pair.later
    client.force_login(origin.owner)
    remove = nc_url("relation-remove", origin.pk, pair.pk)
    response = client.post(
        remove,
        {"reason": "Review the recurrence classification.", "expected_revision": origin.revision},
    )
    assert response.status_code == 302
    add = nc_url("relation-add", origin.pk)
    revision = drawn_revision(client.get(add))
    response = client.post(
        add,
        {
            "reason": "These incidents concern the same process.",
            "expected_revision": revision,
            "relation": "recurrence_of",
            "other": other.number,
        },
    )
    # Number order decides the refusal. Any additional claim about calendar order must be true.
    assert response.status_code == 200
    assert not Relation.objects.filter(removed_at__isnull=True).exists()
    message = " ".join(response.context["form"].errors["relation"])
    assert other.number in message
    assert "was raised after" not in message or other.raised_at > origin.raised_at, (
        origin.number,
        origin.raised_at,
        other.number,
        other.raised_at,
        message,
    )


@pytest.mark.parametrize("audience", AUDIENCE)
@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_missing_and_retired_form_targets_by_account(
    client, request, audience, enabled, agent, lead, owned, second, lis
):
    current = link(agent, owned)
    current_pair = relate(agent, owned, second)
    third = raise_record(lead, title="Courier manifest review")
    retired = link(agent, owned, identifier="SYN-RETIRED-REF")
    retired_pair = relate(agent, owned, third)
    services.unlink_record(
        actor=agent,
        nc=owned,
        external_link=retired,
        reason="Other delivery.",
        expected_revision=fresh(owned).revision,
    )
    services.remove_relation(
        actor=agent,
        nc=owned,
        relation=retired_pair,
        reason="Independent incidents.",
        expected_revision=fresh(owned).revision,
    )
    LabModule.objects.filter(key="nonconformance").update(is_enabled=enabled)
    sign_in_as(client, request, audience)
    expected = 404
    if enabled and audience in {"anonymous", "inactive", "job"}:
        expected = 302
    elif enabled and audience in {"no_role", "portal"}:
        expected = 403
    missing_record = third.pk + 1
    origin_revision = fresh(owned).revision
    reason = {"reason": "Reviewed delivery details.", "expected_revision": origin_revision}
    for address, payload in (
        (
            nc_url("record-unlink", third.pk, current.pk),
            {**reason, "expected_revision": fresh(third).revision},
        ),
        (
            nc_url("relation-remove", third.pk, current_pair.pk),
            {**reason, "expected_revision": fresh(third).revision},
        ),
        (nc_url("record-unlink", owned.pk, retired.pk), reason),
        (nc_url("relation-remove", owned.pk, retired_pair.pk), reason),
        (nc_url("record-unlink", owned.pk, retired.pk + 1), reason),
        (nc_url("relation-remove", owned.pk, retired_pair.pk + 1), reason),
        (
            nc_url("record-link", missing_record),
            record_input(lis, "SYN-REVIEW-40", expected_revision=1),
        ),
        (
            nc_url("relation-add", missing_record),
            {
                "reason": "These incidents concern the same process.",
                "relation": "related",
                "other": second.number,
                "expected_revision": 1,
            },
        ),
    ):
        assert client.get(address).status_code == expected
        assert client.head(address).status_code == expected
        response = client.post(address, payload)
        assert response.status_code == expected
        if expected == 302:
            assert response.url.startswith(reverse("account_login"))
    assert fresh(owned).revision == origin_revision
    assert fresh(current).removed_at is None
    assert fresh(current_pair).removed_at is None
