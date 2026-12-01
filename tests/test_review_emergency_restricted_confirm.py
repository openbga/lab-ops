"""Confirmation of the two emergency start forms using synthetic tickets and accounts."""

from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode

import pytest
from allauth.account.adapter import get_adapter
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from core.models import AuditEvent
from desk import emergency, emergency_views
from desk.models import EmergencyAccess, EmergencyKind
from desk.tests import test_emergency_access as patient
from desk.tests import test_emergency_restricted as sample
from jobs.models import Notice
from links.services import remove_link
from request_forms.tests.conftest import PASSWORD
from teams.models import TeamMembership
from tests.test_review_emergency_access_verify import _change_answer

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]

make_user = sample.make_user
catalog = sample.catalog
group = sample.group
logistics = sample.logistics
pickup_category = sample.pickup_category
pickup = sample.pickup
clinic = sample.clinic
portal_user = sample.portal_user
capable = sample.capable
lis = sample.lis
restricted = sample.restricted
eligible = sample.eligible

OPENING = EmergencyKind.RESTRICTED_TICKET
PATIENT = EmergencyKind.PATIENT_INFORMATION
DRAFT = "Synthetic dispatch requested a second check of the delivery time."
SUBMISSION = {
    "reason": "critical_result",
    "explanation": DRAFT,
    "confirm_password": "unused password field",
    "confirm_code": "unused code field",
}


def start_history():
    return (
        EmergencyAccess.objects.count(),
        AuditEvent.objects.filter(action="emergency_access.started").count(),
        Notice.objects.filter(topic=emergency.TOPIC).count(),
    )


def assert_no_form_output(response):
    for field, value in SUBMISSION.items():
        assert f'name="{field}"'.encode() not in response.content
        if field != "reason":
            assert value.encode() not in response.content


def check_password_calls():
    adapter = type(get_adapter())
    return patch.object(
        adapter, "reauthenticate", autospec=True, side_effect=adapter.reauthenticate
    )


@pytest.mark.parametrize(
    "state",
    [
        "patient use",
        "patient capability",
        "use and capability",
        "material cleared",
        "use and material cleared",
    ],
)
def test_settled_patient_submission_checks_no_password_and_echoes_no_fields(
    client, eligible, restricted, capable, state
):
    ticket, answer, link = restricted
    sample.opened(eligible, ticket)
    client.force_login(eligible)
    queue = "status=open"
    url = patient.start_url(ticket) + "?" + urlencode({"list": queue})
    assert client.get(url).context["form"].confirming
    if state in {"patient use", "use and capability", "use and material cleared"}:
        another = Client()
        another.force_login(eligible)
        started = another.post(url, SUBMISSION | {"confirm_password": PASSWORD})
        assert started.status_code == 302
    if state in {"patient capability", "use and capability"}:
        sample.grant(eligible, "view_patient_information")
    if state in {"material cleared", "use and material cleared"}:
        _change_answer(ticket, answer, capable, "")
        ticket.refresh_from_db()
        remove_link(
            actor=capable,
            attachment_id=link.pk,
            expected_revision=ticket.revision,
            reason_code="entered_in_error",
            note="Synthetic correction.",
        )
    before = start_history()
    with check_password_calls() as checks:
        result = client.post(url, SUBMISSION)
    assert checks.call_count == 0 and start_history() == before
    assert_no_form_output(result)
    if state in {"patient use", "use and material cleared"}:
        assert result.status_code == 302
        assert result.url == sample.detail_url(ticket) + "?" + urlencode({"list": queue})
        assert "already in force until" in str(list(get_messages(result.wsgi_request))[-1])
    else:
        assert result.status_code == 200 and result.context["form"] is None
        assert result.context["nothing_hidden"] == (state == "material cleared")
        assert result.context["holds"] == (state != "material cleared")


@pytest.mark.parametrize("state", ["use", "team", "team and use", "category opened"])
def test_settled_ticket_submission_echoes_no_fields(client, eligible, restricted, logistics, state):
    ticket, _, _ = restricted
    client.force_login(eligible)
    url = sample.open_url(ticket)
    assert client.get(url).context["form"].confirming
    if state in {"use", "team and use"}:
        sample.opened(eligible, ticket)
    if state in {"team", "team and use"}:
        TeamMembership.objects.create(team=logistics, user=eligible)
    if state == "category opened":
        ticket.category.is_restricted = False
        ticket.category.save(update_fields=["is_restricted"])
    before = start_history()
    with check_password_calls() as checks:
        result = client.post(url, SUBMISSION)
    assert checks.call_count == 0 and start_history() == before
    assert_no_form_output(result)
    if state == "use":
        assert result.status_code == 302 and result.url == sample.detail_url(ticket)
    else:
        assert result.status_code == 200 and result.context["readable"]
        assert result.context["form"] is None


@pytest.mark.parametrize("kind", [OPENING, PATIENT])
@pytest.mark.parametrize("expired", [False, True], ids=["first-start", "previous-use-ended"])
@pytest.mark.parametrize("accepted", [False, True], ids=["wrong-password", "correct-password"])
def test_a_needed_start_checks_the_password_once(
    client, eligible, restricted, kind, expired, accepted
):
    ticket, _, _ = restricted
    if kind == OPENING:
        sample.grant(eligible, "view_patient_information")
        url = sample.open_url(ticket)
        if expired:
            sample.written_use(
                eligible, ticket, started_ago=timedelta(hours=2), ends_in=-timedelta(hours=1)
            )
    else:
        sample.opened(eligible, ticket)
        url = patient.start_url(ticket)
        if expired:
            patient.ended_use(eligible, ticket)
    client.force_login(eligible)
    assert client.get(url).context["form"].confirming
    data = SUBMISSION | {"confirm_password": PASSWORD} if accepted else SUBMISSION
    before = start_history()
    with check_password_calls() as checks:
        result = client.post(url, data)
    assert checks.call_count == 1
    if accepted:
        assert result.status_code == 302 and result.url == sample.detail_url(ticket)
        use = EmergencyAccess.objects.latest("pk")
        assert (use.kind, use.reason, use.explanation) == (kind, data["reason"], DRAFT)
        assert start_history()[:2] == (before[0] + 1, before[1] + 1)
    else:
        assert start_history() == before
        assert result.status_code == 200
        form = result.context["form"]
        assert form["confirm_password"].errors and form["explanation"].value() == DRAFT
        assert DRAFT.encode() in result.content
        assert data["confirm_password"].encode() not in result.content
        assert data["confirm_code"].encode() not in result.content


@pytest.mark.parametrize("kind", [OPENING, PATIENT])
@pytest.mark.parametrize("state", ["missing", "unreadable", "readable"])
def test_refusals_take_precedence_over_confirmation(
    client, eligible, restricted, logistics, kind, state
):
    ticket, _, _ = restricted
    client.force_login(eligible)
    route = "desk:request-emergency-open" if kind == OPENING else "desk:request-emergency"
    if state == "readable":
        TeamMembership.objects.create(team=logistics, user=eligible)
        sample.grant(eligible, "view_patient_information")
    if state != "missing":
        sample.revoke(eligible, "use_emergency_access")
    pk = ticket.pk + 1000 if state == "missing" else ticket.pk
    before = start_history()
    with check_password_calls() as checks:
        result = client.post(reverse(route, args=[pk]), SUBMISSION)
    assert result.status_code == (403 if state == "readable" else 404)
    assert checks.call_count == 0 and start_history() == before
    assert_no_form_output(result)


@pytest.mark.parametrize("kind", [OPENING, PATIENT])
def test_form_offered_again_restores_only_the_two_ticket_fields(
    client, eligible, restricted, logistics, kind
):
    ticket, _, _ = restricted
    TOTP.activate(eligible, generate_totp_secret())
    client.force_login(eligible)
    if kind == PATIENT:
        sample.opened(eligible, ticket)
        url = patient.start_url(ticket)
        draw_name = "_draw"
    else:
        url = sample.open_url(ticket)
        draw_name = "_draw_open"
    assert {"confirm_password", "confirm_code"} <= client.get(url).context["form"].fields.keys()
    if kind == PATIENT:
        sample.grant(eligible, "view_patient_information")
    else:
        membership = TeamMembership.objects.create(user=eligible, team=logistics)
    draw = getattr(emergency_views, draw_name)

    def draw_after_duty_change(*args, **kwargs):
        if kind == PATIENT:
            sample.revoke(eligible, "view_patient_information")
        else:
            membership.delete()
        return draw(*args, **kwargs)

    before = start_history()
    with (
        patch.object(emergency_views, draw_name, side_effect=draw_after_duty_change),
        check_password_calls() as checks,
    ):
        result = client.post(url, SUBMISSION)
    assert result.status_code == 200 and checks.call_count == 0 and start_history() == before
    form = result.context["form"]
    assert not form.is_bound and not form.errors
    assert form.initial == {"reason": SUBMISSION["reason"], "explanation": DRAFT}
    assert DRAFT.encode() in result.content
    for name in ("confirm_password", "confirm_code"):
        assert form[name].value() is None
        assert f'name="{name}"'.encode() in result.content
        assert SUBMISSION[name].encode() not in result.content
    fresh = client.get(url)
    assert fresh.context["form"]["explanation"].value() is None
    assert DRAFT.encode() not in fresh.content


@pytest.mark.parametrize("kind", [OPENING, PATIENT])
def test_a_needed_start_reuses_a_confirmation_accepted_on_a_refused_form(
    client, eligible, restricted, kind
):
    ticket, _, _ = restricted
    if kind == PATIENT:
        sample.opened(eligible, ticket)
        url = patient.start_url(ticket)
    else:
        url = sample.open_url(ticket)
    client.force_login(eligible)
    before = start_history()
    with check_password_calls() as first_check:
        refused = client.post(url, {"reason": "other", "confirm_password": PASSWORD})
    assert first_check.call_count == 1 and start_history() == before
    assert refused.status_code == 200
    assert refused.context["form"]["explanation"].errors
    assert b'name="confirm_password"' not in refused.content
    with check_password_calls() as second_check:
        started = client.post(url, {"reason": "other", "explanation": DRAFT})
    assert second_check.call_count == 0
    assert started.status_code == 302 and started.url == sample.detail_url(ticket)
    assert EmergencyAccess.objects.latest("pk").kind == kind
    assert start_history()[:2] == (before[0] + 1, before[1] + 1)


def test_opening_page_describes_the_available_follow_up_on_a_ticket_without_patient_material(
    client, eligible, restricted, pickup, portal_user
):
    # The same public-facing description must work for all opening forms. Verify the
    # promise against the next page, without asking the opening form to inspect the ticket.
    ticket = sample.raised(portal_user, pickup, {"count": 1}, subject="Synthetic delivery window")
    client.force_login(eligible)
    start = client.get(sample.open_url(ticket))
    assert start.status_code == 200 and start.context["form"] is not None
    opened = client.post(sample.open_url(ticket), SUBMISSION | {"confirm_password": PASSWORD})
    assert opened.status_code == 302
    details = client.get(opened.url)
    assert details.status_code == 200 and details.context["read_only"]
    assert not details.context["emergency"]["offer"]
    assert patient.start_url(ticket).encode() not in details.content
    unconditional_tip = (
        b"<li>Its patient information stays hidden unless you can view patient information; "
        b"from the ticket you can also start emergency access to its patient information.</li>"
    )
    assert unconditional_tip not in b" ".join(start.content.split())
