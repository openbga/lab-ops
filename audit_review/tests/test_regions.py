"""Regional grants in account records and signed decisions, and current scope on every reading."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse
from django.utils import timezone

from accounts import deactivation
from accounts.grant_ends import later_today
from accounts.models import SignInEvent
from audit_review import access_reviews
from audit_review.models import AccessReview, AccessScope, GrantKind
from core.concurrency import record_token
from desk.models import EmergencyAccess, EmergencyKind, EmergencyReason, EmergencyReview
from locations.models import Region, RegionCountry
from region_access.models import RegionGrant, RegionPolicy
from region_access.services import add_grant, revoke_grant
from teams.models import TeamMembership

from .conftest import enable_limits, review_permission
from .test_access_reviews import form_page, posted, sign
from .test_workspace import event, read, url

pytestmark = pytest.mark.django_db


@pytest.fixture
def north():
    region = Region.objects.create(name="Northern service")
    RegionCountry.objects.create(region=region, country="CA")
    return region


def test_region_grants_in_report_signature_and_deactivation(
    client, reviewer, agent, north, make_user
):
    admin = make_user("director", "admin", is_staff=True, is_superuser=True)
    original = sign(reviewer)
    last = later_today() + timedelta(days=2)
    grant = add_grant(
        actor=admin,
        user_id=agent.pk,
        region_id=north.pk,
        reason="Cover northern service",
        last_day=last,
    )
    add_grant(actor=admin, user_id=reviewer.pk, region_id=None, reason="Cover all sites")
    client.force_login(reviewer)
    for route in ("accounts", "accounts-export"):
        body = client.get(reverse(f"access_review:{route}")).content.decode()
        for text in (north.name, "Every region", "director", "Cover northern service", str(last)):
            assert text in body

    assert access_reviews.intact(original)
    current = sign(reviewer, remove=[f"{agent.pk}:region:{grant.pk}"])
    item = current.items.get(account=agent, kind=GrantKind.REGION)
    assert current.items.get(account=reviewer, kind=GrantKind.REGION).label == "Every region"
    assert north.name in item.label and str(last) in item.detail and "director" in item.detail
    assert "Cover northern service" in item.detail
    assert access_reviews.still_held([item]) == {item.pk: True}
    held = deactivation.holdings(agent.pk)
    assert held["regions"][0]["note"] == item.detail
    record = deactivation.deactivate(
        actor=admin, account_id=agent.pk, reason="Retired", drawn=deactivation.fingerprint(held)
    )
    assert record.held == held
    assert access_reviews.still_held([item]) == {item.pk: False}
    north.name = "New name"
    north.save()
    client.force_login(admin)
    page = client.get(reverse("admin:accounts_user_change", args=[agent.pk]))
    assert b"Northern service" in page.content
    assert access_reviews.intact(current)


def test_replaced_grant_and_changed_end_need_a_fresh_decision(
    client, reviewer, agent, north, make_user
):
    admin = make_user("director", "admin")
    args = dict(
        actor=admin,
        user_id=agent.pk,
        region_id=north.pk,
        reason="Cover",
        last_day=later_today() + timedelta(days=4),
    )
    grant = add_grant(**args)
    client.force_login(reviewer)
    sent = posted(form_page(client))
    shown = deactivation.fingerprint(deactivation.holdings(agent.pk))
    grant.refresh_from_db()
    revoke_grant(
        actor=admin,
        user_id=agent.pk,
        grant_id=grant.pk,
        original_state=record_token(grant),
        reason="End",
    )
    replacement = add_grant(**args)
    assert shown != deactivation.fingerprint(deactivation.holdings(agent.pk))
    response = client.post(reverse("access_review:review-create"), sent)
    assert b"New or changed" in response.content and not AccessReview.objects.exists()
    previous = access_reviews.reading(AccessScope.STAFF)
    RegionGrant.objects.filter(pk=replacement.pk).update(
        ends_at=replacement.ends_at - timedelta(seconds=1)
    )
    with pytest.raises(ValidationError, match="accounts or what they hold changed"):
        sign(reviewer, expected=previous.fingerprint)
    RegionGrant.objects.filter(pk=replacement.pk).update(ends_at=timezone.now() - timedelta(days=1))
    assert not sign(reviewer).items.filter(kind=GrantKind.REGION).exists()
    assert "(ended)" in deactivation.holdings(agent.pk)["regions"][0]["text"]


def test_moved_ticket_leaves_review_lists_filters_counts_and_exports(
    client, reviewer, agent, clinic, make_ticket, north
):
    clinic.country = "CA"
    clinic.save()
    ticket = make_ticket(clinic)
    read(agent, ticket, request_ref="regional-read")
    event(agent, ticket.entries.first(), action="regional_unique", request_ref="regional-entry")
    event(agent, clinic, action="client.updated", request_ref="regional-client")
    client.force_login(reviewer)
    enable_limits(reviewer, north)
    pages = {source: client.get(url(source)) for source in ("changes", "access", "people")}
    assert b"regional-entry" in pages["changes"].content
    assert b"regional-read" in pages["access"].content
    assert pages["people"].context["summary"].totals["tickets"] == 1
    assert client.get(url("access", ticket=ticket.number)).context["total"] == 1
    # Keep the client visible. Only the ticket's historical rows should disappear.
    ticket.region = None
    ticket.save(update_fields=["region"])
    for page in pages.values():
        export = client.get(page.context["export_url"])
        assert export.status_code == 200
        assert b"regional-read" not in export.content and b"regional-entry" not in export.content
    changes = client.get(url("changes", organization=clinic.pk))
    assert b"regional-client" in changes.content and b"regional-entry" not in changes.content
    assert "regional_unique" not in dict(changes.context["filter_form"].fields["action"].choices)
    assert b"No ticket has this number." in client.get(url("access", ticket=ticket.number)).content
    assert ticket.number.encode() not in client.get(url("uses-export")).content
    totals = client.get(url("people")).context["summary"].totals
    assert totals["tickets"] == 0 and totals["changes"] == 1
    RegionPolicy.objects.update(is_enabled=False)
    assert b"regional-entry" in client.get(url("changes")).content


def test_portal_reviews_and_accounts_are_scoped_but_sign_ins_remain(
    client, reviewer, north, water, clinic, make_user
):
    portal = make_user("outside", client=water)
    make_user("inside", client=clinic)
    clinic.country = "CA"
    clinic.save()
    outside = sign(reviewer, AccessScope.PORTAL, water)
    inside = sign(reviewer, AccessScope.PORTAL, clinic)
    every = sign(reviewer, AccessScope.PORTAL)
    event(reviewer, water, action="client.updated", request_ref="outside-org")
    event(reviewer, portal, action="account.updated", request_ref="outside-person")
    SignInEvent.objects.create(user=portal, kind="failed", factor="password")
    enable_limits(reviewer, north)
    client.force_login(reviewer)
    for route in ("accounts", "accounts-export", "reviews-export"):
        body = client.get(reverse(f"access_review:{route}")).content
        assert water.name.encode() not in body and clinic.name.encode() in body
    for review in (outside, every):
        for route in ("review", "review-export"):
            assert (
                client.get(reverse(f"access_review:{route}", args=[review.pk])).status_code == 404
            )
    assert client.get(reverse("access_review:review", args=[inside.pk])).status_code == 200
    for org in (None, water):
        with pytest.raises(PermissionDenied):
            sign(reviewer, AccessScope.PORTAL, org)
    assert form_page(client, "?scope=portal").context["choice"].errors
    changes = client.get(url("changes-export")).content
    assert b"outside-org" not in changes and b"outside-person" not in changes
    assert outside.number.encode() not in changes and every.number.encode() not in changes
    assert inside.number.encode() in changes
    for route in ("sign-ins-export", "people-export"):
        body = client.get(url(route)).content
        assert b"outside" in body and water.name.encode() not in body
    lookup = reverse("lookup", args=["review-accounts"])
    assert client.get(lookup, {"q": portal.username}).json()["results"] == []


def test_every_region_does_not_override_a_restricted_category(client, agent, make_ticket, water):
    ticket = make_ticket(water)
    ticket.category.is_restricted = True
    ticket.category.save(update_fields=["is_restricted"])
    agent.user_permissions.add(review_permission())
    enable_limits(agent, None)
    client.force_login(agent)
    read(agent, ticket, request_ref="restricted-read")
    assert b"restricted-read" not in client.get(url("access-export")).content
    TeamMembership.objects.create(user=agent, team=ticket.team)
    assert b"restricted-read" in client.get(url("access-export")).content


def test_emergency_use_outside_scope_is_absent_from_count_detail_and_review(
    client, reviewer, north, water, make_ticket, agent
):
    ticket = make_ticket(water)
    use = EmergencyAccess.objects.create(
        ticket=ticket,
        user=agent,
        user_name="Ada",
        user_username=agent.username,
        user_roles="Client services",
        kind=EmergencyKind.PATIENT_INFORMATION,
        reason=EmergencyReason.OTHER,
        explanation="Out of hours",
        started_at=timezone.now() - timedelta(hours=2),
        ends_at=timezone.now() - timedelta(hours=1),
    )
    client.force_login(reviewer)
    detail = reverse("access_review:emergency-use", args=[use.pk])
    assert client.get(detail).status_code == 200
    enable_limits(reviewer, north)
    page = client.get(reverse("access_review:emergency"))
    assert page.context["total"] == page.context["waiting"] == 0
    assert client.get(detail).status_code == 404
    assert client.post(detail, {"outcome": "appropriate", "note": "Checked"}).status_code == 404
    assert not EmergencyReview.objects.exists()
    assert use.number.encode() not in client.get(url("uses-export")).content


def test_deactivation_uses_current_client_scope_and_hides_previous_organization(
    client, make_user, north, water, clinic
):
    admin = make_user("director", "admin", is_staff=True, is_superuser=True)
    portal = make_user("visitor", client=clinic)
    clinic.country = "CA"
    clinic.save()
    client.force_login(admin)
    enable_limits(admin, north)
    url = reverse("admin:accounts_user_deactivate", args=[portal.pk])
    page = client.get(url)
    assert clinic.name.encode() in page.content
    drawn = page.context["form"]["drawn"].value()
    record = deactivation.deactivate(
        actor=admin, account_id=portal.pk, drawn=drawn, reason="No longer at the clinic"
    )
    assert record.held["organization_id"] == clinic.pk
    clinic.country = "US"
    clinic.save()
    assert client.get(url).status_code == 404
    # Moving the account into a visible organization does not reveal its old snapshot.
    water.country = "CA"
    water.save()
    portal.refresh_from_db()
    portal.client = water
    portal.save()
    detail = client.get(reverse("admin:accounts_user_change", args=[portal.pk]))
    record = detail.content.split(b'<div class="vr-deactivation">', 1)[1].split(b"</div>", 1)[0]
    assert b"outside your current access" in record
    assert clinic.name.encode() not in detail.content and b"No longer at the clinic" not in record


def test_deactivation_counts_only_currently_visible_tickets(
    client, make_user, north, water, agent, make_ticket
):
    admin = make_user("director", "admin", is_staff=True, is_superuser=True)
    ticket = make_ticket(water)
    ticket.assignee = agent
    ticket.save(update_fields=["assignee"])
    client.force_login(admin)
    enable_limits(admin, north)
    assert deactivation.open_tickets(agent, admin) == 0
    ticket.region = north
    ticket.save(update_fields=["region"])
    assert deactivation.open_tickets(agent, admin) == 1
