"""The action owner can only read and complete their current assignments."""

from datetime import date

import pytest
from django.urls import reverse

from clients.models import Client
from core.models import LabModule
from management_reviews import services
from management_reviews.models import Action, Review
from region_access.models import RegionGrant, RegionPolicy
from tests.page_helpers import table_body

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]

MEETING = {
    "title": "Example service review",
    "held_on": date(2025, 5, 9),
    "starts_on": date(2025, 3, 1),
    "ends_on": date(2025, 4, 30),
    "participants": "Example executive group",
    "minutes": "Reviewed client directory handovers.",
    "decisions": "Agreed on additional checks.",
}


def url(name, *args):
    return reverse(f"management_reviews:{name}", args=args)


@pytest.fixture
def review(lead):
    return services.create_review(actor=lead, **MEETING)


def assign(actor, review, owner, description="Check the contact list."):
    return services.add_action(
        actor=actor,
        review=review,
        expected_revision=review.revision,
        description=description,
        owner=owner,
        due_on=review.held_on,
    )


def test_meeting_forms_counts_and_history(client, lead, tech):
    client.force_login(lead)
    new = url("create")
    assert client.get(new).status_code == 200
    invalid = client.post(new, {**MEETING, "ends_on": "2025-05-10"})
    assert "ends_on" in invalid.context["form"].errors
    assert MEETING["minutes"] in invalid.content.decode()
    assert not Review.objects.exists()
    result = client.post(new, MEETING, headers={"X-VR-Form": "1"})
    review = Review.objects.get()
    assert result.status_code == 204
    assert result["HX-Redirect"] == url("detail", review.pk)

    edit = url("edit", review.pk)
    change = {**MEETING, "expected_revision": 1, "decisions": "Keep both contact lists."}
    assert "reason" in client.post(edit, change).context["form"].errors
    assert client.post(edit, {**change, "reason": "Clarify agreement."}).status_code == 302
    form = client.get(edit).context["form"]
    assert form["decisions"].value() == change["decisions"]
    assert form["expected_revision"].value() == 2
    detail = client.get(url("detail", review.pk))
    assert b"Clarify agreement." in detail.content
    assert b"Tickets opened" in detail.content
    assert b"Service by client for April 2025" in detail.content
    assert reverse("desk:reports", query={"month": "2025-04"}).encode() in detail.content
    assert (
        reverse("record_history:detail", args=["management_review", review.pk]).encode()
        in detail.content
    )

    add = url("action-add", review.pk)
    data = {"description": "Confirm handover.", "owner": tech.pk, "due_on": review.held_on}
    stale = client.post(add, {**data, "expected_revision": 1})
    assert stale.context["form"].non_field_errors()
    assert data["description"].encode() in stale.content
    assert not Action.objects.exists()
    response = client.post(add, {**data, "expected_revision": 2})
    action = Action.objects.get()
    assert response.url == url("action-detail", action.pk)
    assert action.number.encode() in client.get(url("detail", review.pk)).content


def test_registers_only_search_and_filter_permitted_rows(client, lead, review, tech):
    assigned = assign(lead, review, tech)
    other = assign(lead, review, lead, "Send the revised checklist.")
    client.force_login(lead)
    for q in (review.number.lower(), "service"):
        response = client.get(url("list"), {"q": q})
        assert list(response.context["page_obj"]) == [review]
        assert b"2 overdue" in response.content
    assert list(client.get(url("my-actions")).context["page_obj"]) == [other]
    client.force_login(tech)
    for name in ("list", "my-actions"):
        response = client.get(url(name), {"q": assigned.number.lower(), "status": "open"})
        assert list(response.context["page_obj"]) == [assigned]
        rows = table_body(response.text)
        assert "Overdue" in rows
        assert not client.get(url(name), {"q": "revised"}).context["page_obj"]
        assert not client.get(url(name), {"status": "completed"}).context["page_obj"]
        invalid = client.get(url(name), {"status": "invalid"})
        assert b"These filters cannot be applied" in invalid.content
        assert not invalid.context["page_obj"]


def test_action_reader_has_no_meeting_details_and_cannot_correct(client, lead, review, tech):
    action = assign(lead, review, tech)
    hidden = assign(lead, review, lead, "Check next month's service schedule.")
    detail = url("action-detail", action.pk)
    complete = url("action-complete", action.pk)
    client.force_login(tech)
    for path in (url("list"), url("my-actions"), detail, complete):
        response = client.get(path)
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        html = response.content.decode()
        assert action.description in html
        for excluded in (
            review.title,
            review.participants,
            review.minutes,
            review.decisions,
            hidden.description,
            hidden.number,
            url("detail", review.pk),
            reverse("record_history:detail", args=["management_action", action.pk]),
        ):
            assert excluded not in html
    assert review.number.encode() in client.get(detail).content
    for path in (
        url("create"),
        url("detail", review.pk),
        url("edit", review.pk),
        url("action-add", review.pk),
        url("action-edit", action.pk),
        url("action-withdraw", action.pk),
    ):
        assert client.get(path).status_code == 403
        if path != url("detail", review.pk):
            assert client.post(path).status_code == 403
    assert client.get(url("action-detail", hidden.pk)).status_code == 404
    assert client.post(url("action-complete", hidden.pk)).status_code == 404
    data = {"expected_revision": 1, "outcome": "Updated the contact list."}
    assert client.post(complete, data).url == detail
    assert client.get(complete).status_code == 403
    correction = {"expected_revision": 2, "outcome": "Updated both lists."}
    assert client.post(complete, correction).status_code == 403
    client.force_login(lead)
    assert "reason" in client.post(complete, correction).context["form"].errors
    reason = "The update covered both directories."
    assert client.post(complete, {**correction, "reason": reason}).url == detail
    assert reason.encode() in client.get(detail).content
    client.force_login(tech)
    result = client.get(detail).content.decode()
    assert correction["outcome"] in result
    assert data["outcome"] not in result
    assert reason not in result


def test_reassignment_revokes_access_and_withdrawal_ends_completion(
    client, lead, review, tech, make_user
):
    action = assign(lead, review, tech)
    new_owner = make_user("colleague", "technical")
    detail = url("action-detail", action.pk)
    complete = url("action-complete", action.pk)
    edit = url("action-edit", action.pk)
    withdraw = url("action-withdraw", action.pk)
    client.force_login(lead)
    assert client.get(edit).context["form"]["owner"].value() == tech.pk
    data = {
        "expected_revision": 1,
        "owner": new_owner.pk,
        "description": "Check both addresses.",
        "due_on": action.due_on,
        "reason": "Cover the desk this week.",
    }
    assert client.post(edit, data).url == detail
    denied = client.post(withdraw, {"expected_revision": 1, "reason": "Previously checked."})
    assert denied.context["form"].non_field_errors()
    client.force_login(tech)
    assert client.get(detail).status_code == 404
    assert client.post(complete, {"expected_revision": 1, "outcome": "Done."}).status_code == 404
    assert b"No actions assigned to you" in client.get(url("list")).content
    client.force_login(lead)
    reason = "Covered by a separate decision."
    assert client.post(withdraw, {"expected_revision": 2, "reason": reason}).url == detail
    assert reason.encode() in client.get(detail).content
    client.force_login(new_owner)
    withdrawn = client.get(detail).content.decode()
    assert "Withdrawn" in withdrawn
    for excluded in (reason, data["reason"], action.description, complete):
        assert excluded not in withdrawn
    assert client.get(complete).url == detail


def test_region_limits_and_disabled_addresses(client, lead, admin, review):
    action = assign(lead, review, lead)
    client.force_login(lead)
    RegionPolicy.objects.create(is_enabled=True)
    assert review.title.encode() not in client.get(url("list")).content
    assert action.number.encode() in client.get(url("list")).content
    assert client.get(url("detail", review.pk)).status_code == 403
    RegionGrant.objects.create(user=lead, granted_by=admin)
    assert review.title.encode() in client.get(url("list")).content
    LabModule.objects.filter(key="management_reviews").update(is_enabled=False)
    for path in (
        url("list"),
        url("my-actions"),
        url("create"),
        url("detail", review.pk),
        url("edit", review.pk),
        url("action-add", review.pk),
        url("action-detail", action.pk),
        url("action-edit", action.pk),
        url("action-complete", action.pk),
        url("action-withdraw", action.pk),
    ):
        assert client.get(path).status_code == client.post(path).status_code == 404


def test_owner_lookup_and_submission_require_active_staff(client, lead, review, tech, make_user):
    lookup = reverse("lookup", args=["management-action-owners"])
    inactive = make_user("candidate-disabled", "technical", is_active=False)
    unassigned = make_user("candidate-no-role")
    portal = make_user(
        "candidate-portal", "admin", client=Client.objects.create(name="Example office")
    )
    eligible = [make_user(f"candidate-{n:02}", "technical") for n in range(21)]
    client.force_login(lead)
    first = client.get(lookup, {"q": "candidate"}).json()
    second = client.get(lookup, {"q": "candidate", "page": 2}).json()
    assert first["more"] and not second["more"]
    assert {item["value"] for item in first["results"] + second["results"]} == {
        str(user.pk) for user in eligible
    }
    for owner in (inactive, unassigned, portal):
        refused = client.post(
            url("action-add", review.pk),
            {
                "expected_revision": 1,
                "description": "Check handover.",
                "owner": owner.pk,
                "due_on": review.held_on,
            },
        )
        assert "owner" in refused.context["form"].errors
    for reader in (tech, unassigned, portal):
        client.force_login(reader)
        assert client.get(lookup, {"q": "candidate"}).status_code == 403
    client.force_login(portal)
    for path in (url("list"), url("my-actions"), url("detail", review.pk), url("create")):
        assert client.get(path).status_code == 403
