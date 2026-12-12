"""Linked records and related nonconformances: who links and removes them, the revisions of the
records involved, what the history keeps, what the database refuses, the pages that show them and
the list's search by a linked record's identifier. Synthetic data only."""

import json
import threading

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, OperationalError, connections, transaction
from django.http import Http404
from django.urls import reverse

from core.models import AuditEvent, LabModule
from core.modules import ModuleOff
from links import services as link_services
from links.models import ExternalRecordLink, ExternalSystem
from nonconformance import selectors, services
from nonconformance.models import ExternalLink, Nonconformance, Relation, Status
from nonconformance.tests.conftest import starter_lis

pytestmark = pytest.mark.django_db


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def main(response):
    page = response.content.decode()
    return page[page.index("<main") : page.index("</main>")]


def nc_url(name, *ids):
    return reverse(f"nonconformance:{name}", args=ids)


@pytest.fixture
def lis(db):
    system = starter_lis()
    system.base_url = "https://lis.example.invalid/"
    system.save()
    return system


def raise_record(actor, title="Label printer misprints", owner=None):
    return services.raise_nonconformance(
        actor=actor,
        title=title,
        description="Labels were unreadable.",
        source="internal",
        severity="minor",
        owner=owner,
    )


@pytest.fixture
def owned(module_on, agent, lead):
    """An open record owned by `agent`."""
    return raise_record(lead, owner=agent)


@pytest.fixture
def second(owned, lead, tech):
    """A later record (higher number), owned by `tech`."""
    return raise_record(lead, title="Label printer misprints again", owner=tech)


def link(actor, nc, *, identifier="ORD-SYN-0042", record_type="order", role="reviewed", **extra):
    nc = fresh(nc)
    return services.link_record(
        reason="Include the record reviewed.",
        actor=actor,
        nc=nc,
        expected_revision=nc.revision,
        system=extra.pop("system", None) or starter_lis(),
        record_type=record_type,
        identifier=identifier,
        role=role,
        **extra,
    )


def relate(actor, nc, other, relation="related"):
    nc = fresh(nc)
    return services.add_relation(
        reason="Both incidents concern the same process.",
        actor=actor,
        nc=nc,
        expected_revision=nc.revision,
        other=other,
        relation=relation,
    )


def close_by_hand(nc, closer):
    """Closed directly in the database: the closing rules are tested elsewhere."""
    from django.utils import timezone

    Nonconformance.objects.filter(pk=nc.pk).update(
        status=Status.CLOSED, closed_at=timezone.now(), closed_by=closer
    )


def audit_state():
    return (
        AuditEvent.objects.count(),
        ExternalLink.objects.count(),
        ExternalRecordLink.objects.count(),
        Relation.objects.count(),
    )


# ------------------------------------------------------------------------------ linked records


@pytest.mark.parametrize("who", ["agent", "lead"])
def test_owner_or_supervisor_links_a_record_and_the_revision_advances(request, owned, lis, who):
    actor = request.getfixturevalue(who)
    before = fresh(owned).revision
    row = link(actor, owned, display_label="Order for the clinic", url=f"{lis.base_url}o/42")
    assert fresh(owned).revision == before + 1
    assert row.role == "reviewed" and row.added_by == actor and row.removed_at is None
    assert (
        row.link.identifier == "ORD-SYN-0042" and row.link.display_label == "Order for the clinic"
    )
    assert not row.link.is_person
    event = AuditEvent.objects.get(action="nonconformance.record_linked")
    assert event.object_id == str(owned.pk) and event.actor == actor
    assert event.after == {
        "external_link_id": row.pk,
        "link": str(row.link_id),
        "record_type": "order",
        "role": "reviewed",
    }
    payload = json.dumps([event.before, event.after])
    assert "ORD-SYN-0042" not in payload and "Order for the clinic" not in payload
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1


@pytest.mark.parametrize("who", ["tech", "other_supervisorless"])
def test_staff_who_do_not_work_the_record_cannot_link(request, owned, tech, make_user, who):
    actor = tech if who == "tech" else make_user("manager", "account_manager")
    before = audit_state()
    with pytest.raises(PermissionDenied):
        link(actor, owned)
    assert audit_state() == before


def test_portal_and_roleless_accounts_cannot_link(owned, portal, no_role):
    before = audit_state()
    for actor in (portal, no_role):
        with pytest.raises((PermissionDenied, Http404)):
            link(actor, owned)
    assert audit_state() == before


@pytest.mark.parametrize("record_type", ["patient", "participant", "donor"])
def test_person_level_records_are_refused_and_nothing_is_written(owned, agent, lead, record_type):
    from django.contrib.auth.models import Permission

    lead.user_permissions.add(  # even with the patient information capability
        Permission.objects.get(
            codename="view_patient_information", content_type__app_label="accounts"
        )
    )
    revision = fresh(owned).revision
    before = audit_state()
    for actor in (agent, lead):
        with pytest.raises(ValidationError) as refused:
            link(actor, owned, record_type=record_type, identifier="PT-SYN-00001234", url="")
        assert "record_type" in refused.value.message_dict
    assert audit_state() == before
    assert fresh(owned).revision == revision


def test_an_unknown_record_type_is_refused(owned, agent):
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, record_type="anything")
    assert "record_type" in refused.value.message_dict
    assert not ExternalLink.objects.exists()


def test_the_database_refuses_a_person_level_link_on_a_quality_record(owned, agent):
    person = ExternalRecordLink.objects.create(
        system=ExternalSystem.objects.get(key="lis"),
        record_type="patient",
        identifier="PT-SYN-00009999",
        display_label="Patient ····9999",
        is_person=True,
        created_by=agent,
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalLink.objects.create(
            nonconformance=owned, link=person, role="involved", added_by=agent
        )


def test_an_inactive_system_takes_no_new_link(owned, agent, lis):
    lis.is_active = False
    lis.save()
    with pytest.raises(ValidationError) as refused:
        link(agent, owned)
    assert "system" in refused.value.message_dict
    assert not ExternalLink.objects.exists()


def test_an_address_off_the_systems_host_is_refused(owned, agent, lis):
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, url="https://elsewhere.example.invalid/o/42")
    assert "url" in refused.value.message_dict
    with pytest.raises(ValidationError):
        link(agent, owned, url="http://lis.example.invalid/o/42")
    assert not ExternalLink.objects.exists()


def test_an_invalid_role_or_identifier_is_refused(owned, agent):
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, role="kept")
    assert "role" in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, identifier="  ")
    assert "identifier" in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, identifier="ORD\u200bSYN")
    assert "identifier" in refused.value.message_dict
    assert not ExternalLink.objects.exists()


def test_a_ticket_link_with_the_same_key_is_reused_with_its_label(owned, agent, plain_ticket, lis):
    attachment, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=lis,
        record_type="order",
        identifier="ORD-SYN-0042",
        display_label="Ticket's label",
    )
    row = link(agent, owned, display_label="Another label")
    assert row.link_id == attachment.link_id
    assert fresh(row.link).display_label == "Ticket's label"
    assert ExternalRecordLink.objects.count() == 1


def test_the_same_record_is_linked_once_until_it_is_removed(owned, agent):
    first = link(agent, owned)
    with pytest.raises(ValidationError):
        link(agent, owned, role="affected")
    nc = fresh(owned)
    services.unlink_record(
        actor=agent,
        nc=nc,
        expected_revision=nc.revision,
        external_link=first,
        reason="Wrong order",
    )
    again = link(agent, owned, role="affected")
    assert again.link_id == first.link_id and again.pk != first.pk
    assert ExternalLink.objects.filter(nonconformance=owned, removed_at__isnull=True).count() == 1


def test_a_stale_page_is_refused(owned, agent):
    nc = fresh(owned)
    services.record_investigation(
        reason="Record the findings of the review.",
        actor=agent,
        nc=nc,
        expected_revision=nc.revision,
        containment="Held",
        root_cause="",
    )
    before = audit_state()
    with pytest.raises(ValidationError) as refused:
        services.link_record(
            reason="Include the record reviewed.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            system=ExternalSystem.objects.get(key="lis"),
            record_type="order",
            identifier="ORD-SYN-0042",
            role="reviewed",
        )
    assert services.STALE in refused.value.messages
    assert audit_state() == before


def test_a_closed_record_takes_and_loses_no_linked_record(owned, agent, lead):
    row = link(agent, owned)
    close_by_hand(owned, lead)
    nc = fresh(owned)
    before = audit_state()
    with pytest.raises(ValidationError) as refused:
        services.link_record(
            reason="Include the record reviewed.",
            actor=agent,
            nc=nc,
            expected_revision=nc.revision,
            system=ExternalSystem.objects.get(key="lis"),
            record_type="sample",
            identifier="SMP-SYN-0001",
            role="involved",
        )
    assert services.CLOSED in refused.value.messages
    with pytest.raises(ValidationError) as refused:
        services.unlink_record(
            actor=agent, nc=nc, expected_revision=nc.revision, external_link=row, reason="No"
        )
    assert services.CLOSED in refused.value.messages
    assert audit_state() == before


def test_removing_needs_a_reason_keeps_the_row_and_records_it(owned, agent, tech):
    row = link(agent, owned)
    nc = fresh(owned)
    with pytest.raises(ValidationError):
        services.unlink_record(
            actor=agent, nc=nc, expected_revision=nc.revision, external_link=row, reason=" "
        )
    with pytest.raises(PermissionDenied):
        services.unlink_record(
            actor=tech, nc=nc, expected_revision=nc.revision, external_link=row, reason="Mine"
        )
    services.unlink_record(
        actor=agent, nc=nc, expected_revision=nc.revision, external_link=row, reason="Wrong order"
    )
    row = fresh(row)
    assert row.removed_by == agent and row.removal_reason == "Wrong order"
    assert fresh(owned).revision == nc.revision + 1
    event = AuditEvent.objects.get(action="nonconformance.record_unlinked")
    assert event.reason == "Wrong order" and event.before["external_link_id"] == row.pk
    assert "ORD-SYN-0042" not in json.dumps(event.before)
    nc = fresh(owned)
    with pytest.raises(Http404):  # already removed
        services.unlink_record(
            actor=agent, nc=nc, expected_revision=nc.revision, external_link=row, reason="Again"
        )


def test_a_linked_record_of_another_nonconformance_is_not_found(owned, second, agent, tech):
    theirs = link(tech, second)
    nc = fresh(owned)
    with pytest.raises(Http404):
        services.unlink_record(
            actor=agent, nc=nc, expected_revision=nc.revision, external_link=theirs, reason="No"
        )
    assert fresh(theirs).removed_at is None


def test_the_database_keeps_linked_records(owned, agent, lead):
    row = link(agent, owned)
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalLink.objects.filter(pk=row.pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalLink.objects.filter(pk=row.pk).update(role="affected")
    nc = fresh(owned)
    services.unlink_record(
        actor=agent, nc=nc, expected_revision=nc.revision, external_link=row, reason="Wrong"
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalLink.objects.filter(pk=row.pk).update(removal_reason="Changed later")


def test_the_module_switched_off_refuses_a_link(owned, agent):
    LabModule.objects.update(is_enabled=False)
    with pytest.raises((ModuleOff, Http404)):
        link(agent, owned)
    assert not ExternalLink.objects.exists()


# ------------------------------------------------------------------------------ relations


def test_related_records_are_listed_on_both_and_both_revisions_advance(owned, second, agent):
    before = (fresh(owned).revision, fresh(second).revision)
    row = relate(agent, owned, second)
    assert (row.earlier_id, row.later_id, row.kind) == (owned.pk, second.pk, "related")
    assert (fresh(owned).revision, fresh(second).revision) == (before[0] + 1, before[1] + 1)
    events = AuditEvent.objects.filter(action="nonconformance.relation_added")
    assert sorted(int(event.object_id) for event in events) == [owned.pk, second.pk]
    for event in events:
        assert event.after == {
            "relation_id": row.pk,
            "earlier_id": owned.pk,
            "later_id": second.pk,
            "kind": "related",
        }
    [on_owned] = selectors.related_records(owned)
    [on_second] = selectors.related_records(second)
    assert (on_owned.other, on_owned.direction) == (second, "related")
    assert (on_second.other, on_second.direction) == (owned, "related")


def test_a_recurrence_is_the_later_record(owned, second, agent, tech):
    row = relate(tech, second, owned, services.RECURRENCE_OF)
    assert (row.earlier_id, row.later_id, row.kind) == (owned.pk, second.pk, "recurrence")
    assert selectors.related_records(second)[0].direction == "recurrence_of"
    assert selectors.related_records(owned)[0].direction == "recurred_in"


def test_a_later_record_recurs_in_this_one_from_the_earlier_page(owned, second, agent):
    row = relate(agent, owned, second, services.RECURRED_IN)
    assert (row.earlier_id, row.later_id, row.kind) == (owned.pk, second.pk, "recurrence")


@pytest.mark.parametrize(
    ("from_record", "relation"),
    [("owned", services.RECURRENCE_OF), ("second", services.RECURRED_IN)],
)
def test_a_recurrence_in_the_wrong_direction_is_refused(
    request, owned, second, agent, tech, from_record, relation
):
    # Never a parameter named page, browser or context outside e2e/: pytest-playwright would
    # parametrize it and regroup transactional tests beside it.
    nc, other, actor = (owned, second, agent) if from_record == "owned" else (second, owned, tech)
    before = audit_state()
    with pytest.raises(ValidationError) as refused:
        relate(actor, nc, other, relation)
    assert "relation" in refused.value.message_dict
    assert other.number in refused.value.message_dict["relation"][0]
    assert audit_state() == before


def test_a_record_is_not_linked_to_itself_or_twice(owned, second, agent, tech):
    with pytest.raises(ValidationError) as refused:
        relate(agent, owned, owned)
    assert refused.value.message_dict["other"] == [services.NOT_ITSELF]
    relate(agent, owned, second)
    for actor, nc, other, kind in (
        (agent, owned, second, "related"),
        (tech, second, owned, "related"),
        (tech, second, owned, services.RECURRENCE_OF),
    ):
        with pytest.raises(ValidationError) as refused:
            relate(actor, nc, other, kind)
        assert refused.value.message_dict["other"] == [services.ALREADY_RELATED]
    assert Relation.objects.count() == 1


def test_an_unknown_relation_is_refused(owned, second, agent):
    with pytest.raises(ValidationError) as refused:
        relate(agent, owned, second, "same")
    assert "relation" in refused.value.message_dict


def test_a_closed_record_can_be_linked_from_an_open_one_but_not_from_its_own_page(
    owned, second, agent, tech, lead
):
    close_by_hand(owned, lead)
    closed_revision = fresh(owned).revision
    row = relate(tech, second, owned, services.RECURRENCE_OF)
    assert fresh(owned).revision == closed_revision + 1
    assert fresh(owned).status == Status.CLOSED
    nc = fresh(owned)
    with pytest.raises(ValidationError) as refused:
        services.remove_relation(
            actor=agent, nc=nc, expected_revision=nc.revision, relation=row, reason="No"
        )
    assert services.CLOSED in refused.value.messages
    third = raise_record(agent, title="A third record")
    with pytest.raises(ValidationError) as refused:
        relate(agent, owned, third)
    assert services.CLOSED in refused.value.messages


def test_who_works_the_page_record_decides_not_who_works_the_other(owned, second, agent, tech):
    """`tech` owns `second` only: from `owned`'s page they are refused, from their own they may."""
    with pytest.raises(PermissionDenied):
        relate(tech, owned, second)
    relate(tech, second, owned)


def test_a_stale_page_of_either_record_is_refused_after_a_link(owned, second, agent, tech):
    drawn_owned, drawn_second = fresh(owned), fresh(second)
    relate(agent, owned, second)
    third = raise_record(tech, title="A third record", owner=None)
    for actor, nc in ((agent, drawn_owned), (tech, drawn_second)):
        with pytest.raises(ValidationError) as refused:
            services.add_relation(
                reason="Both incidents concern the same process.",
                actor=actor,
                nc=nc,
                expected_revision=nc.revision,
                other=third,
                relation="related",
            )
        assert services.STALE in refused.value.messages


def test_removing_from_either_page_keeps_the_row_and_records_it_on_both(
    owned, second, agent, tech, lead
):
    row = relate(agent, owned, second)
    nc = fresh(second)
    with pytest.raises(ValidationError):
        services.remove_relation(
            actor=tech, nc=nc, expected_revision=nc.revision, relation=row, reason=""
        )
    before = (fresh(owned).revision, fresh(second).revision)
    services.remove_relation(
        actor=tech, nc=nc, expected_revision=nc.revision, relation=row, reason="Not the same"
    )
    row = fresh(row)
    assert row.removed_by == tech and row.removal_reason == "Not the same"
    assert (fresh(owned).revision, fresh(second).revision) == (before[0] + 1, before[1] + 1)
    events = AuditEvent.objects.filter(action="nonconformance.relation_removed")
    assert sorted(int(event.object_id) for event in events) == [owned.pk, second.pk]
    assert {event.reason for event in events} == {"Not the same"}
    assert selectors.related_records(owned) == [] and selectors.related_records(second) == []
    assert len(selectors.related_records(owned, include_removed=True)) == 1
    nc = fresh(owned)
    with pytest.raises(Http404):
        services.remove_relation(
            actor=agent, nc=nc, expected_revision=nc.revision, relation=row, reason="Again"
        )
    relate(lead, owned, second, services.RECURRED_IN)  # may be linked again, another way


def test_a_relation_between_other_records_is_not_found(owned, second, agent, tech, lead):
    third = raise_record(lead, title="A third record", owner=tech)
    theirs = relate(tech, second, third)
    nc = fresh(owned)
    with pytest.raises(Http404):
        services.remove_relation(
            actor=agent, nc=nc, expected_revision=nc.revision, relation=theirs, reason="No"
        )
    assert fresh(theirs).removed_at is None


def test_the_database_keeps_relations_ordered_and_unchanged(owned, second, agent):
    with pytest.raises(DatabaseError), transaction.atomic():
        Relation.objects.create(earlier=second, later=owned, kind="related", added_by=agent)
    row = relate(agent, owned, second)
    with pytest.raises(DatabaseError), transaction.atomic():
        Relation.objects.create(earlier=owned, later=second, kind="recurrence", added_by=agent)
    with pytest.raises(DatabaseError), transaction.atomic():
        Relation.objects.filter(pk=row.pk).delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        Relation.objects.filter(pk=row.pk).update(kind="recurrence")


@pytest.mark.django_db(transaction=True)
def test_links_made_from_both_pages_at_once_wait_for_each_other(module_on, agent, tech, lead):
    """Each page's change locks both records in number order, so neither deadlocks: while a third
    transaction holds the first record, both saves queue behind it; once it ends, one saves and
    the other, its page now older than its record, is refused as stale."""
    import time

    first = raise_record(lead, owner=agent)
    later = raise_record(lead, title="Again", owner=tech)
    drawn = {"first": fresh(first), "later": fresh(later)}
    outcomes = {}

    def add(name, actor, other):
        try:
            nc = drawn[name]
            services.add_relation(
                reason="Both incidents concern the same process.",
                actor=actor,
                nc=nc,
                expected_revision=nc.revision,
                other=other,
                relation="related",
            )
            outcomes[name] = "saved"
        except ValidationError as error:
            outcomes[name] = error.messages
        except OperationalError as error:  # a deadlock would land here
            outcomes[name] = f"error: {error}"
        finally:
            connections.close_all()

    def waiting():
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
            return cursor.fetchone()[0]

    holder = threading.Event()
    release = threading.Event()

    def hold():
        try:
            with transaction.atomic():
                Nonconformance.objects.select_for_update().get(pk=first.pk)
                holder.set()
                release.wait(timeout=30)
        finally:
            connections.close_all()

    keeper = threading.Thread(target=hold)
    keeper.start()
    assert holder.wait(timeout=10)
    threads = [
        threading.Thread(target=add, args=("first", agent, later)),
        threading.Thread(target=add, args=("later", tech, first)),
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 20
    while waiting() < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    queued = waiting()
    release.set()
    keeper.join(timeout=30)
    for thread in threads:
        thread.join(timeout=60)
    assert queued >= 2  # both saves waited for the first record's lock
    assert sorted(map(str, outcomes.values())) == sorted(["saved", str([services.STALE])])
    assert Relation.objects.count() == 1


# ------------------------------------------------------------------------------ pages


def test_the_record_page_lists_linked_records_and_related_records(
    client, owned, second, agent, tech, lis
):
    row = link(agent, owned, display_label="Order for the clinic", url=f"{lis.base_url}o/42")
    relation = relate(tech, second, owned, services.RECURRENCE_OF)
    client.force_login(agent)
    page = main(client.get(nc_url("detail", owned.pk)))
    assert "Order for the clinic" in page and "ORD-SYN-0042" in page
    assert "Reviewed, not affected" in page
    assert f'href="{lis.base_url}o/42"' in page
    assert second.number in page and "A recurrence of this one" in page
    assert nc_url("record-link", owned.pk) in page and nc_url("relation-add", owned.pk) in page
    assert "Record linked" in page and f"Recurred in {second.number}" in page
    client.force_login(tech)  # not the owner of `owned`, no supervisor: reads, no controls
    page = main(client.get(nc_url("detail", owned.pk)))
    assert "Order for the clinic" in page and second.number in page
    assert nc_url("record-link", owned.pk) not in page
    assert nc_url("relation-add", owned.pk) not in page
    assert nc_url("record-unlink", owned.pk, row.pk) not in page
    assert nc_url("relation-remove", owned.pk, relation.pk) not in page
    page = main(client.get(nc_url("detail", second.pk)))
    assert "This is a recurrence of it" in page and f"Recurrence of {owned.number}" in page


def test_the_link_form_saves_and_a_stale_form_keeps_the_input(client, owned, agent, lis):
    client.force_login(agent)
    form = client.get(nc_url("record-link", owned.pk))
    page = form.content.decode()
    assert form.status_code == 200
    assert 'value="patient"' not in page and 'value="donor"' not in page
    assert 'value="participant"' not in page
    data = {
        "reason": "Link the supporting records.",
        "expected_revision": fresh(owned).revision,
        "system": lis.pk,
        "record_type": "sample",
        "identifier": "SMP-SYN-0450",
        "role": "involved",
    }
    response = client.post(nc_url("record-link", owned.pk), data)
    assert response.status_code == 302
    assert ExternalLink.objects.get().link.identifier == "SMP-SYN-0450"
    stale = client.post(nc_url("record-link", owned.pk), {**data, "identifier": "SMP-SYN-0451"})
    assert stale.status_code == 200
    page = stale.content.decode()
    assert services.STALE in page and "SMP-SYN-0451" in page
    assert ExternalLink.objects.count() == 1


def test_a_person_level_type_posted_to_the_form_is_refused(client, owned, agent, lis):
    client.force_login(agent)
    response = client.post(
        nc_url("record-link", owned.pk),
        {
            "reason": "Link the supporting records.",
            "expected_revision": fresh(owned).revision,
            "system": lis.pk,
            "record_type": "patient",
            "identifier": "PT-SYN-00001234",
            "role": "involved",
        },
    )
    assert response.status_code == 200
    assert not ExternalLink.objects.exists()


def test_the_link_form_is_not_offered_without_an_active_system(client, owned, agent):
    ExternalSystem.objects.update(is_active=False)
    client.force_login(agent)
    response = client.get(nc_url("record-link", owned.pk))
    assert response.status_code == 302 and response["Location"] == nc_url("detail", owned.pk)
    page = main(client.get(nc_url("detail", owned.pk)))
    assert nc_url("record-link", owned.pk) not in page
    assert 'aria-describedby="records-unavailable">Link a record</button>' in page
    assert "Link a record: No external system takes new links." in page


@pytest.mark.parametrize("typed", ["{number}", "{lower}", "{digits}", " {stripped} "])
def test_the_relation_form_takes_the_number_as_typed(client, owned, second, agent, typed):
    digits = str(second.pk)
    value = typed.format(
        number=second.number, lower=second.number.lower(), digits=digits, stripped=digits
    )
    client.force_login(agent)
    response = client.post(
        nc_url("relation-add", owned.pk),
        {
            "reason": "These incidents concern the same process.",
            "expected_revision": fresh(owned).revision,
            "other": value,
            "relation": "related",
        },
    )
    assert response.status_code == 302
    assert Relation.objects.get().later == second


def test_an_unknown_number_says_so_and_keeps_the_input(client, owned, agent):
    client.force_login(agent)
    response = client.post(
        nc_url("relation-add", owned.pk),
        {
            "reason": "These incidents concern the same process.",
            "expected_revision": fresh(owned).revision,
            "other": "NC-999999",
            "relation": "related",
        },
    )
    page = response.content.decode()
    assert response.status_code == 200 and "No nonconformance with that number." in page
    assert "NC-999999" in page and not Relation.objects.exists()


def test_removal_pages_for_removed_links(client, owned, second, agent):
    row = link(agent, owned)
    relation = relate(agent, owned, second)
    client.force_login(agent)
    drawn = fresh(owned).revision
    assert client.get(nc_url("record-unlink", owned.pk, row.pk)).status_code == 200
    assert client.get(nc_url("relation-remove", owned.pk, relation.pk)).status_code == 200
    response = client.post(
        nc_url("record-unlink", owned.pk, row.pk), {"expected_revision": drawn, "reason": "Wrong"}
    )
    assert response.status_code == 302
    # The relation's form, drawn before that removal, is refused as stale with the reason kept.
    stale = client.post(
        nc_url("relation-remove", owned.pk, relation.pk),
        {"expected_revision": drawn, "reason": "Typed reason"},
    )
    assert stale.status_code == 200
    assert services.STALE in stale.content.decode() and "Typed reason" in stale.content.decode()
    # A removed link's page is gone, except for a form drawn before its removal.
    assert client.get(nc_url("record-unlink", owned.pk, row.pk)).status_code == 404
    again = client.post(
        nc_url("record-unlink", owned.pk, row.pk), {"expected_revision": drawn, "reason": "Again"}
    )
    assert again.status_code == 200
    assert "no longer linked" in again.content.decode()
    # Another record's link or relation is not reachable through this record's address.
    third = raise_record(agent, title="A third record")
    assert client.get(nc_url("record-unlink", third.pk, row.pk)).status_code == 404
    assert client.get(nc_url("relation-remove", third.pk, relation.pk)).status_code == 404


def test_the_list_finds_a_record_by_a_linked_identifier(client, owned, second, agent, tech):
    link(agent, owned, identifier="LOT-SYN-77A")
    row = link(tech, second, identifier="LOT-SYN-78B")
    nc = fresh(second)
    services.unlink_record(
        actor=tech, nc=nc, expected_revision=nc.revision, external_link=row, reason="Wrong lot"
    )
    client.force_login(tech)

    def found(term):
        page = main(client.get(reverse("nonconformance:list"), {"q": term, "show": "any"}))
        return {record.number for record in (owned, second) if record.number in page}

    assert found("lot-syn-77a") == {owned.number}
    assert found("LOT-SYN-78B") == set()  # removed links are not searched
    assert found("LOT-SYN") == set()  # an identifier matches whole, not in part
    assert found("again") == {second.number}  # titles still match in part
    assert found(owned.number) == {owned.number}


def test_the_link_page_lists_the_nonconformances_while_the_module_is_on(client, owned, agent, tech):
    row = link(agent, owned)
    client.force_login(tech)
    url = reverse("link_records:link-detail", args=[row.link_id])
    page = main(client.get(url))
    assert owned.number in page and "Reviewed, not affected" in page
    LabModule.objects.update(is_enabled=False)
    page = main(client.get(url))
    assert owned.number not in page and "Nonconformances" not in page


def test_seeded_records_carry_links_and_one_relation(monkeypatch):
    from django.core.management import call_command

    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-seed-example")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "separate-synthetic-seed-example")
    call_command("seed_demo", verbosity=0)
    linked = sorted(
        ExternalLink.objects.values_list("link__identifier", "role", "nonconformance__title")
    )
    assert linked == [
        (
            "ACC-TEST-000301",
            "reviewed",
            "Specimen storage refrigerator above range overnight",
        ),
        ("ORD-TEST-000042", "reviewed", "Results reached one clinic late three times in a month"),
        ("RPT-TEST-000210", "involved", "Report sent to a former project contact"),
    ]
    assert not ExternalRecordLink.objects.filter(nonconformance_links__isnull=False, is_person=True)
    [relation] = Relation.objects.select_related("earlier", "later")
    assert (relation.earlier.title, relation.later.title, relation.kind) == (
        "Results reached one clinic late three times in a month",
        "Report sent to a former project contact",
        "related",
    )
    assert relation.later.status == Status.CLOSED
    assert AuditEvent.objects.filter(action="nonconformance.relation_added").count() == 2


# ------------------------------------------------------------------------------ kept typing


def test_the_new_forms_are_marked_with_their_keys_and_the_revision_they_show(
    client, owned, second, agent
):
    from accounts import kept
    from nonconformance.tests.test_kept_typing import drawn_revision, marker

    row = link(agent, owned)
    relation = relate(agent, owned, second)
    nc = fresh(owned)
    client.force_login(agent)
    for address, key in (
        (nc_url("record-link", nc.pk), f"nc-{nc.pk}-record-link"),
        (nc_url("record-unlink", nc.pk, row.pk), f"nc-{nc.pk}-record-{row.pk}-remove"),
        (nc_url("relation-add", nc.pk), f"nc-{nc.pk}-relation-add"),
        (
            nc_url("relation-remove", nc.pk, relation.pk),
            f"nc-{nc.pk}-relation-{relation.pk}-remove",
        ),
    ):
        page = client.get(address)
        assert page.status_code == 200, address
        token, names, _attrs = marker(page)
        data = kept._read(token)
        assert data["k"] == key and data["v"] == nc.revision == drawn_revision(page), address
        assert "expected_revision" not in names, address
    assert "system" in marker(client.get(nc_url("record-link", nc.pk)))[1]


def test_a_removal_typed_before_the_link_was_removed_comes_back_refused(owned, agent, lead):
    from nonconformance.tests.test_kept_typing import CHANGED, kept_then_signed_in

    row = link(agent, owned)
    address = nc_url("record-unlink", owned.pk, row.pk)
    browser, data = kept_then_signed_in(agent, address, {"reason": "Typed before"})
    nc = fresh(owned)
    services.unlink_record(
        actor=lead, nc=nc, expected_revision=nc.revision, external_link=row, reason="Wrong order"
    )
    page = browser.get(address)  # drawn like the form posted from before the removal
    text = page.content.decode()
    assert page.status_code == 200 and CHANGED in text and "Typed before" in text
    saved = browser.post(address, {"expected_revision": data["v"], "reason": "Typed before"})
    assert saved.status_code == 200
    assert fresh(row).removal_reason == "Wrong order"


# ------------------------------------------------------------------------------ review round 1


def test_an_upper_case_https_scheme_is_refused_on_every_path(
    owned, agent, plain_ticket, lis, admin
):
    """Review round 1, M2, as resolved in the verification round: one rule everywhere, a scheme
    not written https:// in lower case is refused with that reason (a quality record's link, a
    ticket's link, a link's correction, a system's base address), never a server error."""
    lower = ["Start the address with https:// in lower case."]
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, identifier="ARCH-SYN-45", url="HTTPS://lis.example.invalid/a/45")
    assert refused.value.message_dict["url"] == lower
    with pytest.raises(ValidationError) as refused:
        link_services.add_link(
            actor=agent,
            request_id=plain_ticket.pk,
            system=lis,
            record_type="report",
            identifier="RPT-SYN-46",
            url="Https://lis.example.invalid/r/46",
        )
    assert refused.value.message_dict["url"] == lower
    attachment, _ = link_services.add_link(
        actor=agent, request_id=plain_ticket.pk, system=lis, record_type="report", identifier="R-1"
    )
    with pytest.raises(ValidationError) as refused:
        link_services.update_link(
            actor=agent,
            link_id=attachment.link_id,
            expected_revision=attachment.link.revision,
            display_label="Report 1",
            url="HTTPS://lis.example.invalid/r/1",
            reason="Archived address",
        )
    assert refused.value.message_dict["url"] == lower
    with pytest.raises(ValidationError) as refused:
        link_services.create_system(
            actor=admin,
            key="syn-billing",
            name="Synthetic billing",
            base_url="HTTPS://b.example.invalid/",
        )
    assert refused.value.message_dict["base_url"] == lower
    assert not ExternalRecordLink.objects.filter(identifier__in=["ARCH-SYN-45", "RPT-SYN-46"])
    assert not ExternalSystem.objects.filter(key="syn-billing").exists()


def test_a_carried_link_keeps_its_record_type_in_the_database(owned, agent, plain_ticket, lis):
    """Review round 1, M3: a link a nonconformance carries, now or once, cannot change its record
    type or become person-level; a link only tickets carry is not affected by this rule."""
    carried = link(agent, owned)
    for values in ({"record_type": "sample"}, {"record_type": "patient", "is_person": True}):
        with pytest.raises(DatabaseError), transaction.atomic():
            ExternalRecordLink.objects.filter(pk=carried.link_id).update(**values)
    nc = fresh(owned)
    services.unlink_record(
        actor=agent, nc=nc, expected_revision=nc.revision, external_link=carried, reason="Wrong"
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalRecordLink.objects.filter(pk=carried.link_id).update(record_type="sample")
    ExternalRecordLink.objects.filter(pk=carried.link_id).update(display_label="Still editable")
    ticket_only, _ = link_services.add_link(
        actor=agent, request_id=plain_ticket.pk, system=lis, record_type="order", identifier="T-1"
    )
    ExternalRecordLink.objects.filter(pk=ticket_only.link_id).update(record_type="sample")
    assert fresh(ticket_only.link).record_type == "sample"


def test_an_existing_link_is_reused_with_its_own_label_and_address(
    owned, agent, lead, plain_ticket, lis
):
    """Review round 1, M4, as resolved in the verification round: as on a ticket, what is typed is
    checked, then not used when the link exists: a long identifier needs no label, a valid label
    and address are not used, an address off the system's host is refused."""
    long_identifier = "ORD-" + "7" * 196
    attachment, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=lis,
        record_type="order",
        identifier=long_identifier,
        display_label="Short ticket label",
    )
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, identifier=long_identifier, url="https://elsewhere.example.invalid/x")
    assert "url" in refused.value.message_dict
    row = link(
        agent,
        owned,
        identifier=long_identifier,
        display_label="Another label",
        url=f"{lis.base_url}orders/7",
    )
    assert row.link_id == attachment.link_id
    assert fresh(row.link).display_label == "Short ticket label" and fresh(row.link).url == ""
    third = raise_record(lead, title="Third", owner=agent)
    blank = link(agent, third, identifier=long_identifier)
    assert blank.link_id == attachment.link_id


def test_every_carrier_asks_a_label_for_a_new_long_identifier_and_none_to_reuse_it(
    owned, agent, plain_ticket, clinic, lis
):
    """Confirmation round: one label rule on every carrier. A new link whose identifier is longer
    than a label holds needs a label; reusing it needs none and keeps its own."""
    identifier = "ORD-" + "5" * 196
    for target in ({"request_id": plain_ticket.pk}, {"client_id": clinic.pk}):
        with pytest.raises(ValidationError) as refused:
            link_services.add_link(
                actor=agent, system=lis, record_type="order", identifier=identifier, **target
            )
        assert refused.value.message_dict["display_label"] == [
            "Give a label of up to 120 characters: the identifier is longer than a label holds."
        ]
    row = link(agent, owned, identifier=identifier, display_label="Long synthetic order")
    for target in ({"request_id": plain_ticket.pk}, {"client_id": clinic.pk}):
        attachment, created = link_services.add_link(
            actor=agent, system=lis, record_type="order", identifier=identifier, **target
        )
        assert not created and attachment.link_id == row.link_id
    assert fresh(row.link).display_label == "Long synthetic order"


def test_the_database_refuses_a_carrier_of_a_link_not_inserted_yet(owned, agent):
    """The verification round's M3: the reference is checked only at commit, so the insert itself
    refuses a link that does not exist yet (one inserted later in the same transaction could be
    person-level)."""
    import uuid

    with pytest.raises(DatabaseError), transaction.atomic():
        ExternalLink.objects.create(
            nonconformance=owned, link_id=uuid.uuid4(), role="involved", added_by=agent
        )
    assert not ExternalLink.objects.exists()


def test_an_empty_label_is_the_identifier_when_it_fits(owned, agent):
    """Confirmation round: an empty label is the identifier when it fits (120 characters); a new
    link with a longer identifier asks for a label; a typed label over 120 is refused."""
    fits = "LOT-" + "9" * 116
    assert link(agent, owned, identifier=fits).link.display_label == fits
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, identifier="LOT-" + "9" * 117)
    assert refused.value.message_dict["display_label"] == [
        "Give a label of up to 120 characters: the identifier is longer than a label holds."
    ]
    with pytest.raises(ValidationError) as refused:
        link(agent, owned, identifier="LOT-SYN-2", display_label="Y" * 121)
    assert refused.value.message_dict["display_label"] == ["Keep the label to 120 characters."]


def test_a_stale_relation_form_says_stale_before_what_was_chosen(owned, second, agent, lead):
    """Review round 1, L1, and its neighbours in the service: a page drawn before a change is
    refused as stale whatever was chosen (the record itself, a wrong direction, a pair already
    linked)."""
    drawn = fresh(owned)
    relate(lead, owned, second)
    for other, relation in (
        (owned, "related"),
        (second, services.RECURRENCE_OF),
        (second, "related"),
    ):
        with pytest.raises(ValidationError) as refused:
            services.add_relation(
                reason="Both incidents concern the same process.",
                actor=agent,
                nc=drawn,
                expected_revision=drawn.revision,
                other=other,
                relation=relation,
            )
        assert refused.value.messages == [services.STALE]
