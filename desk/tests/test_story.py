"""The demonstration story (DM1, desk/story.py): what a visitor sees after a reset, whenever the
reset runs, and that two resets in a row tell the same story."""

from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.core.management import call_command

from accounts.models import User
from accounts.roles import CAPABILITIES, has_capability
from desk.models import Channel, EntryKind, ReplyTemplate, ServiceRequest, Status
from desk.portal_scope import portal_requests
from desk.selectors import staff_requests
from service_levels.selectors import annotate_clock_state
from taxonomy.choices import Priority

PASSWORD = "synthetic-test-password-only"
CLOCK_STATES = {"overdue", "due_soon", "on_track", "paused", "met", "missed"}
# The daily reset runs at 08:00 UTC (render.demo.yaml): a weekday, a Saturday and a Sunday.
RESETS = {
    "wednesday": datetime(2026, 11, 18, 8, 0, tzinfo=UTC),
    "saturday": datetime(2026, 11, 21, 8, 0, tzinfo=UTC),
    "sunday": datetime(2026, 11, 22, 8, 0, tzinfo=UTC),
}


def seed(monkeypatch, moment=None):
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    if moment is None:
        call_command("seed_demo", verbosity=0)
        return
    with mock.patch("django.utils.timezone.now", return_value=moment):
        call_command("seed_demo", verbosity=0)


def states(moment=None):
    return {r.clock_state for r in annotate_clock_state(ServiceRequest.objects.all(), now=moment)}


# The demonstration accounts that land on My work (core.dashboards).
MY_WORK_ACCOUNTS = ("demo_client_services", "demo_technical", "demo_account_manager")


def my_work(moment):
    """{row: {account: count}} of My work for the accounts that land on it and for the
    supervisor, counted as at `moment`, with every optional module on (the seed switches them
    on)."""
    from core import dashboards
    from core.modules import MODULES

    counts = {}
    with mock.patch("django.utils.timezone.now", return_value=moment):
        for name in (*MY_WORK_ACCOUNTS, "demo_supervisor"):
            reading = dashboards.read(
                User.objects.get(username=name), dict.fromkeys(MODULES, True), now=moment
            )
            for row in dashboards.MY_WORK.rows():
                if row.shown_to(reading):
                    counts.setdefault(row.key, {})[name] = dashboards.count_row(row, reading).count
    return counts


def nothing_to_count(counts):
    """The rows of `counts` (my_work) that count nothing where they should: for every one of the
    three accounts that see them, or, where none of the three does, for the supervisor."""
    missing = []
    for row, by_account in counts.items():
        workers = {name: n for name, n in by_account.items() if name in MY_WORK_ACCOUNTS}
        if not any((workers or by_account).values()):
            missing.append(row)
    return missing


@pytest.mark.django_db
@pytest.mark.parametrize("day", list(RESETS))
def test_every_clock_state_and_my_work_row_whenever_the_reset_runs(monkeypatch, day):
    moment = RESETS[day]
    seed(monkeypatch, moment)
    assert states(moment) >= CLOCK_STATES, day
    # Later in the day a pickup is still due soon (their due times are staggered).
    assert "due_soon" in states(moment + timedelta(hours=10)), day
    # My work: every row counts something for at least one of the accounts that land on it
    # (a row only supervisors see, for the supervisor), each of the three has a ticket where the
    # client spoke last, and client services, the desk's own account, has every desk row counting.
    counts = my_work(moment)
    assert not nothing_to_count(counts), (day, counts)
    assert all(counts["waiting-for-answer"][name] for name in MY_WORK_ACCOUNTS), (day, counts)
    for row in ("my-open", "unassigned", "complaints-undecided", "waiting-on-client"):
        assert counts[row]["demo_client_services"], (day, row, counts)
    # The same on the following days, until the next reset: nothing here depends on the hour.
    later = my_work(moment + timedelta(hours=23))
    assert not nothing_to_count(later), (day, later)


@pytest.mark.django_db
def test_the_story_covers_what_a_visitor_should_see(monkeypatch):
    seed(monkeypatch)
    assert set(ReplyTemplate.objects.values_list("kind", "team__slug", "name")) == {
        (EntryKind.REPLY, None, "Confirm receipt"),
        (EntryKind.NOTE, "client-services", "Service desk handoff"),
    }
    requests = ServiceRequest.objects.all()
    assert set(requests.values_list("status", flat=True)) == set(Status.values)
    assert set(requests.values_list("priority", flat=True)) == set(Priority.values)
    assert set(requests.values_list("channel", flat=True)) == set(Channel.values)
    example = requests.get(subject="Result not received for order ORD-TEST-000042")
    assert example.tag_assignments.get().tag.name == "Delivery issue"
    duplicate = requests.get(subject="Replacement requisition pads")
    assert duplicate.status == Status.CLOSED
    assert duplicate.duplicate_of.subject == "Wrong form in the requisition pads"
    assert duplicate.duplicate_of.follow_up_of_id is not None
    assert set(
        requests.filter(problem_reason__isnull=False).values_list(
            "category__key", "problem_reason__name"
        )
    ) == {
        ("sample-problem", "Follow-up requested"),
        ("requisition-information", "Missing provider information"),
    }
    assert list(
        example.time_entries.order_by("minutes").values_list(
            "minutes", "entry__kind", "person__username"
        )
    ) == [
        (10, EntryKind.REPLY, "demo_client_services"),
        (15, EntryKind.NOTE, "demo_client_services"),
    ]
    # Both the waiting and completed examples use the same reporting choice at intake.
    reviewed = requests.get(subject="Training access for three example accounts")
    assert reviewed.filled_form.reporting_field.key == "accounts"
    assert reviewed.approval_attempts.get().end.outcome == "approved"
    # Complaints: one awaiting its independent review, one reviewed and closed, and one
    # received and acknowledged with no decision recorded yet.
    complaints = requests.filter(is_complaint=True)
    assert complaints.filter(status=Status.OPEN, complaint_review__isnull=True).exists()
    assert complaints.filter(
        complaint_review__reviewed_at__isnull=True, complaint_review__decision="investigate"
    ).exists()
    assert complaints.filter(
        status=Status.CLOSED, complaint_review__reviewed_at__isnull=False
    ).exists()
    # A withdrawn reply and private patient links for the desk and disclosure examples.
    assert requests.filter(entries__withdrawn_at__isnull=False).exists()
    from links.models import LinkAttachment

    patients = LinkAttachment.objects.filter(link__record_type="patient")
    assert patients.count() == 2
    for category, identifier in (
        ("missing-result", "PT-TEST-00004821"),
        ("privacy-accounting", "TEST-ACCOUNTING-4791"),
    ):
        patient = patients.select_related("link").get(request__category__key=category)
        assert patient.link.identifier == identifier and not patient.link.url
        assert patient.is_person and not patient.shown_to_client
    assert LinkAttachment.objects.filter(link__record_type="order").exists()
    assert LinkAttachment.objects.filter(link__record_type="sample").exists()
    assert LinkAttachment.objects.filter(link__record_type="report").count() >= 2
    holders = {
        (user.username, code)
        for user in User.objects.all()
        for code in CAPABILITIES
        if has_capability(user, code)
    }
    # Client services holds emergency access only, so the demonstration can show it. Technical
    # staff approve controlled documents (documents.seed).
    assert {name for name, _ in holders} == {
        "demo_supervisor",
        "demo_client_services",
        "demo_technical",
    }
    assert {code for name, code in holders if name == "demo_technical"} == {
        "approve_procedures",
        "approve_policies",
        "approve_forms",
        "approve_external_documents",
        "approve_client_instructions",
    }
    assert {code for name, code in holders if name == "demo_client_services"} == {
        "use_emergency_access"
    }


@pytest.mark.django_db
def test_who_sees_what(monkeypatch):
    seed(monkeypatch)
    users = User.objects.in_bulk(
        ["demo_technical", "demo_supervisor", "demo_client", "demo_client_water"],
        field_name="username",
    )
    privacy = ServiceRequest.objects.get(category__key="privacy-request")
    assert privacy not in staff_requests(users["demo_technical"])
    assert privacy in staff_requests(users["demo_supervisor"])

    clinic = portal_requests(users["demo_client"])
    assert clinic.exists() and set(clinic.values_list("client__account_number", flat=True)) == {
        "EXCLIN"
    }
    assert clinic.filter(channel=Channel.PORTAL, created_by=users["demo_client"]).exists()

    water = portal_requests(users["demo_client_water"])
    south = ServiceRequest.objects.get(subject="Bottle kits for the south plant")
    assert south not in water  # scoped to the north plant
    assert water.filter(site__code="NORTH").count() >= 2
    # Each portal account has its own conversation: replies from both sides it may read.
    for account in ("demo_client", "demo_client_water"):
        visible = portal_requests(users[account])
        assert visible.filter(
            entries__kind=EntryKind.REPLY, entries__author__client__isnull=True
        ).exists(), account
    assert (
        water.filter(entries__author=users["demo_client_water"], entries__kind="reply").count() >= 2
    )  # raised it and answered the laboratory


def fingerprint():
    from request_forms.models import RequestTemplate

    rows = annotate_clock_state(ServiceRequest.objects.order_by("pk"))
    requests = [
        (r.number, r.subject, r.status, r.priority, r.channel, r.clock_state, r.entries.count())
        for r in rows
    ]
    # Which organizations each request form is offered to (request_forms.seed).
    offers = {
        template.key: (
            tuple(sorted(template.clients.values_list("account_number", flat=True))),
            tuple(template.organization_types),
        )
        for template in RequestTemplate.objects.all()
    }
    return requests, offers


@pytest.mark.django_db(transaction=True)
def test_two_resets_in_a_row_tell_the_same_story(monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "separate-admin-password-only")
    call_command("reset_demo", interactive=False, verbosity=0)
    first = fingerprint()
    call_command("reset_demo", interactive=False, verbosity=0)
    assert fingerprint() == first and len(first[0]) >= 25
    assert first[1]["material-request"] == (("EXRES",), ())
    assert first[1]["bottle-kit-order"] == (("EXWATER",), ("consulting",))


@pytest.mark.django_db
def test_requests_raised_with_forms(monkeypatch):
    from desk.fulfilment import portal_fulfilment
    from desk.models import FulfilmentStatus
    from request_forms.models import FieldValue, FilledForm
    from request_forms.selectors import staff_values

    seed(monkeypatch)
    forms = FilledForm.objects.select_related("request", "request__created_by")
    keys = set(forms.values_list("template_key", flat=True))
    assert {
        "pickup",
        "urgent-pickup",
        "supply-order",
        "bottle-kit-order",
        "result-question",
        "technical-support",
        "result-status",
        "add-on",
    } <= keys
    # Each portal account raised at least one, so "Request again" has something to copy.
    raisers = {f.request.created_by.username for f in forms if f.request.channel == "portal"}
    assert {"demo_client", "demo_client_water"} <= raisers
    # Items with quantities, staff answers in shown fields, and a correction with its reason.
    assert FieldValue.objects.filter(kind="items", superseded_at__isnull=True).count() >= 2
    assert FieldValue.objects.filter(key="tracking", superseded_at__isnull=True).count() >= 2
    assert FieldValue.objects.filter(superseded_at__isnull=False).exists()
    # The follow-up has its own order. It does not inherit the first order's fulfilment.
    original = forms.get(request__subject="Requisition forms")
    replacement = forms.get(request__follow_up_of=original.request)
    for order, status in (
        (original, FulfilmentStatus.FILLED),
        (replacement, FulfilmentStatus.REQUESTED),
    ):
        [pads] = order.values.get(key="items", superseded_at=None).value
        assert (pads["name"], pads["quantity"]) == ("Requisition forms", 2)
        assert portal_fulfilment(actor=order.created_by, request=order.request) == status
    # The phone call logged with details not known shows what is still needed.
    call = forms.get(template_key="result-status").request
    supervisor = User.objects.get(username="demo_supervisor")
    assert staff_values(call, supervisor).missing


@pytest.mark.django_db
def test_seeded_reviews_and_assignments_respect_team_membership(monkeypatch):
    from desk import services
    from teams.models import TeamMembership

    seed(monkeypatch)
    # Every recorded complaint review still counts: no reviewer was later the assignee.
    for request in ServiceRequest.objects.filter(complaint_review__reviewed_at__isnull=False):
        assert services.review_counts(request, request.complaint_review), request.number
    # Nobody is the assignee of a request in a team they do not belong to.
    for request in ServiceRequest.objects.exclude(assignee=None).exclude(status=Status.CLOSED):
        assert TeamMembership.objects.filter(team=request.team, user=request.assignee).exists(), (
            request.number
        )
