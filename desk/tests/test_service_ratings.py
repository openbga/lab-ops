"""Service ratings follow the individual portal resolution, including across reopenings."""

import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import StringIO
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import Client as Browser
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from clients.models import Client, ClientSite
from core.models import AuditEvent
from desk import rating_settings, ratings, services
from desk.models import (
    Channel,
    EntryKind,
    HandoverOutcome,
    ServiceRequest,
    ShiftHandoverEnd,
    Status,
)
from desk.rating_models import Rating, RatingDecision, RatingInvitation, RatingSettings
from desk.reporting import DeskReports
from desk.story import happened_at
from region_access.models import RegionPolicy
from taxonomy.models import RequestCategory

from .test_contract import new_request
from .test_handovers import flag
from .test_portal_access_ends import end_now, grant
from .test_review_assignment_lock_order_verify3 import Held, Session

pytestmark = pytest.mark.django_db
QUESTION = b"How satisfied were you with the service on this request?"


@pytest.fixture
def admin(make_user):
    return make_user("rating_admin", "admin")


def opt_in(actor, enabled=True):
    return rating_settings.update(
        actor=actor,
        expected_revision=rating_settings.current(actor).revision,
        enabled=enabled,
        reason="Review participation in the service survey.",
    )


@pytest.fixture
def enabled(admin):
    return opt_in(admin)


def resolve(actor, ticket):
    return services.change_status(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        status=Status.RESOLVED,
        summary="Confirmed with the requester.",
    )


@pytest.fixture
def ticket(enabled, agent, clinic_portal, category):
    return resolve(agent, new_request(clinic_portal, category))


def reply(actor, ticket):
    services.add_entry(
        actor=actor,
        request=ticket,
        expected_revision=ticket.revision,
        kind=EntryKind.REPLY,
        body="Please check this again.",
    )
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN


def decide(actor, ticket, choice=Rating.SATISFIED, *, resolution=None):
    return ratings.decide(
        actor=actor,
        ticket=ticket,
        resolution_id=resolution or ratings.pending_resolution(actor=actor, ticket=ticket),
        choice=choice,
    )


def report(actor, month=None, now=None):
    reader = DeskReports(actor, now=now or timezone.now())
    period = reader.month(month or reader.today.replace(day=1))
    return dict(reader.export(period, "service-ratings").rows)


def test_admin_opt_in_reason_stale_edit_and_permissions(client, admin, make_user, clinic_portal):
    url = reverse("desk:rating-settings")
    link = f'href="{url}"'.encode()
    supervisor = make_user("rating_supervisor", "supervisor")
    for user in (supervisor, clinic_portal):
        client.force_login(user)
        assert client.get(url).status_code == client.post(url).status_code == 403
        with pytest.raises(PermissionDenied):
            rating_settings.update(actor=user, expected_revision=0, enabled=True, reason="Test")
    assert link not in client.get(reverse("portal:home")).content
    client.force_login(admin)
    assert link in client.get(reverse("desk:reports")).content
    form = client.get(url).context["form"]
    assert not form["enabled"].value() and form["expected_revision"].value() == 0
    data = {"enabled": "on", "expected_revision": 0}
    assert client.post(url, data).context["form"].has_error("reason")
    assert not RatingSettings.objects.exists()
    data["reason"] = "Ask about client service."
    assert client.post(url, data).url == reverse("desk:reports")
    event = AuditEvent.objects.get(actor=admin, action=rating_settings.ACTION)
    assert event.reason == data["reason"]
    assert event.before == {"enabled": False} and event.after == {"enabled": True}
    stale = client.post(url, {"reason": "Review results.", "expected_revision": 0})
    assert b"settings changed" in stale.content
    assert stale.context["form"]["reason"].value() == "Review results."
    assert stale.context["form"]["expected_revision"].value() == "1"
    assert rating_settings.current(admin).enabled
    RegionPolicy.objects.create(is_enabled=True)
    assert client.get(url).status_code == 403
    assert link not in client.get(reverse("desk:reports")).content
    with pytest.raises(PermissionDenied):
        rating_settings.update(actor=admin, expected_revision=1, enabled=False, reason="Pause")


def test_no_backfill_staff_intake_or_duplicate_closure(admin, agent, clinic_portal, category):
    before = resolve(agent, new_request(clinic_portal, category))
    opt_in(admin)
    assert not ratings.pending_resolution(actor=clinic_portal, ticket=before)
    for channel in (Channel.PHONE, Channel.PORTAL):
        resolve(agent, new_request(agent, category, client=clinic_portal.client, channel=channel))
    duplicate = new_request(clinic_portal, category)
    services.mark_duplicate(
        actor=agent,
        request=duplicate,
        expected_revision=duplicate.revision,
        continuing=before,
        continuing_revision=before.revision,
        reason="Same question.",
    )
    assert not RatingInvitation.objects.exists()
    assert report(admin)["Eligible resolutions"] == 0


def test_portal_one_answer_leaves_ticket_untouched_and_no_person_in_csv(
    client, admin, agent, clinic_portal, category, ticket
):
    neutral = resolve(agent, new_request(clinic_portal, category))
    skipped = resolve(agent, new_request(clinic_portal, category))
    assert RatingInvitation.objects.count() == 3
    invitation = RatingInvitation.objects.get(resolution__request=ticket)
    assert invitation.requester == clinic_portal and invitation.resolved_at == ticket.resolved_at
    assert invitation.resolution.event_data["new"] == Status.RESOLVED
    assert AuditEvent.objects.filter(
        actor=agent, action="request.rating_offered", after__resolution_id=invitation.pk
    ).exists()
    client.force_login(clinic_portal)
    url = reverse("portal:request-detail", args=[ticket.number])
    page = client.get(url, {"list": "status=resolved"})
    assert QUESTION in page.content
    question = page.content.split(QUESTION)[1].split(b"</section>", 1)[0]
    assert question.count(b'name="csrfmiddlewaretoken"') == 4
    action = page.context["rating_url"]
    assert client.get(action).status_code == 405
    csrf = Browser(enforce_csrf_checks=True)
    csrf.force_login(clinic_portal)
    assert csrf.post(action, {"rating": "neutral"}).status_code == 403
    for invalid in ("", "other", ["satisfied", "neutral"]):
        assert client.post(action, {"rating": invalid}).status_code == 302
        assert not RatingDecision.objects.exists()
    count = ticket.entries.count()
    result = client.post(action, {"rating": Rating.SATISFIED}, follow=True)
    assert b"Service rating saved." in result.content and QUESTION not in result.content
    assert result.context["list_url"].endswith("?status=resolved")
    assert b"no longer available" in client.post(action, {"rating": "neutral"}, follow=True).content
    decision = RatingDecision.objects.get()
    assert decision.rating == Rating.SATISFIED and decision.actor == clinic_portal
    assert decision.invitation_id == invitation.pk
    audit = AuditEvent.objects.get(actor=clinic_portal, action="request.service_rated")
    assert audit.after == {"resolution_id": invitation.pk} and audit.object_id == str(ticket.pk)
    version = ticket.revision, ticket.resolved_at, ticket.updated_at
    ticket.refresh_from_db()
    assert (ticket.revision, ticket.resolved_at, ticket.updated_at) == version
    assert ticket.status == Status.RESOLVED and ticket.entries.count() == count

    decide(clinic_portal, neutral, Rating.NEUTRAL)
    skip = decide(clinic_portal, skipped, ratings.SKIP)
    assert skip.rating is None
    assert not ratings.pending_resolution(actor=clinic_portal, ticket=skipped)
    assert (
        AuditEvent.objects.filter(actor=clinic_portal, action="request.rating_skipped").count() == 1
    )
    opt_in(admin, False)
    client.force_login(admin)
    page = client.get(reverse("desk:reports"))
    assert b"2 responses out of 3 eligible resolutions" in page.content
    response = client.post(
        reverse("desk:report-export", args=["service-ratings"]),
        {"month": page.context["month_key"]},
    )
    rows = list(csv.reader(StringIO(b"".join(response.streaming_content).decode("utf-8-sig"))))
    assert rows == [
        ["Measure", "Count"],
        ["Eligible resolutions", "3"],
        ["Responses", "2"],
        ["Satisfied", "1"],
        ["Neutral", "1"],
        ["Dissatisfied", "0"],
    ]
    assert (
        AuditEvent.objects.get(actor=admin, action="desk.report_exported").after["report"]
        == "service-ratings"
    )


def test_inline_rating_refusal_preserves_the_page_and_skip_also_works_without_scripts(
    client, admin, clinic_portal, ticket
):
    client.force_login(clinic_portal)
    detail = reverse("portal:request-detail", args=[ticket.number])
    action = client.get(detail).context["rating_url"]
    opt_in(admin, False)
    refused = client.post(action, {"rating": "neutral"}, headers={"HX-Request": "true"})
    assert refused.status_code == 422 and ratings.STALE.encode() in refused.content
    assert b'role="alert"' in refused.content and b"autofocus" in refused.content
    assert b"<form" not in refused.content and not RatingDecision.objects.exists()
    opt_in(admin)
    skipped = client.post(action, {"rating": ratings.SKIP}, follow=True)
    assert skipped.redirect_chain == [(detail, 302)]
    assert b"Question skipped." in skipped.content and QUESTION not in skipped.content
    assert ratings.STALE.encode() not in skipped.content
    assert RatingDecision.objects.get().rating is None


def test_reopening_invalidates_old_forms_even_in_same_instant(
    admin, agent, clinic_portal, category, enabled
):
    with happened_at(timezone.now()):
        ticket = resolve(agent, new_request(clinic_portal, category))
        first = ratings.pending_resolution(actor=clinic_portal, ticket=ticket)
        reply(clinic_portal, ticket)
        with pytest.raises(ValidationError, match="no longer available"):
            decide(clinic_portal, ticket, resolution=first)
        ticket = resolve(agent, ticket)
        second = ratings.pending_resolution(actor=clinic_portal, ticket=ticket)
        assert second and first and first != second
        with pytest.raises(ValidationError):
            decide(clinic_portal, ticket, resolution=first)
        opt_in(admin, False)
        with pytest.raises(ValidationError):
            decide(clinic_portal, ticket, resolution=second)
        reply(clinic_portal, ticket)
        ticket = resolve(agent, ticket)
        opt_in(admin)
        assert not ratings.pending_resolution(actor=clinic_portal, ticket=ticket)
        with pytest.raises(ValidationError):
            decide(clinic_portal, ticket, resolution=second)
        assert RatingInvitation.objects.count() == 2 and not RatingDecision.objects.exists()


def test_resolution_month_in_deployment_zone_preserves_older_answers(
    settings, admin, enabled, agent, clinic_portal, category
):
    settings.TIME_ZONE = "America/New_York"
    boundary = datetime(2026, 12, 1, 5, tzinfo=UTC)
    with happened_at(boundary - timedelta(microseconds=1)):
        ticket = resolve(agent, new_request(clinic_portal, category))
    with happened_at(boundary):
        older = decide(clinic_portal, ticket, Rating.DISSATISFIED)
        reply(clinic_portal, ticket)
        ticket = resolve(agent, ticket)
        recent = decide(clinic_portal, ticket)
        assert older.pk != recent.pk and older.created_at == recent.created_at
        closed = services.change_status(
            actor=agent, request=ticket, expected_revision=ticket.revision, status=Status.CLOSED
        )
        with pytest.raises(ValidationError):
            decide(clinic_portal, closed, resolution=recent.pk)
    with timezone.override("Asia/Tokyo"):
        november = report(admin, boundary.date().replace(month=11), now=boundary)
        december = report(admin, now=boundary)
    for figures in (november, december):
        assert figures["Eligible resolutions"] == figures["Responses"] == 1
    assert november["Dissatisfied"] == december["Satisfied"] == 1
    assert november["Satisfied"] == december["Dissatisfied"] == 0
    assert not closed.is_complaint


def test_only_original_portal_requester_can_answer(
    client, admin, make_user, clinic, water, ticket, clinic_portal
):
    other = make_user("other", client=clinic)
    grant(admin, other, clinic)
    outsider = make_user("outsider", client=water)
    detail = reverse("portal:request-detail", args=[ticket.number])
    action = reverse("portal:request-rate", args=[ticket.number, RatingInvitation.objects.get().pk])
    for user, status in ((other, 404), (outsider, 404), (admin, 403)):
        client.force_login(user)
        page = client.get(detail)
        if user == other:
            assert page.status_code == 200 and QUESTION not in page.content
        assert client.post(action, {"rating": Rating.SATISFIED}).status_code == status
    stale = User.objects.get(pk=clinic_portal.pk)
    User.objects.filter(pk=clinic_portal.pk).update(client=water)
    with pytest.raises(ServiceRequest.DoesNotExist):
        decide(stale, ticket, resolution=RatingInvitation.objects.get().pk)
    assert not RatingDecision.objects.exists()


@pytest.mark.parametrize("access", ["inactive", "organization", "site", "expired", "changed"])
def test_current_requester_access_at_resolution_and_submission(
    access, admin, enabled, agent, category, clinic, clinic_site, clinic_portal, client
):
    grant(admin, clinic_portal, clinic, sites=[clinic_site], whole_organization=False)
    ticket = resolve(agent, new_request(clinic_portal, category, site=clinic_site))
    waiting = new_request(clinic_portal, category, site=clinic_site)
    resolution = ratings.pending_resolution(actor=clinic_portal, ticket=ticket)
    assert resolution
    if access == "inactive":
        User.objects.filter(pk=clinic_portal.pk).update(is_active=False)
    elif access == "organization":
        Client.objects.filter(pk=clinic.pk).update(is_active=False)
    elif access == "site":
        ClientSite.objects.filter(pk=clinic_site.pk).update(is_active=False)
    elif access == "changed":
        other = ClientSite.objects.create(client=clinic, code="SECOND", name="Other office")
        grant(admin, clinic_portal, clinic, sites=[other], whole_organization=False)
    else:
        end_now(clinic_portal)
    with pytest.raises(ServiceRequest.DoesNotExist):
        decide(clinic_portal, ticket, resolution=resolution)
    if access != "inactive":
        client.force_login(clinic_portal)
        assert (
            QUESTION
            not in client.get(reverse("portal:request-detail", args=[ticket.number])).content
        )
    resolve(agent, waiting)
    assert not RatingDecision.objects.exists()
    assert RatingInvitation.objects.count() == 1


@pytest.mark.parametrize("protect", [{"is_restricted": True}, {"preset": "privacy"}])
def test_protected_at_resolution_and_later_is_never_offered_answered_or_counted(
    protect, admin, category, clinic_portal, ticket, client
):
    from django.contrib.auth.models import Permission

    admin.user_permissions.add(Permission.objects.get(codename="view_patient_information"))
    invited = resolve(admin, new_request(clinic_portal, category))
    resolution = ratings.pending_resolution(actor=clinic_portal, ticket=invited)
    decide(clinic_portal, ticket)
    waiting = new_request(clinic_portal, category)
    RequestCategory.objects.filter(pk=category.pk).update(**protect)
    resolve(admin, waiting)
    assert RatingInvitation.objects.count() == 2
    client.force_login(clinic_portal)
    page = client.get(reverse("portal:request-detail", args=[invited.number]))
    assert QUESTION not in page.content
    with pytest.raises(ServiceRequest.DoesNotExist):
        decide(clinic_portal, invited, resolution=resolution)
    assert RatingDecision.objects.count() == 1
    assert not any(report(admin).values())


def test_reporting_scope_follows_transfers_and_current_leadership(
    agent, admin, join, ticket, clinic_portal, quality, client
):
    lead = join(agent, ticket.team, lead=True)
    decide(clinic_portal, ticket)
    assert report(agent)["Responses"] == 1
    services.assign(
        actor=admin,
        request=ticket,
        team=quality,
        expected_revision=ticket.revision,
        reason="Transfer to the team that handled the pickup.",
    )
    assert not any(report(agent).values())
    assert report(admin)["Responses"] == 1
    lead.delete()
    client.force_login(agent)
    url = reverse("desk:report-export", args=["service-ratings"])
    assert client.post(url, {"month": "2026-01"}).status_code == 403
    RegionPolicy.objects.create(is_enabled=True)
    assert not any(report(admin).values())
    join(admin, quality)
    assert report(admin)["Responses"] == 1


def test_answer_audit_is_atomic_and_both_records_are_immutable(monkeypatch, ticket, clinic_portal):
    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(ratings, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            decide(clinic_portal, ticket)
    assert not RatingDecision.objects.exists()
    decision = decide(clinic_portal, ticket)
    with pytest.raises(DatabaseError), transaction.atomic():
        RatingDecision.objects.filter(pk=decision.pk).update(rating=Rating.NEUTRAL)
    with pytest.raises(DatabaseError), transaction.atomic():
        RatingDecision.objects.all().delete()
    with pytest.raises(DatabaseError), transaction.atomic():
        RatingInvitation.objects.filter(pk=decision.pk).update(resolved_at=timezone.now())
    with pytest.raises(IrreversibleError, match="Service rating records"), transaction.atomic():
        MigrationExecutor(connection).migrate([("desk", "0016_fulfilment")])
    assert RatingDecision.objects.get().rating == Rating.SATISFIED


def test_resolution_clears_the_handover_and_offers_a_rating_atomically(
    monkeypatch, enabled, category, clinic_portal, agent
):
    ticket = new_request(clinic_portal, category)
    note = flag(agent, ticket)
    ticket.refresh_from_db()
    endings = ShiftHandoverEnd.objects.filter(handover_id=note.pk)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(ratings, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            resolve(agent, ticket)
    ticket.refresh_from_db()
    assert ticket.status == Status.OPEN
    assert not ticket.entries.filter(event_action="status_changed").exists()
    assert not RatingInvitation.objects.exists()
    assert not endings.exists()
    assert not AuditEvent.objects.filter(action="request.handover_cleared").exists()

    resolved = resolve(agent, ticket)
    assert endings.get().outcome == HandoverOutcome.CLEARED
    resolution = resolved.entries.get(event_action="status_changed")
    assert ratings.pending_resolution(actor=clinic_portal, ticket=resolved) == resolution.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("on_team", [False, True])
def test_resolution_rechecks_staff_scope_after_category_restriction(
    enabled, agent, join, clinic_portal, category, on_team
):
    ticket = new_request(clinic_portal, category)
    revision = ticket.revision
    if on_team:
        join(agent, ticket.team)
    hold = Held(lambda: RequestCategory.objects.filter(pk=category.pk).update(is_restricted=True))
    change = Session(lambda: resolve(agent, ticket)).start()
    try:
        assert change.waiting_or_ended() == "waiting"
    finally:
        assert hold.release() == "done"
        change.join()
    assert change.outcome == ("done" if on_team else "not found"), change.error
    ticket.refresh_from_db()
    assert ticket.status == (Status.RESOLVED if on_team else Status.OPEN)
    assert ticket.revision == revision + int(on_team)
    assert (ticket.resolved_at is not None) == on_team
    assert ticket.entries.filter(event_action="status_changed").exists() == on_team
    assert (
        AuditEvent.objects.filter(actor=agent, action="request.status_changed").exists() == on_team
    )
    assert not RatingInvitation.objects.exists()
    assert not AuditEvent.objects.filter(action="request.rating_offered").exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_answers_save_one_decision(ticket, clinic_portal):
    resolution = RatingInvitation.objects.get().pk
    barrier = Barrier(2)

    def attempt(choice):
        try:
            barrier.wait(timeout=10)
            decide(clinic_portal, ticket, choice, resolution=resolution)
            return "saved"
        except ValidationError as exc:
            assert ratings.STALE in exc.messages
            return "stale"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = pool.map(attempt, (Rating.SATISFIED, Rating.DISSATISFIED))
    assert sorted(results) == ["saved", "stale"]
    assert RatingDecision.objects.count() == 1
    assert (
        AuditEvent.objects.filter(actor=clinic_portal, action="request.service_rated").count() == 1
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["setting", "category", "reply"])
def test_answer_waits_for_and_rechecks_current_terms(change, admin, clinic_portal, ticket):
    resolution = RatingInvitation.objects.get().pk
    if change == "setting":
        hold = Held(lambda: opt_in(admin, False))
    elif change == "category":
        hold = Held(
            lambda: RequestCategory.objects.filter(pk=ticket.category_id).update(is_restricted=True)
        )
    else:
        # Leave the caller with the resolved ticket it read before the new reply.
        held_ticket = ServiceRequest.objects.get(pk=ticket.pk)
        hold = Held(lambda: reply(clinic_portal, held_ticket))
    answer = Session(lambda: decide(clinic_portal, ticket, resolution=resolution)).start()
    try:
        assert answer.waiting_or_ended() == "waiting"
    finally:
        assert hold.release() == "done"
        answer.join()
    assert answer.outcome == ("not found" if change == "category" else "refused"), answer.error
    assert not RatingDecision.objects.exists()
