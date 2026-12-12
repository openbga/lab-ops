"""The two independent routes to a ticket, and decisions that must survive a lock wait."""

from datetime import timedelta

import pytest
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import AccessRecord, AuditEvent
from desk import lists, services
from desk.models import EntryKind, ServiceRequest
from desk.selectors import reads_client_ticket, review_requests, staff_requests
from jobs import outbox
from jobs.models import JobOutcome, JobState, Notice, NoticeStatus
from locations.models import PerformingLaboratory, Region, RegionCountry
from region_access import services as grants
from region_access.models import RegionGrant, RegionPolicy
from region_access.scope import may_read_location, ticket_recipients
from teams.models import Team, ensure_default_team

from .test_contract import new_request
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("region_admin", "admin")


@pytest.fixture
def north(db):
    region = Region.objects.create(name="North")
    RegionCountry.objects.create(region=region, country="CA")
    return region


def give(actor, user, region, **kwargs):
    return RegionGrant.objects.create(granted_by=actor, user=user, region=region, **kwargs)


def revoke(actor, grant):
    grants.revoke_grant(
        actor=actor,
        grant_id=grant.pk,
        user_id=grant.user_id,
        original_state=None,
        reason="Coverage ended",
    )


def note(actor, ticket):
    return services.add_entry(
        actor=actor,
        request=ticket,
        kind=EntryKind.NOTE,
        body="Synthetic dispatch check",
        expected_revision=ticket.revision,
    )


def test_regions_or_any_team_at_the_stored_lab(
    agent,
    admin,
    make_user,
    category,
    privacy_category,
    quality,
    join,
    north,
    clinic,
    django_assert_num_queries,
):
    south = Region.objects.create(name="South")
    RegionCountry.objects.create(region=south, country="AR")
    receiving = PerformingLaboratory.objects.create(code="ALL", name="Reference", all_regions=True)
    east = Team.objects.create(name="East", slug="east", laboratory=receiving)
    west = Team.objects.create(name="West", slug="west", laboratory=receiving)
    regional = new_request(admin, category, country="CA")
    private = new_request(admin, privacy_category, country="CA", client=clinic)
    other = new_request(admin, category, country="AR")
    unknown = new_request(admin, category, country="AU")
    category.default_team = east
    category.save(update_fields=["default_team"])
    sent = new_request(admin, category, country="AR")
    both = new_request(admin, category, country="CA")
    unplaced = new_request(admin, category)
    lead = make_user("region_lead", "supervisor")
    before = staff_requests(lead)
    review = review_requests(agent)
    assert private in review
    RegionPolicy.objects.create(is_enabled=True)
    assert not before.exists()  # policy was off when this queryset was built
    assert not staff_requests(admin).exists()  # even the creator and an administrator
    give(admin, lead, north)
    give(admin, agent, north)
    assert set(staff_requests(lead)) == {regional, both, private}
    assert set(review_requests(agent)) == {regional, both}
    assert list(User.objects.filter(reads_client_ticket(clinic.pk))) == [lead]
    join(agent, west)
    join(agent, east)
    visible = staff_requests(agent)
    with django_assert_num_queries(1):
        assert sorted(t.pk for t in visible) == sorted(
            t.pk for t in (regional, sent, both, unplaced)
        )
    assert not staff_requests(agent).filter(pk__in=[other.pk, private.pk, unknown.pk]).exists()
    join(agent, quality)
    assert set(User.objects.filter(reads_client_ticket(clinic.pk))) == {agent, lead}
    assert set(staff_requests(agent)) == {regional, private, other, unknown, sent, both, unplaced}
    give(admin, admin, None)
    assert set(lists.view_queryset(admin, {"view": "all", "region": "none"})) == {unknown, unplaced}
    assert set(User.objects.filter(ticket_recipients(unplaced))) == {admin, agent}
    assert may_read_location(admin, None, receiving.pk)
    assert not may_read_location(lead, None, receiving.pk)


def test_lapsed_grants_and_reassignment_leave_the_creator_no_access(
    client,
    admin,
    agent,
    north,
    category,
    join,
):
    ticket = new_request(agent, category, country="CA")
    inactive = give(admin, agent, None, ends_at=timezone.now() - timedelta(days=1))
    give(admin, admin, None)
    RegionPolicy.objects.create(is_enabled=True)
    assert not staff_requests(agent).exists()
    revoke(admin, inactive)
    grant = give(admin, agent, north)
    visible = staff_requests(agent)
    client.force_login(agent)
    url = reverse("desk:request-detail", args=[ticket.pk])
    assert client.get(url).status_code == 200
    record = AccessRecord.objects.get(account_id=agent.pk, ticket_id=ticket.pk)
    revoke(admin, grant)
    assert not visible.exists()
    assert client.get(url).status_code == 404
    give(admin, agent, north)
    services.correct_country(
        actor=admin,
        request=ticket,
        country="CL",
        expected_revision=ticket.revision,
        reason="Confirmed by the sender",
    )
    assert client.get(url).status_code == 404
    join(agent, ticket.team)
    assert client.get(url).status_code == 200
    other = PerformingLaboratory.objects.create(name="Coast", code="CST")
    team = Team.objects.create(slug="coast", name="Coast", laboratory=other)
    ticket.refresh_from_db()
    services.assign(
        actor=admin,
        request=ticket,
        expected_revision=ticket.revision,
        team=team,
        reason="Specialist testing",
    )
    assert client.get(url).status_code == 404
    with pytest.raises(ServiceRequest.DoesNotExist):
        note(agent, ticket)
    assert AccessRecord.objects.filter(account_id=agent.pk, ticket_id=ticket.pk).count() == 2
    assert AccessRecord.objects.filter(pk=record.pk).exists()
    assert AuditEvent.objects.filter(action="request.country_corrected", actor=admin).exists()


def test_team_and_scheduled_job_counts_match_the_readers_tickets(
    client,
    admin,
    agent,
    north,
    category,
    join,
):
    team = ensure_default_team()
    membership = join(agent, team)
    shown = new_request(agent, category, country="CA")
    hidden = new_request(agent, category, country="AU")
    ServiceRequest.objects.update(assignee=agent)
    for ticket in (shown, hidden):
        Notice.objects.create(
            recipient=agent,
            topic="desk.request",
            object_id=ticket.pk,
            reference=ticket.number,
            events=["assigned"],
            status=NoticeStatus.FAILED,
            next_attempt_at=timezone.now(),
        )
    JobState.objects.create(
        name="close_resolved_tickets",
        last_started_at=timezone.now(),
        last_outcome=JobOutcome.SUCCEEDED,
        last_counts={"closed": 19},
    )
    give(admin, admin, north)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(admin)
    response = client.get(reverse("teams:team-list"))
    assert next(t.open_count for t in response.context["teams"] if t.pk == team.pk) == 1
    response = client.get(reverse("teams:team-detail", args=[team.pk]))
    assert response.context["members"][0].open_requests == 1
    assert b"including any you cannot see" in response.content
    response = client.get(reverse("jobs:overview"))
    assert response.context["counts"]["failed"] == 1
    assert [n["reference"] for n in response.context["notices"]] == [shown.number]
    assert b"19 tickets closed" not in response.content
    response = client.post(
        reverse("teams:member-remove", args=[team.pk, membership.pk]), follow=True
    )
    assert b"2 tickets returned" not in response.content
    assert not ServiceRequest.objects.filter(assignee=agent).exists()


@pytest.mark.django_db(transaction=True)
def test_grant_revocation_in_progress_blocks_the_writer_and_defers_the_sender(
    admin,
    agent,
    north,
    category,
    settings,
    mailoutbox,
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    grant = give(admin, agent, north)
    ticket = new_request(admin, category, country="CA")
    ServiceRequest.objects.filter(pk=ticket.pk).update(assignee=agent)
    row = Notice.objects.create(
        recipient=agent,
        topic="desk.request",
        object_id=ticket.pk,
        reference=ticket.number,
        events=["assigned"],
        next_attempt_at=timezone.now(),
    )
    RegionPolicy.objects.create(is_enabled=True)
    holder = Held(lambda: revoke(admin, grant))
    writer = Session(lambda: note(agent, ticket)).start()
    try:
        assert writer.waiting_or_ended() == "waiting"
        assert outbox.attempt(row.pk) == "busy"
    finally:
        assert holder.release() == "done"
        writer.join()
    assert isinstance(writer.error, ServiceRequest.DoesNotExist)
    row.refresh_from_db()
    assert row.attempts == 0
    assert outbox.attempt(row.pk, now=row.next_attempt_at) == "not_sent"
    assert not mailoutbox
    assert not ticket.entries.filter(body="Synthetic dispatch check").exists()


@pytest.mark.django_db(transaction=True)
def test_scope_is_read_again_after_a_transfer_that_was_already_under_way(
    admin,
    agent,
    north,
    category,
):
    give(admin, agent, north)
    give(admin, admin, None)
    ticket = new_request(admin, category, country="CA")
    RegionPolicy.objects.create(is_enabled=True)
    with transaction.atomic():
        services.correct_country(
            actor=admin,
            request=ticket,
            expected_revision=ticket.revision,
            country="AU",
            reason="Confirmed the collection address",
        )
        writer = Session(lambda: note(agent, ticket)).start()
        assert writer.waiting_or_ended() == "waiting"
    writer.join()
    assert isinstance(writer.error, ServiceRequest.DoesNotExist)
    assert not ticket.entries.filter(body="Synthetic dispatch check").exists()


@pytest.mark.django_db(transaction=True)
def test_enabling_access_while_a_ticket_is_open_refuses_the_old_form(
    admin,
    agent,
    north,
    category,
):
    give(admin, agent, north)
    give(admin, admin, None)
    ticket = new_request(agent, category, country="AU")
    assert staff_requests(agent).filter(pk=ticket.pk).exists()
    with transaction.atomic():
        grants.set_policy(
            actor=admin, expected_revision=1, is_enabled=True, reason="Regional handover"
        )
        writer = Session(lambda: note(agent, ticket)).start()
        assert writer.waiting_or_ended() == "waiting"
    writer.join()
    assert isinstance(writer.error, ServiceRequest.DoesNotExist)
    assert not ticket.entries.filter(body="Synthetic dispatch check").exists()


def test_scoped_ticket_list_stays_inside_its_query_budget(
    client, admin, agent, north, category, django_assert_max_num_queries
):
    from .test_pages import TestListQueryBudget

    give(admin, agent, north)
    RegionPolicy.objects.create(is_enabled=True)
    team = ensure_default_team()
    client.force_login(agent)
    client.get(reverse("desk:request-list"), {"view": "all"})
    budget = TestListQueryBudget()
    measurements = []
    for start, stop in ((0, 10), (10, 30)):
        # Equal numbers of readable tickets and tickets from another region.
        ServiceRequest.objects.bulk_create(
            [
                ServiceRequest(
                    team=team,
                    laboratory_id=team.laboratory_id,
                    category=category,
                    created_by=agent,
                    number=f"REQ-{2 * i + index + 1:06d}",
                    subject=f"Dispatch {i}",
                    channel="phone",
                    region=region,
                )
                for i in range(start, stop)
                for index, region in enumerate((north, None))
            ]
        )
        count, response = budget.load(client, django_assert_max_num_queries)
        assert response.context["page_obj"].paginator.count == stop
        assert all(ticket.region_id == north.pk for ticket in response.context["page_obj"])
        measurements.append(count)
    assert measurements[0] == measurements[1]
