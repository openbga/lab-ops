"""The same ticket limit applies to reads, counts, owner choices and writes."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.utils import timezone

from accounts.acting import try_hold_access
from accounts.models import CapabilityEnd, User
from accounts.roles import ALL_TEAMS_CAPABILITY, EMERGENCY_CAPABILITY, REVIEW_CAPABILITY
from accounts.tests.test_grant_ends import capability, future, give, past
from clients.models import PortalAccess
from desk import emergency, lists, queues, services
from desk.models import EmergencyKind, EmergencyReason, ServiceRequest
from desk.portal_scope import portal_requests
from desk.selectors import (
    emergency_requests,
    openable_requests,
    reads_client_ticket,
    review_requests,
    staff_requests,
)
from jobs.models import Notice
from region_access.clients import staff_clients
from region_access.models import RegionGrant, RegionPolicy
from teams import access
from teams.models import TeamPolicy

from .test_contract import new_request, selection
from .test_region_scope import note
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db


@pytest.fixture
def admin(make_user):
    return make_user("team_admin", "admin")


def test_membership_limits_search_counts_owners_and_changes(
    agent, admin, category, sample_category, privacy_category, clinic, clinic_portal, join
):
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    own = new_request(admin, category, subject="Synthetic desk")
    other = new_request(agent, sample_category, client=clinic, subject="Synthetic accession")
    private = new_request(admin, privacy_category, client=clinic)
    join(agent, own.team, lead=True)
    ordinary = staff_requests(agent)
    review = review_requests(agent)
    assert ordinary.count() == 2 and review.count() == 3
    TeamPolicy.objects.create(is_enabled=True)
    assert list(ordinary) == list(review) == [own]
    assert list(portal_requests(clinic_portal)) == [other]
    assert lists.view_count(agent, "all") == 1
    assert not lists.view_queryset(agent, {"view": "all", "q": "accession"}).exists()
    filters = [{"view": "all", "team": str(ticket.team_id)} for ticket in (own, other)]
    assert queues.queue_counts(agent, filters, timezone.now())[-2:] == [1, 0]
    assert list(User.objects.filter(reads_client_ticket(clinic.pk))) == [admin]
    with pytest.raises(ServiceRequest.DoesNotExist):
        note(agent, other)
    with pytest.raises(PermissionDenied):
        services.bulk_assign(actor=agent, selected=selection([own, other]), team=other.team)
    own.refresh_from_db()
    assert own.team_id != other.team_id
    member = join(agent, private.team)
    assert set(staff_requests(agent)) == {own, private}
    assert set(User.objects.filter(reads_client_ticket(clinic.pk))) == {agent, admin}
    member.delete()
    assert not staff_requests(agent).filter(pk=private.pk).exists()


def test_only_current_grants_expand_team_scope_and_never_location_or_restriction(
    agent, admin, category, privacy_category, clinic, make_user, join, django_assert_num_queries
):
    supervisor = make_user("supervisor", "supervisor")
    no_role = make_user("no_role", is_superuser=True)
    regular = new_request(admin, category, client=clinic)
    private = new_request(admin, privacy_category)
    TeamPolicy.objects.create(is_enabled=True)
    assert set(staff_requests(supervisor)) == set(staff_requests(admin)) == {regular, private}
    give(no_role, ALL_TEAMS_CAPABILITY)
    with pytest.raises(PermissionDenied):
        staff_requests(no_role)
    recipients = User.objects.filter(access.team_recipients(regular)).exclude(pk=no_role.pk)
    choices = User.objects.filter(reads_client_ticket(clinic.pk))
    ordinary = staff_requests(agent)
    assert not ordinary.exists()
    assert set(recipients) == {admin, supervisor}
    give(agent, ALL_TEAMS_CAPABILITY, future())
    assert list(ordinary.all()) == [regular]
    assert list(review_requests(agent)) == [regular]
    assert set(choices.all()) == set(recipients.all()) == {agent, admin, supervisor}
    grant = CapabilityEnd.objects.get(user=agent)
    grant.ends_at = past()
    grant.save()
    assert not ordinary.exists()
    assert set(choices.all()) == set(recipients.all()) == {admin, supervisor}
    group = Group.objects.create(name="Temporary desk cover")
    agent.groups.add(group)
    group.permissions.add(capability(ALL_TEAMS_CAPABILITY))
    assert set(choices.all()) == set(recipients.all()) == {agent, admin, supervisor}
    assert list(ordinary.all()) == [regular]
    RegionPolicy.objects.create(is_enabled=True)
    assert not ordinary.exists() and not staff_requests(supervisor).exists()
    assert not choices.exists()
    assert not staff_clients(agent).exists()
    RegionGrant.objects.create(user=agent, granted_by=admin)
    assert list(ordinary.all()) == [regular]
    assert list(choices.all()) == [agent]
    group.permissions.clear()
    assert not ordinary.exists() and not choices.exists()
    join(agent, regular.team)
    group.permissions.add(capability(ALL_TEAMS_CAPABILITY))
    with django_assert_num_queries(1):
        assert list(ordinary.all()) == [regular]


def test_emergency_only_sets_aside_category_within_both_policies(
    agent, admin, privacy_category, make_user, join
):
    private = new_request(admin, privacy_category)
    give(agent, EMERGENCY_CAPABILITY)
    TeamPolicy.objects.create(is_enabled=True)
    assert not emergency_requests(agent).exists()
    params = dict(
        actor=agent,
        ticket_id=private.pk,
        kind=EmergencyKind.RESTRICTED_TICKET,
        reason=EmergencyReason.OTHER,
        explanation="Urgent synthetic request",
    )
    with pytest.raises(ServiceRequest.DoesNotExist):
        emergency.start(**params)
    give(agent, ALL_TEAMS_CAPABILITY)
    reviewer = make_user("reviewer", "technical")
    give(reviewer, REVIEW_CAPABILITY)
    give(reviewer, ALL_TEAMS_CAPABILITY)
    colleague = make_user("colleague", "technical")
    give(colleague, REVIEW_CAPABILITY)
    member = join(colleague, private.team)
    use = emergency.start(**params)
    notices = Notice.objects.filter(topic=emergency.TOPIC, object_id=use.pk)
    assert set(notices.values_list("recipient_id", flat=True)) == {admin.pk, colleague.pk}
    pending = notices.get(recipient=colleague)
    assert emergency.prepare_emergency_notice(pending) is not None
    member.delete()
    assert emergency.prepare_emergency_notice(pending) is None
    reading = openable_requests(agent)
    assert reading.exists() and not staff_requests(agent).exists()
    RegionPolicy.objects.create(is_enabled=True)
    assert not reading.exists()
    RegionGrant.objects.create(user=agent, granted_by=admin)
    assert reading.exists()
    agent.user_permissions.remove(capability(ALL_TEAMS_CAPABILITY))
    assert not reading.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["activation", "revocation", "member", "handover"])
def test_scope_rechecked_after_a_pending_change(agent, admin, category, quality, join, change):
    ticket = new_request(admin, category)
    if change != "activation":
        TeamPolicy.objects.create(is_enabled=True)
    if change == "activation":

        def restrict():
            access.set_policy(
                actor=admin, is_enabled=True, expected_revision=1, reason="Separate desk"
            )
    elif change == "revocation":
        give(agent, ALL_TEAMS_CAPABILITY)

        def restrict():
            agent.user_permissions.remove(capability(ALL_TEAMS_CAPABILITY))
    elif change == "member":
        restrict = join(agent, ticket.team).delete
    else:
        join(agent, ticket.team)

        def restrict():
            services.assign(
                actor=admin, request=ticket, expected_revision=ticket.revision, team=quality
            )

    assert staff_requests(agent).filter(pk=ticket.pk).exists()
    holder = Held(restrict)
    writer = Session(lambda: note(agent, ticket)).start()
    try:
        assert writer.waiting_or_ended() == "waiting"
        if change != "handover":
            from django.db import transaction

            with transaction.atomic():
                assert not try_hold_access([agent.pk])
    finally:
        assert holder.release() == "done"
        writer.join()
    assert isinstance(writer.error, ServiceRequest.DoesNotExist)
    assert not ticket.entries.filter(body="Synthetic dispatch check").exists()
