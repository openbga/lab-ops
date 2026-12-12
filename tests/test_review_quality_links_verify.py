"""Verification of quality-link fixes using synthetic records and ordinary operator forms."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from django.conf import settings
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import AuditEvent
from links import services as link_services
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from nonconformance import selectors, services, views
from nonconformance.models import ExternalLink, Nonconformance, RecordFile, RecordFileBlob, Relation
from nonconformance.tests.conftest import admin as admin
from nonconformance.tests.conftest import agent as agent
from nonconformance.tests.conftest import clinic as clinic
from nonconformance.tests.conftest import group as group
from nonconformance.tests.conftest import lead as lead
from nonconformance.tests.conftest import make_user as make_user
from nonconformance.tests.conftest import module_on as module_on
from nonconformance.tests.conftest import plain_category as plain_category
from nonconformance.tests.conftest import plain_ticket as plain_ticket
from nonconformance.tests.conftest import quick_password_hasher as quick_password_hasher
from nonconformance.tests.conftest import tech as tech
from nonconformance.tests.test_files import add as add_files
from nonconformance.tests.test_kept_typing import browser_for, drawn_revision
from nonconformance.tests.test_links import audit_state, fresh, link, main, nc_url, relate
from nonconformance.tests.test_links import lis as lis
from nonconformance.tests.test_links import owned as owned
from nonconformance.tests.test_links import second as second
from tests.test_review_quality_links import (
    PostedControls,
    quality_post_drawn,
    record_input,
    relation_input,
)
from tests.test_review_quality_links import race_system as race_system

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("size", [119, 120, 121, 200])
def test_quality_form_empty_label_at_the_storage_boundary(client, agent, owned, lis, size):
    """Adapted (coordinator, confirmation round): an empty label is the identifier when it fits;
    a new link with a longer identifier asks for a label, keeping the input."""
    identifier = "LOT-" + "0" * (size - 5) + "A"
    client.force_login(agent)
    form_url = nc_url("record-link", owned.pk)
    revision = client.get(form_url).context["form"]["expected_revision"].value()
    saved = client.post(form_url, record_input(lis, identifier, expected_revision=revision))
    if size > 120:
        assert saved.status_code == 200
        assert saved.context["form"].errors["display_label"] == [
            "Give a label of up to 120 characters: the identifier is longer than a label holds."
        ]
        assert saved.context["form"]["identifier"].value() == identifier
        assert not owned.external_links.exists()
        return
    assert saved.status_code == 302
    row = owned.external_links.get()
    assert row.link.identifier == identifier
    assert row.link.display_label == identifier
    event = AuditEvent.objects.get(object_id=str(row.link_id), action="external_link.created")
    assert (event.after["identifier"], event.after["display_label"]) == (identifier, identifier)


@pytest.mark.parametrize("size", [120, 121])
def test_quality_form_new_record_respects_explicit_label_limit(client, agent, owned, lis, size):
    label = "L" * size
    client.force_login(agent)
    address = nc_url("record-link", owned.pk)
    revision = client.get(address).context["form"]["expected_revision"].value()
    response = client.post(
        address, record_input(lis, "ORDER-SYN-1", display_label=label, expected_revision=revision)
    )
    if size == 120:
        assert response.status_code == 302
        assert owned.external_links.get().link.display_label == label
    else:
        assert response.status_code == 200
        assert "display_label" in response.context["form"].errors
        assert response.context["form"]["display_label"].value() == label
        assert not owned.external_links.exists()
        assert not ExternalRecordLink.objects.filter(identifier="ORDER-SYN-1").exists()
        assert fresh(owned).revision == revision


def test_quality_form_reuses_stored_metadata_for_same_key_only(
    client, agent, owned, lis, plain_ticket
):
    """Adapted (coordinator): the resolved contract, shared with the ticket and organization
    forms, is that a typed label and address are checked, then not used when the link exists. An
    address off the system's host is refused for the same key too; a valid one is not used."""
    from links import services as link_services

    attachment, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=lis,
        record_type="order",
        identifier_scheme="archive",
        identifier="SYN-ORD-30",
        display_label="Archive label",
        url=f"{lis.base_url}orders/30",
    )
    client.force_login(agent)
    address = nc_url("record-link", owned.pk)
    form = client.get(address).context["form"]
    data = record_input(
        lis,
        "SYN-ORD-30",
        display_label="L" * 120,
        url="https://former.example.invalid/orders/30",
        expected_revision=form["expected_revision"].value(),
    )
    for scheme in ("replacement", "archive"):
        refused = client.post(address, {**data, "identifier_scheme": scheme})
        assert refused.status_code == 200
        assert "url" in refused.context["form"].errors
        assert not owned.external_links.exists()
    reused = client.post(
        address, {**data, "identifier_scheme": "archive", "url": f"{lis.base_url}orders/other"}
    )
    assert reused.status_code == 302
    row = owned.external_links.get()
    assert row.link_id == attachment.link_id
    assert (row.link.display_label, row.link.url) == ("Archive label", f"{lis.base_url}orders/30")
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1


@pytest.mark.parametrize("carrier", ["ticket", "organization"])
@pytest.mark.parametrize("existing", [True, False], ids=["shared-quality-link", "new"])
def test_long_identifier_with_optional_label_on_other_carrier_forms(
    client, owned, agent, lis, plain_ticket, clinic, carrier, existing
):
    """Adapted (coordinator, confirmation round): one rule on every carrier's form. Reusing a link
    with a long identifier needs no label; a new one asks for a label, keeping the input."""
    identifier = "ORDER-" + "0" * 193 + "B"
    previous = (
        link(agent, owned, identifier=identifier, display_label="Synthetic long order")
        if existing
        else None
    )
    client.force_login(agent)
    if carrier == "ticket":
        address = reverse("link_records:request-link-add", args=[plain_ticket.pk])
        revision = {"expected_revision": client.get(address).context["ticket_revision"]}
        attachments = LinkAttachment.objects.filter(request=plain_ticket)
    else:
        address = reverse("link_records:client-link-add", args=[clinic.pk])
        revision = {}
        attachments = LinkAttachment.objects.filter(client=clinic)
    form = client.get(address).context["form"]
    assert not form.fields["display_label"].required
    assert form.fields["identifier"].max_length == len(identifier)
    saved = client.post(
        address,
        {
            "reason": "Link the supporting records.",
            "system": lis.pk,
            "record_type": "order",
            "identifier": identifier,
            "role": "related",
            **revision,
        },
    )
    if not existing:
        assert saved.status_code == 200
        assert saved.context["form"].errors["display_label"] == [
            "Give a label of up to 120 characters: the identifier is longer than a label holds."
        ]
        assert saved.context["form"]["identifier"].value() == identifier
        assert not attachments.exists()
        return
    assert saved.status_code == 302, saved.context["form"].errors.as_text()
    result = attachments.get()
    assert result.link_id == previous.link_id
    assert result.link.display_label == "Synthetic long order"


@pytest.mark.parametrize("carrier", ["ticket", "organization"])
def test_existing_quality_link_keeps_its_address_on_other_carrier_forms(
    client, owned, agent, lis, plain_ticket, clinic, carrier
):
    """Adapted (coordinator): a typed address is checked, then not used when the link exists, on
    every carrier's form (the help says so). Off the system's host it is refused; on it, the link
    is reused with its stored address."""
    previous = link(
        agent,
        owned,
        identifier="ORDER-REF-12",
        display_label="Registry order",
        url=f"{lis.base_url}orders/12",
    )
    client.force_login(agent)
    if carrier == "ticket":
        address = reverse("link_records:request-link-add", args=[plain_ticket.pk])
        revision = {"expected_revision": client.get(address).context["ticket_revision"]}
        attachments = LinkAttachment.objects.filter(request=plain_ticket)
    else:
        address = reverse("link_records:client-link-add", args=[clinic.pk])
        revision = {}
        attachments = LinkAttachment.objects.filter(client=clinic)
    posted = {
        "reason": "Link the supporting records.",
        "system": lis.pk,
        "record_type": "order",
        "identifier": previous.link.identifier,
        "role": "related",
        **revision,
    }
    refused = client.post(address, {**posted, "url": "https://former.example.invalid/orders/12"})
    assert refused.status_code == 200 and "url" in refused.context["form"].errors
    assert not attachments.exists()
    saved = client.post(address, {**posted, "url": f"{lis.base_url}orders/12-elsewhere"})
    assert saved.status_code == 302, saved.context["form"].errors.as_text()
    assert attachments.get().link_id == previous.link_id
    assert fresh(previous.link).url == f"{lis.base_url}orders/12"


def test_remove_form_distinguishes_orders_with_the_same_label(client, owned, agent, lis):
    """Adapted (coordinator, confirmation round): no label is generated any more; two orders given
    the same typed label are told apart on the removal confirmation by their identifiers."""
    import re

    from django.utils.html import strip_tags

    prefix = "ORDER-" + "0" * 193
    rows = [
        link(agent, owned, identifier=prefix + suffix, system=lis, display_label="Sibling order")
        for suffix in ("1", "2")
    ]
    assert rows[0].link.display_label == rows[1].link.display_label
    client.force_login(agent)
    facts = []
    for row in rows:
        response = client.get(nc_url("record-unlink", owned.pk, row.pk))
        assert response.status_code == 200
        block = re.search(r'<dl class="vr-facts">(.*?)</dl>', response.text, re.DOTALL)
        assert block is not None
        facts.append(" ".join(strip_tags(block.group(1)).split()))
    assert facts[0] != facts[1], "Both confirmations show the same Record, Type, System and role."


def post_around_record_read(
    monkeypatch, client, address, actor, fields, read_name, timing, intervene
):
    """Let the competing request finish before or after this request's real record read."""
    at_read, change_done = threading.Event(), threading.Event()
    fetch = getattr(views, read_name)

    def wait_for_other():
        at_read.set()
        assert change_done.wait(15), "Competing request did not finish"

    def read(user, *args, **kwargs):
        if user.pk != actor.pk:
            return fetch(user, *args, **kwargs)
        if timing == "before":
            wait_for_other()
        result = fetch(user, *args, **kwargs)
        if timing == "after":
            wait_for_other()
        return result

    def post():
        try:
            return client.post(address, fields)
        finally:
            connections.close_all()

    monkeypatch.setattr(views, read_name, read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(post)
        try:
            assert at_read.wait(15), "The held request did not reach its record read"
            intervene()
        finally:
            change_done.set()
        return pending.result(timeout=15)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ("record-link", "record-unlink", "relation-add"))
@pytest.mark.parametrize("timing", ("before", "after"))
def test_a_competing_save_at_the_record_read_keeps_each_valid_form(
    action, timing, owned, second, agent, lead, race_system, monkeypatch
):
    owner_client, supervisor = browser_for(agent), browser_for(lead)
    ids = [owned.pk]
    read_name = "_record_or_404"
    if action == "record-link":
        fields = {
            "record_type": "order",
            "reason": "Link the supporting records.",
            "system": str(race_system.pk),
            "identifier": "SYN-VERIFY-ORDER",
            "role": "involved",
        }
        winner_fields = {**fields, "role": "corrected"}
    elif action == "record-unlink":
        row = link(agent, owned, system=race_system)
        ids.append(row.pk)
        fields = {"reason": "First operator's typed reason."}
        winner_fields = {"reason": "Second operator's saved reason."}
        read_name = "_record_and_external"
    else:
        fields = relation_input(second)
        winner_fields = {
            **fields,
            "reason": "Record a recurrence of the earlier incident.",
            "relation": "recurred_in",
        }
    address = nc_url(action, *ids)
    revision = drawn_revision(owner_client.get(address))
    assert revision == fresh(owned).revision

    def other_save():
        quality_post_drawn(supervisor, address, winner_fields)

    refused = post_around_record_read(
        monkeypatch,
        owner_client,
        address,
        agent,
        {**fields, "expected_revision": revision},
        read_name,
        timing,
        other_save,
    )
    assert refused.status_code == 200
    received = PostedControls(refused).values
    assert {key: received.get(key) for key in fields} == fields
    assert int(received["expected_revision"]) == revision
    expected = (
        views.RECORD_GONE if action == "record-unlink" and timing == "before" else services.STALE
    )
    assert expected in main(refused)
    assert fresh(owned).revision == revision + 1
    if action == "record-unlink":
        assert fresh(row).removal_reason == winner_fields["reason"]
    elif action == "record-link":
        assert ExternalLink.objects.get().role == winner_fields["role"]
    else:
        assert Relation.objects.get().kind == "recurrence"


@pytest.mark.django_db(transaction=True)
@pytest.mark.xfail(
    strict=True,
    reason="Documented limit (coordinator): a change committed while a save is checked can make "
    "the form refused for a field first and as changed since on the next try (help: Versions).",
)
@pytest.mark.parametrize("failure", ("unknown-number", "system-retired"))
def test_a_field_refusal_warns_when_the_record_changes_before_field_validation(
    failure, owned, second, agent, admin, race_system, monkeypatch
):
    owner_client, administrator = browser_for(agent), browser_for(admin)
    if failure == "unknown-number":
        address = nc_url("relation-add", owned.pk)
        fields = {**relation_input(second), "other": "NC-999999"}
        field_error = views.NO_RECORD
        kept_field = "other"
    else:
        address = nc_url("record-link", owned.pk)
        fields = {
            "reason": "Link the supporting records.",
            "system": str(race_system.pk),
            "record_type": "lot",
            "identifier": "SYN-VERIFY-LOT",
            "role": "reviewed",
        }
        field_error = "Select a valid choice."
        kept_field = "identifier"
    revision = drawn_revision(owner_client.get(address))
    assert revision == fresh(owned).revision

    def change_while_submitting():
        quality_post_drawn(
            administrator,
            nc_url("relation-add", owned.pk),
            relation_input(second),
        )
        if failure == "system-retired":
            link_services.update_system(
                actor=admin,
                system_id=race_system.pk,
                expected_revision=race_system.revision,
                is_active=False,
                reason="Registry retired.",
            )

    refused = post_around_record_read(
        monkeypatch,
        owner_client,
        address,
        agent,
        {**fields, "expected_revision": revision},
        "_record_or_404",
        "after",
        change_while_submitting,
    )
    assert refused.status_code == 200
    assert drawn_revision(refused) == revision < fresh(owned).revision
    assert PostedControls(refused).values[kept_field] == fields[kept_field]
    assert field_error in main(refused)
    assert Relation.objects.count() == 1 and not ExternalLink.objects.exists()
    assert services.STALE in main(refused)


@pytest.mark.parametrize(
    ("action", "scenario"),
    (
        ("record-link", "duplicate"),
        ("record-link", "address"),
        ("record-link", "no-role"),
        ("record-link", "no-system"),
        ("record-link", "no-identifier"),
        ("record-link", "long-label"),
        ("record-unlink", "no-reason"),
        ("relation-remove", "no-reason"),
        ("relation-add", "duplicate"),
        ("relation-add", "direction"),
        ("relation-add", "no-kind"),
        ("relation-add", "no-number"),
        ("relation-add", "self"),
    ),
)
def test_field_and_domain_refusals_on_a_previously_changed_record_warn_to_reload(
    action, scenario, owned, second, agent, lead, race_system
):
    operator = browser_for(agent)
    supervisor = browser_for(lead)
    external = link(agent, owned, system=race_system)
    related = relate(agent, owned, second)
    ids = [owned.pk]
    if action == "record-link":
        fields = {
            "reason": "Link the supporting records.",
            "system": str(race_system.pk),
            "record_type": "order",
            "identifier": "SYN-NEW-RECORD",
            "role": "involved",
        }
        fields.update(
            {
                "duplicate": {"identifier": external.link.identifier},
                "address": {"url": "https://different.example.invalid/order"},
                "no-role": {"role": ""},
                "no-system": {"system": ""},
                "no-identifier": {"identifier": ""},
                "long-label": {"display_label": "L" * 121},
            }[scenario]
        )
    elif action == "relation-add":
        fields = relation_input(second)
        fields.update(
            {
                "duplicate": {},
                "direction": {"relation": "recurrence_of"},
                "no-kind": {"relation": ""},
                "no-number": {"other": ""},
                "self": {"other": owned.number},
            }[scenario]
        )
    else:
        ids.append(external.pk if action == "record-unlink" else related.pk)
        fields = {"reason": ""}
    address = nc_url(action, *ids)
    revision = drawn_revision(operator.get(address))
    quality_post_drawn(
        supervisor,
        nc_url("record-link", owned.pk),
        record_input(race_system, "SYN-OTHER-LOT", record_type="lot", role="reviewed"),
    )
    before = audit_state()
    response = operator.post(address, {**fields, "expected_revision": revision})
    assert response.status_code == 200
    assert services.STALE in response.context["form"].non_field_errors()
    assert drawn_revision(response) == revision < fresh(owned).revision
    assert audit_state() == before


def test_removed_meanwhile_help_includes_the_refusal_for_a_save_already_under_way():
    """The two outcomes from the two-owner regression also apply to the operator help."""
    path = Path(settings.BASE_DIR) / "docs/pages/nonconformance/relation-remove.json"
    help_page = json.loads(path.read_text())
    rule = next(
        item["description"]
        for section in help_page["sections"]
        for item in section.get("items", ())
        if item["label"] == "Removed meanwhile"
    )
    assert "no longer linked" in rule
    assert "changed" in rule.casefold(), rule


def test_removal_looks_up_the_relation_and_both_records_in_one_statement(
    owned, second, agent, tech
):
    row = relate(agent, owned, second, services.RECURRED_IN)
    tables = [model._meta.db_table for model in (Relation, Nonconformance)]
    for expected_origin, other, reader, direction in (
        (owned, second, agent, "recurred_in"),
        (second, owned, tech, "recurrence_of"),
    ):
        with CaptureQueriesContext(connection) as statements:
            origin, found = selectors.related_record(reader, expected_origin.pk, row.pk)
            assert found.pk == row.pk and origin.pk == expected_origin.pk
            assert found.direction == direction and found.other.number == other.number
            assert origin.owner.pk == reader.pk
        queries = [q["sql"] for q in statements if any(table in q["sql"] for table in tables)]
        assert len(queries) == 1, queries
        assert all(table in queries[0] for table in tables)


def test_quality_link_classification_is_checked_across_the_deferred_reference():
    """Inspect the installed 0003 checks, without creating any inconsistent row.

    A shared row need not exist yet when an initially deferred UUID reference is written. If the
    link trigger rejects only a positive match at insertion, a deferred check of its eligibility
    or a check when the referenced row is inserted must also cover that interval.
    """
    carrier = ExternalLink._meta.db_table
    shared = ExternalRecordLink._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.condeferred, array_agg(a.attname ORDER BY a.attnum)
              FROM pg_constraint c
              JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = ANY(c.confkey)
             WHERE c.contype = 'f' AND c.conrelid = %s::regclass AND c.confrelid = %s::regclass
             GROUP BY c.oid
            """,
            [carrier, shared],
        )
        foreign_keys = cursor.fetchall()
        cursor.execute(
            """
            SELECT t.tgrelid::regclass::text, t.tginitdeferred, p.prosrc
              FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
             WHERE t.tgrelid IN (%s::regclass, %s::regclass)
               AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A') AND t.tgtype & 4 <> 0
            """,
            [carrier, shared],
        )
        insert_guards = cursor.fetchall()

    # Recognize the exact immediate check under review. A stricter predicate, additional
    # insert-time check, classification-aware FK or deferred check would change this evidence.
    known_immediate_branch = (
        "if tg_op = 'insert' then if exists (select 1 from links_externalrecordlink "
        "where id = new.link_id and is_person) then raise exception "
        "'quality records take no person-level links'; end if; return new; end if;"
    )
    only_known_check = len(insert_guards) == 1 and all(
        table == carrier
        and not deferred
        and known_immediate_branch in " ".join(body.lower().split())
        for table, deferred, body in insert_guards
    )
    assert not (foreign_keys == [(True, ["id"])] and only_known_check), (
        "The UUID reference is initially deferred. Its only eligibility check is immediate, "
        "recognizes only an existing shared row, and has no shared-row INSERT check."
    )


@pytest.mark.parametrize(
    "carrier_state", ["ticket only", "ticket and current", "ticket and removed"]
)
def test_type_guard_tracks_quality_carrier_history_when_a_ticket_keeps_the_reference(
    plain_ticket, owned, agent, carrier_state
):
    system = ExternalSystem.objects.get(key="lis")
    attachment, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=system,
        record_type="order",
        identifier="ORDER-QUALITY-VERIFY",
    )
    if carrier_state != "ticket only":
        quality_row = link(agent, owned, identifier=attachment.link.identifier)
        assert quality_row.link_id == attachment.link_id
        if carrier_state == "ticket and removed":
            services.unlink_record(
                actor=agent,
                nc=owned,
                expected_revision=fresh(owned).revision,
                external_link=quality_row,
                reason="Review finished.",
            )

    # An ordinary non-person reclassification has no other type/flag constraint failure.
    # Check the named refusal so an unrelated database exception cannot satisfy this assertion.
    shared_link = fresh(attachment.link)
    shared_link.record_type = "report"
    if carrier_state == "ticket only":
        shared_link.save(update_fields=["record_type"])
        assert fresh(shared_link).record_type == "report"
    else:
        with pytest.raises(
            DatabaseError, match="A link a quality record carries keeps its record type"
        ):
            with transaction.atomic():
                shared_link.save(update_fields=["record_type"])
        assert fresh(shared_link).record_type == "order"
    assert fresh(attachment).removed_at is None
    nc_revision = fresh(owned).revision
    corrected = link_services.update_link(
        actor=agent,
        link_id=shared_link.pk,
        expected_revision=shared_link.revision,
        display_label="Released order report",
        reason="Apply the agreed label.",
    )
    assert fresh(attachment).link.display_label == corrected.display_label
    assert fresh(owned).revision == nc_revision


@pytest.mark.django_db(transaction=True)
def test_0003_round_trip_keeps_a_preexisting_ticket_link_and_quality_file(
    plain_ticket, owned, agent
):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    old = [("nonconformance", "0002_files")]

    def installed_guard():
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM pg_trigger WHERE tgrelid = 'links_externalrecordlink'::regclass
                      AND tgname = 'nonconformance_carried_link_type' AND tgenabled IN ('O', 'A')
                ), to_regprocedure('nonconformance_carried_link_guard()') IS NOT NULL
                """
            )
            return cursor.fetchone()

    def earlier_records():
        models = (
            ExternalRecordLink,
            LinkAttachment,
            Nonconformance,
            RecordFile,
            RecordFileBlob,
            AuditEvent,
        )
        # Read exactly the columns that existed on 0002 on both sides of the upgrade.
        return [
            list(earlier.get_model(model._meta.label).objects.order_by("pk").values())
            for model in models
        ]

    try:
        # Prepare the records before downgrading. Current write services read newer columns.
        system, _ = ExternalSystem.objects.get_or_create(
            key="migration-prior-system", defaults={"name": "Reference system before upgrade"}
        )
        attachment, _ = link_services.add_link(
            actor=agent,
            request_id=plain_ticket.pk,
            system=system,
            record_type="order",
            identifier="PREVIOUS-QUALITY-ORDER",
        )
        stored_file = add_files(agent, owned)[0]
        assert bytes(stored_file.blob.data)
        earlier = MigrationExecutor(connection).migrate(old).apps
        assert installed_guard() == (False, False)
        assert (
            earlier.get_model("nonconformance", "RecordFile")
            .objects.filter(pk=stored_file.pk)
            .exists()
        )
        assert (
            earlier.get_model("links", "LinkAttachment").objects.filter(pk=attachment.pk).exists()
        )
        before = earlier_records()
        MigrationExecutor(connection).migrate(leaves)
        assert installed_guard() == (True, True)
        assert earlier_records() == before
        # A populated ticket link and quality file by themselves do not prevent reversal.
        MigrationExecutor(connection).migrate(old)
        assert installed_guard() == (False, False)
        assert earlier_records() == before
    finally:
        MigrationExecutor(connection).migrate(leaves)
    shared = link(agent, owned, system=system, identifier=attachment.link.identifier)
    assert shared.link_id == attachment.link_id
    with pytest.raises(DatabaseError, match="Linked records exist"), transaction.atomic():
        MigrationExecutor(connection).migrate(old)
    assert installed_guard() == (True, True)
    assert fresh(shared).link_id == attachment.link_id


@pytest.mark.parametrize("editing", [False, True], ids=["create", "edit"])
def test_system_form_refuses_a_base_address_with_a_mixed_case_scheme(client, admin, lis, editing):
    """Adapted (coordinator): the resolved contract is one rule on every path: a scheme not
    written https:// in lower case is refused with that reason, the input kept, nothing saved."""
    client.force_login(admin)
    url = reverse("links:system-edit", args=[lis.pk]) if editing else reverse("links:system-create")
    fields = {
        "name": lis.name if editing else "Test order catalog",
        "kind": "lis",
        "base_url": "HtTpS://Lis.Example.Invalid:8443/Catalog/?Site=A#Start",
    }
    form = client.get(url).context["form"]
    if editing:
        fields.update(
            expected_revision=form["expected_revision"].value(),
            is_active="on",
            reason="Catalog moved to the archive",
        )
    else:
        fields["key"] = "test-orders"
    before = (fresh(lis).base_url, AuditEvent.objects.count())
    response = client.post(url, fields)
    assert response.status_code == 200
    assert response.context["form"].errors["base_url"] == [
        "Start the address with https:// in lower case."
    ]
    assert response.context["form"]["base_url"].value() == fields["base_url"]
    assert (fresh(lis).base_url, AuditEvent.objects.count()) == before
    assert not ExternalSystem.objects.filter(key="test-orders").exists()


def test_link_editor_refuses_a_mixed_case_address_with_the_same_reason(client, agent, owned, lis):
    """Adapted (coordinator): refused with the same reason as every other path (not a database
    check's name), the input kept, nothing changed."""
    carrier = link(agent, owned, system=lis, identifier="ORD-SYN-62", display_label="Order 62")
    client.force_login(agent)
    url = reverse("link_records:link-edit", args=[carrier.link_id])
    form = client.get(url).context["form"]
    typed = "hTTps://LIS.example.invalid:443/Orders/62?Index=A#Order"
    response = client.post(
        url,
        {
            "expected_revision": form["expected_revision"].value(),
            "display_label": "Order 62",
            "url": typed,
            "reason": "Use the order archive",
        },
    )
    assert response.status_code == 200
    assert response.context["form"].errors["url"] == [
        "Start the address with https:// in lower case."
    ]
    assert response.context["form"]["url"].value() == typed
    assert fresh(carrier.link).url == ""
    assert not AuditEvent.objects.filter(action="external_link.updated").exists()


@pytest.mark.parametrize("carrier", ["ticket", "organization", "quality"])
@pytest.mark.parametrize("save_error", [False, True], ids=["mixed-case", "insert-refused"])
def test_add_forms_refuse_a_mixed_case_scheme_and_keep_typing_on_an_insert_refusal(
    client, agent, owned, plain_ticket, clinic, lis, carrier, save_error, monkeypatch
):
    """Adapted (coordinator): a mixed-case scheme is refused with its reason on every add form; an
    insert refused for another reason gives a form error, never a server error. Typing is kept
    and nothing is written either way."""
    client.force_login(agent)
    forms = {
        "ticket": ("link_records:request-link-add", plain_ticket.pk),
        "organization": ("link_records:client-link-add", clinic.pk),
        "quality": ("nonconformance:record-link", owned.pk),
    }
    route, pk = forms[carrier]
    address = reverse(route, args=[pk])
    drawn = client.get(address)
    posted = {
        "system": lis.pk,
        "record_type": "order",
        "identifier": "ORD-SYN-803",
        "role": "involved" if carrier == "quality" else "related",
        "url": (
            "https://lis.example.invalid:443/Orders/803?Sort=Date#Index"
            if save_error
            else "HtTPs://lis.example.invalid:443/Orders/803?Sort=Date#Index"
        ),
    }
    if carrier == "quality":
        posted["reason"] = "Link the supporting records."
        posted["expected_revision"] = drawn.context["form"]["expected_revision"].value()
    elif carrier == "ticket":
        posted["expected_revision"] = drawn.context["ticket_revision"]
    if save_error:

        def refused_insert(self, *args, **kwargs):
            raise IntegrityError("Synthetic refusal of this insert")

        monkeypatch.setattr(ExternalRecordLink, "save", refused_insert)

    before = (AuditEvent.objects.count(), fresh(owned).revision, fresh(plain_ticket).revision)
    response = client.post(address, posted)
    assert response.status_code == 200
    form = response.context["form"]
    if save_error:
        assert "This link could not be saved. Check its details." in form.non_field_errors()
    else:
        assert form.errors["url"] == ["Start the address with https:// in lower case."]
    assert form["url"].value() == posted["url"]
    assert form["identifier"].value() == posted["identifier"]
    assert not ExternalRecordLink.objects.filter(identifier=posted["identifier"]).exists()
    assert not LinkAttachment.objects.exists() and not ExternalLink.objects.exists()
    assert before == (
        AuditEvent.objects.count(),
        fresh(owned).revision,
        fresh(plain_ticket).revision,
    )


def test_system_service_refuses_a_mixed_case_base_address_and_rechecks_carrier_links(
    client, agent, admin, lis, owned
):
    """Adapted (coordinator): the service refuses a mixed-case scheme as the forms do; a changed
    base address written in lower case is saved and decides which carrier addresses are links."""
    from django.core.exceptions import ValidationError

    row = link(agent, owned, system=lis, identifier="ORD-SYN-ARCHIVED", url=lis.base_url + "Orders")
    new_base = "https://new.example.invalid:8443/Archive/"
    with pytest.raises(ValidationError) as refused:
        link_services.update_system(
            actor=admin,
            system_id=lis.pk,
            expected_revision=lis.revision,
            base_url="HTTPS://new.example.invalid:8443/Archive/",
            reason="Archive host changed",
        )
    assert refused.value.message_dict["base_url"] == [
        "Start the address with https:// in lower case."
    ]
    changed = link_services.update_system(
        actor=admin,
        system_id=lis.pk,
        expected_revision=lis.revision,
        base_url=new_base,
        reason="Archive host changed",
    )
    assert fresh(changed).base_url == new_base
    client.force_login(agent)
    detail = client.get(reverse("link_records:link-detail", args=[row.link_id]))
    assert row.link.url in detail.content.decode()
    assert f'href="{row.link.url}"' not in detail.content.decode()
    with pytest.raises(ValidationError):
        link_services.update_link(
            actor=agent,
            link_id=row.link_id,
            expected_revision=row.link.revision,
            display_label=row.link.display_label,
            url="hTtPs://new.example.invalid:8443/Archive/Order",
            reason="Moved to the new catalog",
        )
    revised = link_services.update_link(
        actor=agent,
        link_id=row.link_id,
        expected_revision=row.link.revision,
        display_label=row.link.display_label,
        url=new_base + "Order",
        reason="Moved to the new catalog",
    )
    assert fresh(revised).url == new_base + "Order"
    detail = client.get(reverse("link_records:link-detail", args=[row.link_id]))
    assert f'href="{new_base}Order"' in detail.content.decode()


@pytest.mark.parametrize("stage", ["first-preview", "commit"])
def test_external_identifier_import_refuses_a_mixed_case_address_for_a_new_link(
    clinic, lis, admin, stage
):
    """Adapted (coordinator): the import applies the same rule as the forms: its preview refuses
    the row with the reason, and committing the file saves nothing."""
    from dataimport.importing import EXTERNAL_IDS, commit_file, preview_file
    from dataimport.tests.test_external_ids import HEADER

    address = "HtTPs://lis.example.invalid/Orders/336"
    contents = (
        HEADER + f"{clinic.account_number},lis,order,,ORD-SYN-336,,Order 336,{address}\r\n"
    ).encode()
    fields = {"actor": admin, "data": contents, "filename": "order-identifiers.csv"}
    preview = preview_file(EXTERNAL_IDS, **fields)
    assert not preview.ok
    assert any(
        "Start the address with https:// in lower case." in error
        for error in preview.rows[0].errors
    ), preview.rows[0].errors
    if stage == "commit":
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            commit_file(EXTERNAL_IDS, **fields, reason="", state_token=preview.state_token)
    assert not ExternalRecordLink.objects.filter(identifier="ORD-SYN-336").exists()
