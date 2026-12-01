"""Emergency access to a restricted ticket (desk.emergency, kind RESTRICTED_TICKET): staff the
laboratory names open one restricted ticket they cannot otherwise open, for a short fixed time
after giving a reason, and only read it; every access record of that reading names the use, and
someone else reviews it. Synthetic data only."""

import re
from datetime import timedelta
from urllib.parse import quote

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from attachments.inspection import inspect_bytes
from attachments.services import add_entry_with_files
from attachments.tests.conftest import PDF
from audit_review import emergency as review
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from desk import emergency
from desk.models import EmergencyAccess, EmergencyKind, EntryKind, ServiceRequest
from desk.selectors import openable_requests, staff_requests
from jobs.models import Notice
from links.services import add_link
from links.tests.conftest import PATIENT_KEY
from links.tests.conftest import lis as lis
from request_forms.models import FieldValue
from request_forms.tests import conftest as fixtures
from request_forms.tests.conftest import PATIENT_SENTINEL
from request_forms.tests.test_pages import raised
from taxonomy.models import RequestCategory
from teams.models import TeamMembership

pytestmark = pytest.mark.django_db

make_user = fixtures.make_user
catalog = fixtures.catalog
group = fixtures.group
logistics = fixtures.logistics
pickup_category = fixtures.pickup_category
pickup = fixtures.pickup
clinic = fixtures.clinic
portal_user = fixtures.portal_user
capable = fixtures.capable

EXPLANATION = "The synthetic clinic called about an urgent pickup; the logistics team is away."
SUBJECT = "Pickup for the synthetic clinic"
OFFER = (
    "</span> is in a restricted category, so it is not listed for you"  # the notice, not its help
)


def grant(user, codename):
    user.user_permissions.add(
        Permission.objects.get(codename=codename, content_type__app_label="accounts")
    )


def revoke(user, codename):
    user.user_permissions.remove(
        Permission.objects.get(codename=codename, content_type__app_label="accounts")
    )


@pytest.fixture
def restricted(portal_user, pickup, pickup_category, capable, lis):
    """A ticket of the logistics team with a patient-marked answer and a person-level link, its
    category then made restricted."""
    ticket = raised(portal_user, pickup, {"count": 1, "patient": PATIENT_SENTINEL}, subject=SUBJECT)
    row = FieldValue.objects.get(filled_form__request=ticket, key="patient")
    link, _ = add_link(
        actor=capable,
        request_id=ticket.pk,
        system=lis,
        record_type="patient",
        identifier=PATIENT_KEY,
    )
    RequestCategory.objects.filter(pk=pickup_category.pk).update(is_restricted=True)
    ticket.refresh_from_db()
    return ticket, row, link


@pytest.fixture
def eligible(make_user):
    user = make_user("ea_agent", "client_services")
    grant(user, "use_emergency_access")
    return user


@pytest.fixture
def ineligible(make_user):
    return make_user("ea_plain", "client_services")


@pytest.fixture
def reviewer(make_user):
    user = make_user("ea_reviewer", "technical")
    grant(user, "review_audit_records")
    return user


@pytest.fixture
def supervisor(make_user):
    return make_user("ea_supervisor", "supervisor")


def open_url(ticket):
    return reverse("desk:request-emergency-open", args=[ticket.pk])


def detail_url(ticket):
    return reverse("desk:request-detail", args=[ticket.pk])


def find(client, term):
    return client.get(reverse("desk:request-find"), {"q": term})


def opened(user, ticket):
    return emergency.start(
        actor=user,
        ticket_id=ticket.pk,
        reason="other",
        explanation=EXPLANATION,
        kind=EmergencyKind.RESTRICTED_TICKET,
    )


def written_use(user, ticket, *, started_ago, ends_in):
    """A use written as rows are (the table refuses updates), with chosen times."""
    now = timezone.now()
    return EmergencyAccess.objects.create(
        user=user,
        user_name=user.username,
        user_username=user.username,
        user_roles="Client services",
        ticket=ticket,
        kind=EmergencyKind.RESTRICTED_TICKET,
        reason="other",
        explanation="A synthetic emergency.",
        started_at=now - started_ago,
        ends_at=now + ends_in,
    )


def with_file(author, ticket):
    entry = add_entry_with_files(
        actor=author,
        request=ticket,
        kind=EntryKind.NOTE,
        body="Synthetic pickup slip attached.",
        expected_revision=ServiceRequest.objects.get(pk=ticket.pk).revision,
        files=[inspect_bytes("pickup-slip.pdf", PDF)],
    )
    return entry.attachments.get()


# Who is offered it, and what the start page says -------------------------------------------


def test_find_offers_it_only_to_an_eligible_person_who_cannot_open_the_ticket(
    client, eligible, ineligible, supervisor, restricted
):
    ticket, _, _ = restricted
    client.force_login(ineligible)
    page = find(client, ticket.number).content.decode()
    assert OFFER not in page and open_url(ticket) not in page
    assert SUBJECT not in page

    client.force_login(eligible)
    page = find(client, ticket.number).content.decode()
    assert OFFER in page and open_url(ticket) in page
    assert SUBJECT not in page  # only its number

    client.force_login(supervisor)
    response = find(client, ticket.number)
    assert response.status_code == 302 and response.url == detail_url(ticket)


def test_find_says_nothing_of_a_number_nobody_uses(client, eligible, restricted):
    client.force_login(eligible)
    page = find(client, "REQ-999999").content.decode()
    assert OFFER not in page and not re.search(r'href="/requests/\d+/emergency/open/"', page)


def test_the_start_page_answers_404_to_staff_who_may_not_use_it(client, ineligible, restricted):
    ticket, _, _ = restricted
    client.force_login(ineligible)
    assert client.get(open_url(ticket)).status_code == 404
    missing = reverse("desk:request-emergency-open", args=[ticket.pk + 1000])
    assert client.get(missing).status_code == 404
    response = client.post(open_url(ticket), {"reason": "other", "explanation": EXPLANATION})
    assert response.status_code == 404
    assert not EmergencyAccess.objects.exists()


def test_the_start_page_answers_403_for_a_ticket_one_reads_without_the_capability(
    client, make_user, restricted, logistics
):
    ticket, _, _ = restricted
    member = make_user("ea_member", "client_services")
    TeamMembership.objects.create(team=logistics, user=member)
    client.force_login(member)
    assert client.get(open_url(ticket)).status_code == 403


def test_portal_accounts_and_visitors_are_refused(client, portal_user, restricted):
    ticket, _, _ = restricted
    response = client.get(open_url(ticket))
    assert response.status_code == 302 and "login" in response.url
    client.force_login(portal_user)
    assert client.get(open_url(ticket)).status_code == 403


def test_the_start_page_shows_the_number_and_team_only(client, eligible, restricted, clinic):
    ticket, _, _ = restricted
    client.force_login(eligible)
    response = client.get(open_url(ticket))
    page = response.content.decode()
    assert response.status_code == 200
    assert ticket.number in page and "Logistics" in page
    assert "Open with emergency access" in page
    for hidden in (SUBJECT, clinic.name, "Pickup or missed pickup", PATIENT_SENTINEL):
        assert hidden not in page
    assert "no-store" in response["Cache-Control"] or "no-cache" in response["Cache-Control"]
    assert (
        client.get(reverse("desk:request-emergency-open", args=[ticket.pk + 1000])).status_code
        == 404
    )


# Starting it ----------------------------------------------------------------------------------


def test_starting_records_the_use_an_event_and_notices_then_opens_the_ticket_read_only(
    client, eligible, restricted, supervisor, reviewer, capable
):
    ticket, _, _ = restricted
    client.force_login(eligible)
    assert client.get(detail_url(ticket)).status_code == 404
    response = client.post(open_url(ticket), {"reason": "other", "explanation": EXPLANATION})
    assert response.status_code == 302 and response.url == detail_url(ticket)
    use = EmergencyAccess.objects.get()
    assert use.kind == EmergencyKind.RESTRICTED_TICKET and use.user == eligible
    assert use.ticket_id == ticket.pk and use.explanation == EXPLANATION
    assert use.ends_at - use.started_at == timedelta(minutes=emergency.MINUTES)
    event = AuditEvent.objects.get(action="emergency_access.started")
    assert event.after["kind"] == "restricted_ticket"
    assert EXPLANATION not in str(event.after) and EXPLANATION not in str(event.before)
    notices = Notice.objects.filter(topic=emergency.TOPIC)
    assert {n.recipient_id for n in notices} == {supervisor.pk, reviewer.pk, capable.pk}
    assert all(n.events == [emergency.TICKET_EVENT] for n in notices)

    page = client.get(detail_url(ticket))
    html = page.content.decode()
    assert page.status_code == 200 and SUBJECT in html
    assert "You opened this restricted ticket with emergency access until" in html
    assert page.context["read_only"] is True
    for action in ("request-assign", "request-status", "request-properties", "complaint-mark"):
        assert reverse(f"desk:{action}", args=[ticket.pk]) not in html
    assert reverse("desk:request-entry", args=[ticket.pk]) not in html
    assert reverse("link_records:request-link-add", args=[ticket.pk]) not in html
    assert reverse("request_details:edit", args=[ticket.number]) not in html
    record = AccessRecord.objects.get(account_id=eligible.pk, kind=AccessKind.TICKET)
    assert record.emergency_use_id == use.pk and record.capacity == AccessCapacity.LABORATORY


def test_the_main_change_routes_still_answer_404_during_the_use(client, eligible, restricted):
    ticket, _, _ = restricted
    opened(eligible, ticket)
    client.force_login(eligible)
    revision = ServiceRequest.objects.get(pk=ticket.pk).revision
    posts = {
        reverse("desk:request-entry", args=[ticket.pk]): {
            "kind": "note",
            "body": "A note.",
            "expected_revision": revision,
        },
        reverse("desk:request-take", args=[ticket.pk]): {"expected_revision": revision},
        reverse("desk:request-status", args=[ticket.pk]): {
            "status": "resolved",
            "expected_revision": revision,
        },
        reverse("desk:request-assign", args=[ticket.pk]): {"expected_revision": revision},
        reverse("desk:request-properties", args=[ticket.pk]): {"expected_revision": revision},
        reverse("desk:complaint-mark", args=[ticket.pk]): {"expected_revision": revision},
    }
    for url, data in posts.items():
        # A GET of the entries address sends on to the ticket, which checks its own access.
        assert client.get(url).status_code in (302, 404, 405), url
        assert client.post(url, data).status_code == 404, url
    edit = reverse("request_details:edit", args=[ticket.number])
    assert client.get(edit).status_code == 404
    add_link_url = reverse("link_records:request-link-add", args=[ticket.pk])
    assert client.get(add_link_url).status_code == 404
    ticket.refresh_from_db()
    assert ticket.revision == revision
    # Only reads: the history and Who opened it stay with supervisors.
    assert client.get(reverse("desk:request-history", args=[ticket.pk])).status_code == 404
    assert client.get(reverse("desk:request-access", args=[ticket.pk])).status_code == 404


def test_the_ticket_stays_out_of_lists_searches_and_timelines(client, eligible, restricted, clinic):
    ticket, _, _ = restricted
    opened(eligible, ticket)
    client.force_login(eligible)
    assert not staff_requests(eligible).filter(pk=ticket.pk).exists()
    assert openable_requests(eligible).filter(pk=ticket.pk).exists()
    listing = client.get(reverse("desk:request-list")).content.decode()
    assert ticket.number not in listing and SUBJECT not in listing
    search = find(client, "synthetic clinic").content.decode()
    assert SUBJECT not in search
    timeline = client.get(reverse("clients:client-detail", args=[clinic.pk])).content.decode()
    assert SUBJECT not in timeline
    # Its number still opens it.
    response = find(client, ticket.number)
    assert response.status_code == 302 and response.url == detail_url(ticket)


def test_a_file_downloads_during_the_use_and_its_record_names_it(
    client, eligible, restricted, capable, portal_user, pickup
):
    ticket, _, _ = restricted
    attachment = with_file(capable, ticket)
    other = raised(portal_user, pickup, {"count": 2, "patient": "PATIENT-OTHER-TEST"})
    elsewhere = with_file(capable, other)  # restricted too, never opened
    use = opened(eligible, ticket)
    client.force_login(eligible)
    url = reverse("attachments:download", args=[attachment.pk])
    response = client.get(url)
    assert response.status_code == 200 and response.content == PDF
    record = AccessRecord.objects.get(account_id=eligible.pk, kind=AccessKind.FILE)
    assert record.emergency_use_id == use.pk
    assert client.get(reverse("attachments:download", args=[elsewhere.pk])).status_code == 404
    assert client.get(detail_url(other)).status_code == 404


def test_it_gives_nothing_once_ended(client, eligible, restricted, capable):
    ticket, _, _ = restricted
    attachment = with_file(capable, ticket)
    written_use(eligible, ticket, started_ago=timedelta(minutes=61), ends_in=-timedelta(minutes=1))
    client.force_login(eligible)
    assert client.get(detail_url(ticket)).status_code == 404
    assert client.get(reverse("attachments:download", args=[attachment.pk])).status_code == 404
    assert find(client, ticket.number).status_code == 200  # offered again, not opened
    assert emergency.may_offer_opening(eligible, ticket.pk)


@pytest.mark.parametrize("change", ["capability", "role", "deactivate"])
def test_removing_what_makes_one_eligible_stops_it_at_once(client, eligible, restricted, change):
    ticket, _, _ = restricted
    opened(eligible, ticket)
    client.force_login(eligible)
    assert client.get(detail_url(ticket)).status_code == 200
    if change == "capability":
        revoke(eligible, "use_emergency_access")
    elif change == "role":
        eligible.groups.remove(Group.objects.get(name="client_services"))
    else:
        eligible.is_active = False
        eligible.save()
    eligible.refresh_from_db()
    assert emergency.opening(eligible, ticket.pk) is None
    assert not emergency.opened_ticket_ids(eligible).exists()
    response = client.get(detail_url(ticket))
    assert response.status_code in (302, 403, 404)  # signed out, no role, or no ticket
    if change == "capability":
        # Given back before the end, it gives again until then.
        grant(eligible, "use_emergency_access")
        assert client.get(detail_url(ticket)).status_code == 200


def test_joining_the_team_during_the_use_reads_it_the_usual_way(
    client, eligible, restricted, logistics
):
    ticket, _, _ = restricted
    opened(eligible, ticket)
    TeamMembership.objects.create(team=logistics, user=eligible)
    client.force_login(eligible)
    page = client.get(detail_url(ticket))
    assert page.status_code == 200 and page.context["read_only"] is False
    record = AccessRecord.objects.get(account_id=eligible.pk, kind=AccessKind.TICKET)
    assert record.emergency_use_id is None


# Refusals between opening the form and sending it --------------------------------------------


def test_a_start_is_refused_once_the_person_can_read_the_ticket(
    client, eligible, restricted, logistics
):
    ticket, _, _ = restricted
    client.force_login(eligible)
    assert client.get(open_url(ticket)).status_code == 200  # form drawn
    TeamMembership.objects.create(team=logistics, user=eligible)  # meanwhile
    response = client.post(open_url(ticket), {"reason": "other", "explanation": EXPLANATION})
    assert response.status_code == 200 and "Not needed" in response.content.decode()
    assert not EmergencyAccess.objects.exists()
    with pytest.raises(Exception, match="without emergency access"):
        opened(eligible, ticket)


def test_a_start_is_refused_once_the_capability_is_removed(client, eligible, restricted):
    ticket, _, _ = restricted
    client.force_login(eligible)
    assert client.get(open_url(ticket)).status_code == 200
    revoke(eligible, "use_emergency_access")
    response = client.post(open_url(ticket), {"reason": "other", "explanation": EXPLANATION})
    assert response.status_code == 404
    assert not EmergencyAccess.objects.exists()


def test_a_second_start_while_one_is_in_force_starts_nothing(client, eligible, restricted):
    ticket, _, _ = restricted
    first = opened(eligible, ticket)
    with pytest.raises(emergency.AlreadyInForce):
        opened(eligible, ticket)
    client.force_login(eligible)
    page = client.get(open_url(ticket)).content.decode()
    assert "is in force until" in page and 'name="explanation"' not in page
    response = client.post(open_url(ticket), {"reason": "other", "explanation": EXPLANATION})
    assert response.status_code == 302 and response.url == detail_url(ticket)
    assert list(EmergencyAccess.objects.all()) == [first]


def test_an_explanation_and_a_reason_are_required(client, eligible, restricted):
    ticket, _, _ = restricted
    client.force_login(eligible)
    response = client.post(open_url(ticket), {"reason": "", "explanation": " "})
    assert response.status_code == 200
    errors = response.context["form"].errors
    assert errors["reason"] == [emergency.REASON_REQUIRED]
    assert errors["explanation"] == [emergency.EXPLANATION_REQUIRED]
    assert not EmergencyAccess.objects.exists()


# Patient information on a ticket opened this way ---------------------------------------------


def test_patient_information_stays_hidden_and_can_be_started_from_the_opened_ticket(
    client, eligible, restricted
):
    ticket, row, link = restricted
    opening = opened(eligible, ticket)
    client.force_login(eligible)
    html = client.get(detail_url(ticket)).content.decode()
    assert PATIENT_SENTINEL not in html and PATIENT_KEY not in html
    assert "Use emergency access" in html  # the patient information, from the opened ticket
    reveal = reverse("request_details:reveal", args=[row.pk])
    assert client.post(reveal, HTTP_HX_REQUEST="true").status_code == 404

    start = reverse("desk:request-emergency", args=[ticket.pk])
    assert client.get(start).status_code == 200
    response = client.post(start, {"reason": "critical_result", "explanation": EXPLANATION})
    assert response.status_code == 302
    patient_use = EmergencyAccess.objects.get(kind=EmergencyKind.PATIENT_INFORMATION)
    shown = client.post(reveal, HTTP_HX_REQUEST="true")
    assert shown.status_code == 200 and PATIENT_SENTINEL in shown.content.decode()
    event = AuditEvent.objects.get(action="request_form.value_revealed")
    assert event.after["emergency"] == patient_use.pk
    record = AccessRecord.objects.get(account_id=eligible.pk, kind=AccessKind.PATIENT_ANSWER)
    assert record.emergency_use_id == opening.pk
    key = client.post(
        reverse("link_records:attachment-reveal", args=[link.pk]), HTTP_HX_REQUEST="true"
    )
    assert key.status_code == 200 and PATIENT_KEY in key.content.decode()
    record = AccessRecord.objects.get(account_id=eligible.pk, kind=AccessKind.PERSON_KEY)
    assert record.emergency_use_id == opening.pk


def test_a_holder_of_the_patient_capability_reveals_on_the_opened_ticket(
    client, make_user, restricted
):
    ticket, row, link = restricted
    holder = make_user("ea_holder", "technical")
    grant(holder, "use_emergency_access")
    grant(holder, "view_patient_information")
    use = opened(holder, ticket)
    client.force_login(holder)
    shown = client.post(reverse("request_details:reveal", args=[row.pk]), HTTP_HX_REQUEST="true")
    assert shown.status_code == 200 and PATIENT_SENTINEL in shown.content.decode()
    assert AccessRecord.objects.get(kind=AccessKind.PATIENT_ANSWER).emergency_use_id == use.pk
    # Nothing beyond that ticket: no link page, and Find by patient key does not list it.
    assert client.get(reverse("link_records:link-detail", args=[link.link_id])).status_code == 404
    found = client.post(reverse("link_records:person-search"), {"key": PATIENT_KEY})
    assert found.status_code == 200 and found.context["results"] == []


def test_a_patient_use_on_the_opened_ticket_gives_nothing_once_the_opening_ends(
    client, eligible, restricted
):
    ticket, row, link = restricted
    written_use(eligible, ticket, started_ago=timedelta(minutes=61), ends_in=-timedelta(minutes=1))
    EmergencyAccess.objects.create(
        user=eligible,
        user_name=eligible.username,
        user_username=eligible.username,
        user_roles="Client services",
        ticket=ticket,
        kind=EmergencyKind.PATIENT_INFORMATION,
        reason="other",
        explanation="A synthetic emergency.",
        started_at=timezone.now() - timedelta(minutes=10),
        ends_at=timezone.now() + timedelta(minutes=50),
    )
    client.force_login(eligible)
    assert client.get(detail_url(ticket)).status_code == 404
    reveal = reverse("request_details:reveal", args=[row.pk])
    assert client.post(reveal, HTTP_HX_REQUEST="true").status_code == 404
    key = reverse("link_records:attachment-reveal", args=[link.pk])
    assert client.post(key, HTTP_HX_REQUEST="true").status_code == 404
    assert not AuditEvent.objects.filter(action__endswith="revealed").exists()


# Review and records ------------------------------------------------------------------------


def test_the_review_page_lists_what_was_opened_under_the_use(
    client, eligible, restricted, capable, reviewer, supervisor
):
    ticket, _, _ = restricted
    attachment = with_file(capable, ticket)
    use = opened(eligible, ticket)
    client.force_login(eligible)
    client.get(detail_url(ticket))
    client.get(reverse("attachments:download", args=[attachment.pk]))
    rows = review.activity(use)
    assert [what for _, what in rows] == [
        "Opened the ticket",
        f"Downloaded a file: {attachment.download_name}",
    ]
    client.force_login(reviewer)
    page = client.get(reverse("access_review:emergency-use", args=[use.pk])).content.decode()
    assert "Opened during the use" in page and "Opened the ticket" in page
    assert "Opening the restricted ticket" in page
    listing = client.get(reverse("access_review:emergency")).content.decode()
    assert "Opening the restricted ticket" in listing

    client.force_login(supervisor)
    who = client.get(reverse("desk:request-access", args=[ticket.pk])).content.decode()
    assert "Emergency access" in who and use.number in who


def test_the_notice_names_the_ticket_and_a_fixed_phrase_only(eligible, restricted, reviewer):
    ticket, _, _ = restricted
    use = opened(eligible, ticket)
    notice = Notice.objects.get(recipient=reviewer)
    prepared = emergency.prepare_emergency_notice(notice)
    assert ticket.number in prepared.subject + prepared.body
    assert "to open this restricted ticket" in prepared.body
    assert quote(reverse("access_review:emergency-use", args=[use.pk]), safe="") in prepared.body
    for private in (EXPLANATION, eligible.username, SUBJECT, PATIENT_SENTINEL):
        assert private not in prepared.subject + prepared.body


def test_the_database_refuses_an_emergency_marker_on_a_portal_record(portal_user, restricted):
    ticket, _, _ = restricted
    with pytest.raises(IntegrityError), transaction.atomic():
        AccessRecord.objects.create(
            account_id=portal_user.pk,
            capacity=AccessCapacity.CLIENT,
            kind=AccessKind.TICKET,
            ticket_id=ticket.pk,
            emergency_use_id=1,
        )


def test_one_decision_gives_both_the_access_and_the_use_its_record_names(
    eligible, restricted, logistics
):
    ticket, row, link = restricted
    from request_forms.selectors import revealable

    assert emergency.open_grant(eligible, ticket.pk) is None
    use = opened(eligible, ticket)
    assert emergency.open_grant(eligible, ticket.pk) == use
    grant(eligible, "view_patient_information")
    found, _ = revealable(eligible, row.pk)
    assert found.emergency_opening == use
    TeamMembership.objects.create(team=logistics, user=eligible)
    assert emergency.open_grant(eligible, ticket.pk) == emergency.BY_READING
    found, _ = revealable(eligible, row.pk)
    assert found.emergency_opening is None
    assert emergency.opening(eligible, ticket.pk) is None


@pytest.mark.parametrize("change", ["capability", "role", "deactivate"])
def test_a_query_built_before_eligibility_ends_runs_without_the_ticket(
    eligible, restricted, change
):
    # Round 1 neighbour: eligibility is read when the query runs, in both directions.
    ticket, _, _ = restricted
    opened(eligible, ticket)
    tickets = openable_requests(eligible)
    if change == "capability":
        revoke(eligible, "use_emergency_access")
    elif change == "role":
        eligible.groups.remove(Group.objects.get(name="client_services"))
    else:
        type(eligible).objects.filter(pk=eligible.pk).update(is_active=False)
    assert not tickets.filter(pk=ticket.pk).exists()


@pytest.mark.confirmation
def test_a_form_sent_after_the_use_ended_starts_a_new_one_with_the_password(
    client, eligible, restricted
):
    from request_forms.tests.conftest import PASSWORD

    ticket, _, _ = restricted
    written_use(eligible, ticket, started_ago=timedelta(minutes=61), ends_in=-timedelta(minutes=1))
    client.force_login(eligible)
    data = {"reason": "other", "explanation": EXPLANATION}
    refused = client.post(open_url(ticket), data)  # no password: the form asks for it
    assert refused.status_code == 200 and refused.context["form"].errors
    response = client.post(open_url(ticket), data | {"confirm_password": PASSWORD})
    assert response.status_code == 302 and response.url == detail_url(ticket)
    assert EmergencyAccess.objects.filter(ends_at__gt=timezone.now()).count() == 1


@pytest.mark.confirmation
def test_a_form_sent_once_readable_with_a_use_in_force_checks_no_password(
    client, eligible, restricted, logistics
):
    from unittest.mock import patch

    from allauth.account.adapter import get_adapter

    ticket, _, _ = restricted
    opened(eligible, ticket)
    TeamMembership.objects.create(team=logistics, user=eligible)
    client.force_login(eligible)
    adapter = type(get_adapter())
    with patch.object(adapter, "reauthenticate", autospec=True) as check:
        response = client.post(
            open_url(ticket),
            {"reason": "other", "explanation": EXPLANATION, "confirm_password": "wrong"},
        )
    assert response.status_code == 200 and response.context["readable"]
    assert check.call_count == 0
    assert EmergencyAccess.objects.count() == 1


def test_the_form_details_panel_shows_on_the_opened_ticket_read_only(client, eligible, restricted):
    ticket, _, _ = restricted
    opened(eligible, ticket)
    client.force_login(eligible)
    page = client.get(detail_url(ticket)).content.decode()
    assert 'id="form-details-heading"' in page
    assert "Patient identifier" in page and PATIENT_SENTINEL not in page
    assert reverse("request_details:edit", args=[ticket.number]) not in page


@pytest.mark.confirmation
def test_a_stale_patient_information_form_after_the_capability_checks_no_password(
    client, eligible, restricted
):
    # Verification neighbour: the patient-information page settles this before the password too.
    from unittest.mock import patch

    from allauth.account.adapter import get_adapter

    ticket, _, _ = restricted
    opened(eligible, ticket)
    start = reverse("desk:request-emergency", args=[ticket.pk])
    client.force_login(eligible)
    assert client.get(start).context["form"] is not None
    grant(eligible, "view_patient_information")
    with patch.object(type(get_adapter()), "reauthenticate", autospec=True) as check:
        response = client.post(
            start, {"reason": "other", "explanation": EXPLANATION, "confirm_password": "wrong"}
        )
    assert response.status_code == 200 and check.call_count == 0
    assert response.context["holds"]
    assert not EmergencyAccess.objects.filter(kind=EmergencyKind.PATIENT_INFORMATION).exists()


def test_a_redrawn_patient_form_keeps_what_was_typed(client, eligible, restricted, monkeypatch):
    # Verification neighbour: a form settled as nothing to start, then offered again, keeps the
    # reason and explanation (never a confirmation field).
    ticket, _, _ = restricted
    opened(eligible, ticket)
    client.force_login(eligible)
    start = reverse("desk:request-emergency", args=[ticket.pk])
    calls = iter([False, True])
    real = emergency.has_hidden_patient_information
    monkeypatch.setattr(
        emergency, "has_hidden_patient_information", lambda t: next(calls, True) and real(t)
    )
    response = client.post(start, {"reason": "critical_result", "explanation": EXPLANATION})
    form = response.context["form"]
    assert form is not None and not form.is_bound
    assert form.initial == {"reason": "critical_result", "explanation": EXPLANATION}
    assert not EmergencyAccess.objects.filter(kind=EmergencyKind.PATIENT_INFORMATION).exists()
