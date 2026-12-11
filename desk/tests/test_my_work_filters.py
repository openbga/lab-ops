"""The ticket list filters the My work dashboard counts through (desk.lists): "Waiting for our
answer" (answer=waiting), "Waiting on client since before" (waiting_before) and complaints with no
decision (complaint=undecided). Each is read through the list page and through view_queryset, and
each narrows what the reader may read (restricted categories stay out)."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from clients.models import PortalAccess
from desk import services
from desk.lists import laboratory_day_start, view_queryset
from desk.models import (
    ComplaintDecision,
    ContactChannel,
    ContactDirection,
    ContactOutcome,
    EntryKind,
    ServiceRequest,
    Status,
)
from desk.story import happened_at
from teams.models import ensure_default_team

from .test_contract import new_request, seen

pytestmark = pytest.mark.django_db

LIST = "desk:request-list"


@pytest.fixture
def lead(make_user):
    return make_user("lead", "supervisor")


@pytest.fixture
def outsider(make_user):
    return make_user("outsider", "technical")


@pytest.fixture
def colleague(make_user):
    return make_user("colleague", "client_services")


@pytest.fixture
def portal(clinic_portal, clinic):
    """The clinic's portal account with a whole-organization grant: without a grant it reads only
    what it raised itself, and cannot reply to a ticket the laboratory logged."""
    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    return clinic_portal


@pytest.fixture
def ticket(agent, colleague, category, clinic, join):
    join(agent, ensure_default_team())  # members may take tickets
    join(colleague, ensure_default_team())
    return new_request(agent, category, client=clinic, subject="Example ticket")


def listed(client, user, **params):
    """The pks the list page shows `user` for the filters (every ticket they may read)."""
    client.force_login(user)
    response = client.get(reverse(LIST), {"view": "all", **params})
    assert response.status_code == 200
    return response, {row.pk for row in response.context["page_obj"]}


def both_agree(client, user, **params):
    """The list page and view_queryset show the same tickets; returns their pks."""
    _, pks = listed(client, user, **params)
    assert {r.pk for r in view_queryset(user, {"view": "all", **params})} == pks
    return pks


def client_says(portal, request, body="Any news?"):
    request.refresh_from_db()
    return services.add_entry(
        actor=portal,
        request=request,
        kind=EntryKind.REPLY,
        body=body,
        expected_revision=request.revision,
    )


def lab_says(agent, request, body="We are on it."):
    request.refresh_from_db()
    return services.add_entry(
        actor=agent,
        request=request,
        kind=EntryKind.REPLY,
        body=body,
        expected_revision=request.revision,
    )


def contact(agent, request, direction, outcome=ContactOutcome.SPOKE_WITH):
    request.refresh_from_db()
    return services.add_entry(
        actor=agent,
        request=request,
        kind=EntryKind.CONTACT,
        body="Logged call.",
        expected_revision=request.revision,
        contact={
            "direction": direction,
            "channel": ContactChannel.PHONE,
            "with_whom": "Pat Example",
            "outcome": outcome,
        },
    )


def note(agent, request):
    request.refresh_from_db()
    return services.add_entry(
        actor=agent,
        request=request,
        kind=EntryKind.NOTE,
        body="Internal thought.",
        expected_revision=request.revision,
    )


def take(actor, request):
    request.refresh_from_db()
    services.take(actor=actor, request=request, expected_revision=seen(request))


def move(agent, request, status, **extra):
    request.refresh_from_db()
    return services.change_status(
        actor=agent, request=request, expected_revision=seen(request), status=status, **extra
    )


# ------------------------------------------------------------------------- answer=waiting


class TestAnswerWaiting:
    def test_the_clients_reply_waits_until_the_laboratory_answers(
        self, client, agent, portal, ticket
    ):
        assert ticket.pk not in both_agree(client, agent, answer="waiting")  # only lab entries
        client_says(portal, ticket)
        assert both_agree(client, agent, answer="waiting") == {ticket.pk}
        lab_says(agent, ticket)
        assert both_agree(client, agent, answer="waiting") == set()
        client_says(portal, ticket, "And another thing.")
        assert both_agree(client, agent, answer="waiting") == {ticket.pk}

    def test_a_withdrawn_laboratory_reply_answers_nothing(
        self, client, agent, lead, portal, ticket
    ):
        client_says(portal, ticket)
        reply = lab_says(agent, ticket)
        assert both_agree(client, agent, answer="waiting") == set()
        ticket.refresh_from_db()
        services.withdraw_reply(
            actor=lead, entry=reply, reason="Wrong ticket.", expected_revision=seen(ticket)
        )
        assert both_agree(client, agent, answer="waiting") == {ticket.pk}

    def test_a_withdrawn_client_reply_is_no_longer_waiting(
        self, client, agent, lead, portal, ticket
    ):
        entry = client_says(portal, ticket)
        ticket.refresh_from_db()
        services.withdraw_reply(
            actor=lead, entry=entry, reason="Posted in error.", expected_revision=seen(ticket)
        )
        assert both_agree(client, agent, answer="waiting") == set()

    def test_contacts_from_the_client_wait_and_reached_contacts_to_the_client_answer(
        self, client, agent, ticket
    ):
        contact(agent, ticket, ContactDirection.FROM_CLIENT)
        assert both_agree(client, agent, answer="waiting") == {ticket.pk}
        for outcome in (ContactOutcome.NO_ANSWER, ContactOutcome.MESSAGE_LEFT):
            contact(agent, ticket, ContactDirection.TO_CLIENT, outcome)
            assert both_agree(client, agent, answer="waiting") == {ticket.pk}, outcome
        for outcome in (ContactOutcome.SPOKE_WITH, ContactOutcome.MESSAGE_DELIVERED):
            contact(agent, ticket, ContactDirection.FROM_CLIENT)
            assert both_agree(client, agent, answer="waiting") == {ticket.pk}
            contact(agent, ticket, ContactDirection.TO_CLIENT, outcome)
            assert both_agree(client, agent, answer="waiting") == set(), outcome

    def test_a_laboratory_reply_before_the_clients_latest_entry_does_not_answer_it(
        self, client, agent, portal, ticket
    ):
        client_says(portal, ticket, "First question.")
        lab_says(agent, ticket)
        assert both_agree(client, agent, answer="waiting") == set()
        client_says(portal, ticket, "Second question.")
        assert both_agree(client, agent, answer="waiting") == {ticket.pk}

    def test_entries_with_the_same_time_are_ordered_by_entry(self, client, agent, portal, ticket):
        moment = timezone.now() - timedelta(hours=1)
        with happened_at(moment):
            client_says(portal, ticket)
            lab_says(agent, ticket)  # same instant, later entry: it answers
        assert both_agree(client, agent, answer="waiting") == set()
        other = new_request(agent, ticket.category, client=ticket.client, subject="Other ticket")
        with happened_at(moment):
            lab_says(agent, other)
            client_says(portal, other)  # same instant, later entry: the client's, unanswered
        assert both_agree(client, agent, answer="waiting") == {other.pk}

    def test_my_open_shows_only_the_readers_own_waiting_tickets(
        self, client, agent, colleague, portal, ticket, category, clinic
    ):
        theirs = new_request(agent, category, client=clinic, subject="Colleague's ticket")
        take(agent, ticket)
        take(colleague, theirs)
        client_says(portal, ticket)
        client_says(portal, theirs)
        assert both_agree(client, agent, answer="waiting") == {ticket.pk, theirs.pk}
        assert both_agree(client, agent, answer="waiting", view="my-open") == {ticket.pk}
        assert both_agree(client, colleague, answer="waiting", view="my-open") == {theirs.pk}

    def test_an_internal_note_after_the_clients_reply_does_not_answer(
        self, client, agent, portal, ticket
    ):
        client_says(portal, ticket)
        note(agent, ticket)
        assert both_agree(client, agent, answer="waiting") == {ticket.pk}

    def test_only_open_or_waiting_tickets_count(self, client, agent, portal, ticket):
        client_says(portal, ticket)
        for status in (Status.WAITING_CLIENT, Status.WAITING_THIRD_PARTY):
            move(agent, ticket, status)
            assert both_agree(client, agent, answer="waiting") == {ticket.pk}, status
        move(agent, ticket, Status.OPEN)
        move(agent, ticket, Status.RESOLVED, summary="Answered by phone.")
        assert both_agree(client, agent, answer="waiting") == set()
        move(agent, ticket, Status.CLOSED)
        assert both_agree(client, agent, answer="waiting") == set()

    def test_the_value_shows_as_a_chip_and_an_invalid_value_shows_nothing(
        self, client, agent, portal, ticket
    ):
        client_says(portal, ticket)
        response, pks = listed(client, agent, answer="waiting")
        assert pks == {ticket.pk}
        assert any(
            chip["name"] == "answer" and chip["value"] == "Waiting for our answer"
            for chip in response.context["active_filters"]
        )
        response, pks = listed(client, agent, answer="bogus")
        assert pks == set() and response.context["page_obj"].paginator.count == 0
        assert not response.context["filter_form"].is_valid()

    def test_a_ticket_the_reader_may_not_read_is_never_counted(
        self, client, outsider, lead, clinic, privacy_category, ticket
    ):
        # A portal account cannot read a restricted category, so the client's word is a contact.
        secret = new_request(lead, privacy_category, client=clinic, subject="Restricted")
        contact(lead, secret, ContactDirection.FROM_CLIENT)
        contact(lead, ticket, ContactDirection.FROM_CLIENT)  # control: readable by everyone
        assert both_agree(client, lead, answer="waiting") == {secret.pk, ticket.pk}
        assert both_agree(client, outsider, answer="waiting") == {ticket.pk}


# ---------------------------------------------------------------------- waiting_before=<date>


class TestWaitingBefore:
    def moment(self, day, **offset):
        return laboratory_day_start(day) + timedelta(**offset)

    @pytest.fixture
    def day(self):
        return timezone.localdate() - timedelta(days=30)

    def test_measured_to_the_start_of_the_laboratory_day(self, client, agent, ticket, day):
        with happened_at(self.moment(day, minutes=-1)):
            move(agent, ticket, Status.WAITING_CLIENT)
        assert both_agree(client, agent, waiting_before=day.isoformat()) == {ticket.pk}
        # The day before, it had not begun waiting yet.
        before = (day - timedelta(days=1)).isoformat()
        assert both_agree(client, agent, waiting_before=before) == set()

    def test_a_ticket_that_began_waiting_on_that_day_is_excluded(self, client, agent, ticket, day):
        with happened_at(self.moment(day)):  # the first instant of the day
            move(agent, ticket, Status.WAITING_CLIENT)
        assert both_agree(client, agent, waiting_before=day.isoformat()) == set()
        assert both_agree(client, agent, waiting_before=(day + timedelta(days=1)).isoformat()) == {
            ticket.pk
        }

    def test_the_latest_change_to_waiting_on_client_is_the_start_of_the_wait(
        self, client, agent, ticket, day
    ):
        with happened_at(self.moment(day, days=-3, hours=12)):
            move(agent, ticket, Status.WAITING_CLIENT)
        with happened_at(self.moment(day, days=-2, hours=12)):
            move(agent, ticket, Status.OPEN)
        with happened_at(self.moment(day, days=-1, hours=12)):
            move(agent, ticket, Status.WAITING_CLIENT)
        # Measured from the last change (day - 1, midday), not from the first.
        assert both_agree(client, agent, waiting_before=(day - timedelta(days=1)).isoformat()) == (
            set()
        )
        assert both_agree(client, agent, waiting_before=day.isoformat()) == {ticket.pk}

    def test_only_tickets_in_waiting_on_client_count(self, client, agent, ticket, day):
        with happened_at(self.moment(day, days=-5)):
            move(agent, ticket, Status.WAITING_CLIENT)
        assert both_agree(client, agent, waiting_before=day.isoformat()) == {ticket.pk}
        move(agent, ticket, Status.WAITING_THIRD_PARTY)
        assert both_agree(client, agent, waiting_before=day.isoformat()) == set()
        move(agent, ticket, Status.OPEN)
        assert both_agree(client, agent, waiting_before=day.isoformat()) == set()

    def test_a_ticket_created_in_waiting_is_measured_from_its_creation_without_a_change(
        self, client, agent, ticket, day
    ):
        # Directly in the status: no status_changed event, so the ticket's creation is used.
        ServiceRequest.objects.filter(pk=ticket.pk).update(
            status=Status.WAITING_CLIENT, created_at=self.moment(day, days=-2)
        )
        assert both_agree(client, agent, waiting_before=day.isoformat()) == {ticket.pk}

    def test_as_the_dashboard_opens_it_with_status_and_my_open(
        self, client, agent, colleague, ticket, category, clinic, day
    ):
        theirs = new_request(agent, category, client=clinic, subject="Colleague's ticket")
        recent = new_request(agent, category, client=clinic, subject="Recent wait")
        for request, owner, days in (
            (ticket, agent, -5),
            (theirs, colleague, -5),
            (recent, agent, 5),
        ):
            take(owner, request)
            with happened_at(self.moment(day, days=days)):
                move(owner, request, Status.WAITING_CLIENT)
        params = {"waiting_before": day.isoformat(), "status": "waiting_client"}
        assert both_agree(client, agent, **params) == {ticket.pk, theirs.pk}
        assert both_agree(client, agent, view="my-open", **params) == {ticket.pk}
        assert both_agree(client, colleague, view="my-open", **params) == {theirs.pk}

    def test_an_invalid_date_shows_nothing(self, client, agent, ticket, day):
        with happened_at(self.moment(day, days=-5)):
            move(agent, ticket, Status.WAITING_CLIENT)
        response, pks = listed(client, agent, waiting_before="not-a-date")
        assert pks == set() and not response.context["filter_form"].is_valid()
        response, pks = listed(client, agent, waiting_before=day.isoformat())
        assert pks == {ticket.pk}

    def test_a_ticket_the_reader_may_not_read_is_never_counted(
        self, client, outsider, lead, clinic, privacy_category, ticket, day
    ):
        secret = new_request(lead, privacy_category, client=clinic, subject="Restricted")
        with happened_at(self.moment(day, days=-5)):
            move(lead, secret, Status.WAITING_CLIENT)
            move(lead, ticket, Status.WAITING_CLIENT)  # control: readable by everyone
        assert both_agree(client, lead, waiting_before=day.isoformat()) == {secret.pk, ticket.pk}
        assert both_agree(client, outsider, waiting_before=day.isoformat()) == {ticket.pk}


# ----------------------------------------------------------------------- complaint=undecided


class TestComplaintUndecided:
    def mark(self, actor, request):
        request.refresh_from_db()
        services.set_complaint(
            actor=actor,
            request=request,
            expected_revision=seen(request),
            is_complaint=True,
            reason="The client complained.",
        )

    def decide(self, actor, request):
        request.refresh_from_db()
        services.decide_complaint(
            actor=actor,
            request=request,
            expected_revision=seen(request),
            decision=ComplaintDecision.INVESTIGATE,
            rationale="Repeated delay.",
        )

    def test_a_complaint_without_a_decision_is_listed_until_decided(
        self, client, agent, lead, ticket
    ):
        assert both_agree(client, agent, complaint="undecided") == set()  # not a complaint
        self.mark(agent, ticket)
        assert both_agree(client, agent, complaint="undecided") == {ticket.pk}
        self.decide(lead, ticket)
        assert both_agree(client, agent, complaint="undecided") == set()
        assert both_agree(client, agent, complaint="yes") == {ticket.pk}

    def test_a_resolved_complaint_is_listed_until_decided(self, client, agent, lead, ticket):
        self.mark(agent, ticket)
        move(agent, ticket, Status.RESOLVED, summary="Explained.")
        assert both_agree(client, agent, complaint="undecided") == {ticket.pk}
        self.decide(lead, ticket)
        assert both_agree(client, agent, complaint="undecided") == set()

    def test_a_closed_complaint_with_no_decision_is_left_out(self, client, agent, ticket):
        self.mark(agent, ticket)
        move(agent, ticket, Status.RESOLVED, summary="Explained.")
        # The service closes a complaint only after a reviewed decision, so an undecided closed
        # one can exist only as a row written directly: set every column the constraints need.
        ServiceRequest.objects.filter(pk=ticket.pk).update(
            status=Status.CLOSED, closed_at=timezone.now()
        )
        assert both_agree(client, agent, complaint="undecided") == set()
        assert both_agree(client, agent, complaint="yes") == {ticket.pk}

    def test_a_ticket_the_reader_may_not_read_is_never_counted(
        self, client, outsider, lead, clinic, privacy_category, ticket
    ):
        secret = new_request(lead, privacy_category, client=clinic, subject="Restricted")
        self.mark(lead, secret)
        self.mark(lead, ticket)  # control: readable by everyone
        assert both_agree(client, lead, complaint="undecided") == {secret.pk, ticket.pk}
        assert both_agree(client, outsider, complaint="undecided") == {ticket.pk}
