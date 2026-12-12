"""Staff setup, ticket actions and their refusal states."""

import pytest
from django.urls import reverse

from clients.models import PortalAccess
from desk.models import Status
from desk.problem_reasons import services
from desk.problem_reasons.models import ProblemReason
from taxonomy.models import RequestCategory

from .test_contract import new_request, set_status

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager(make_user):
    return make_user("reason-manager", "admin")


@pytest.fixture
def requisition(group):
    return RequestCategory.objects.create(
        key="requisition-information", name="Requisition information", parent=group
    )


def setup(page, problem_reason=None):
    return reverse(f"problem_reasons:{page}", args=[problem_reason.pk] if problem_reason else [])


def ticket_url(ticket, page="problem-reason"):
    return reverse(f"desk:request-{page}", args=[ticket.pk])


def draw_post(client, ticket, problem_reason, **extra):
    return {
        **client.get(ticket_url(ticket)).context["form"].initial,
        "problem_reason": services.applied_version(problem_reason),
        **extra,
    }


def test_setup_requires_admin_and_uses_category_and_status_filters(
    client, manager, agent, clinic_portal, category, sample_category, requisition
):
    client.force_login(manager)
    assert b"No problem reasons yet" in client.get(setup("list")).content
    new = setup("create")
    form = client.get(new).context["form"]
    assert set(form.fields["category"].queryset) == {sample_category, requisition}
    data = {"name": "Missing reference", "category": sample_category.pk}
    assert client.post(new, {**data, "category": category.pk}).context["form"].errors["category"]
    response = client.post(new, data)
    item = ProblemReason.objects.get(category=sample_category)
    assert response.url == setup("detail", item)
    assert client.post(new, data).context["form"].errors["name"]
    assert client.post(new, {**data, "category": requisition.pk}).status_code == 302

    edit, retire = setup("edit", item), setup("retire", item)
    change = {"name": "Reference missing", "expected_revision": item.revision}
    assert client.post(edit, change).context["form"].errors["reason"]
    assert client.post(edit, {**change, "reason": "Use a clearer label."}).status_code == 302
    assert client.post(retire, {**change, "reason": "Stale."}).context["form"].non_field_errors()
    assert (
        client.post(retire, {"expected_revision": 2, "reason": "Retire the label."}).status_code
        == 302
    )
    detail = client.get(setup("detail", item))
    for text in (b"Missing reference", b"Reference missing", b"Retire the label."):
        assert text in detail.content
    assert client.get(edit).status_code == 404
    assert list(
        client.get(
            setup("list"), {"q": "reference", "status": "retired", "category": sample_category.pk}
        ).context["page_obj"]
    ) == [item]
    assert not list(
        client.get(setup("list"), {"status": "active", "category": sample_category.pk}).context[
            "page_obj"
        ]
    )

    for actor in (agent, clinic_portal):
        client.force_login(actor)
        for url in (setup("list"), new, setup("detail", item), edit, retire):
            assert client.get(url).status_code == 403
        assert client.post(new, data).status_code == 403


def test_single_choice_refuses_wrong_category_retired_and_stale_reasons(
    client, manager, agent, sample_category, requisition
):
    ticket = new_request(agent, sample_category)
    client.force_login(agent)
    url = ticket_url(ticket)
    assert b"No problem reasons available" in client.get(url).content

    first = services.create(actor=manager, category=sample_category, name="Missing reference")
    other = services.create(actor=manager, category=requisition, name="Missing contact")
    data = draw_post(client, ticket, first)
    assert (
        client.get(url, headers={"X-VR-Ticket-Revision": "0"})
        .context["form"]
        .initial["expected_revision"]
        == 0
    )
    forged = {**data, "problem_reason": services.applied_version(other)}
    assert client.post(url, forged).context["form"].errors["problem_reason"]
    forged["problem_reason"] = [services.applied_version(other), data["problem_reason"]]
    assert client.post(url, forged).context["form"].errors["problem_reason"]

    response = client.post(url, {**data, "list": "view=all"})
    assert response.url == ticket_url(ticket, "detail") + "?list=view%3Dall"
    assert b"Missing reference" in client.get(response.url).content
    assert b"This ticket changed" in client.post(url, data).content

    clear = draw_post(client, ticket, None)
    retired = services.retire(
        actor=manager, problem_reason_id=first.pk, expected_revision=1, reason="Replace this label."
    )
    assert client.post(url, clear).context["form"].non_field_errors()
    retired_form = client.get(url)
    assert b"Retired problem reason" in retired_form.content
    assert services.applied_version(retired) not in dict(
        retired_form.context["form"].fields["problem_reason"].choices
    )
    clear = draw_post(client, ticket, None)
    assert client.post(url, clear).context["form"].errors["reason"]
    assert client.post(url, {**clear, "reason": "Recheck the reference."}).status_code == 302
    assert (
        client.post(url, draw_post(client, ticket, retired))
        .context["form"]
        .errors["problem_reason"]
    )
    ticket.refresh_from_db()
    assert ticket.problem_reason_id is None


def test_category_change_warns_and_requires_a_current_correction(
    client, manager, agent, sample_category, requisition
):
    ticket = new_request(agent, sample_category)
    current = services.create(actor=manager, category=sample_category, name="Missing reference")
    client.force_login(agent)
    assert client.post(ticket_url(ticket), draw_post(client, ticket, current)).status_code == 302
    properties = ticket_url(ticket, "properties")
    drawn = client.get(properties)
    assert b"Changing the category clears the saved problem reason." in drawn.content
    context = drawn.context["form"].initial
    overdue = {**context, "priority": "urgent"}
    assert client.post(properties, overdue).status_code == 302
    ticket.refresh_from_db()
    assert ticket.problem_reason_id == current.pk
    context = client.get(properties).context["form"].initial
    move = {**context, "category": requisition.pk}
    assert client.post(properties, move).context["form"].errors["reason"]
    assert (
        client.post(
            properties, {**move, "original_problem_reason": "", "reason": "Change category."}
        )
        .context["form"]
        .non_field_errors()
    )
    services.update(
        actor=manager,
        problem_reason_id=current.pk,
        expected_revision=current.revision,
        name="Reference missing",
        reason="Clarify wording.",
    )
    corrected = {**move, "reason": "Log it under requisition information."}
    assert client.post(properties, corrected).context["form"].non_field_errors()
    current_form = client.get(properties).context["form"]
    corrected["original_problem_reason"] = current_form.initial["original_problem_reason"]
    assert client.post(properties, corrected).status_code == 302
    ticket.refresh_from_db()
    assert ticket.category == requisition and ticket.problem_reason_id is None


def test_reason_is_staff_only_and_closed_tickets_keep_it(
    client, manager, agent, category, sample_category, clinic, clinic_portal
):
    ticket = new_request(agent, sample_category, client=clinic)
    unrelated = new_request(agent, category)
    item = services.create(actor=manager, category=sample_category, name="Private reason label")
    client.force_login(agent)
    assert ticket_url(unrelated).encode() not in client.get(ticket_url(unrelated, "detail")).content
    assert client.get(ticket_url(unrelated)).status_code == 403
    data = draw_post(client, ticket, item)
    assert client.post(ticket_url(ticket), data).status_code == 302
    set_status(ticket, Status.CLOSED)
    detail = client.get(ticket_url(ticket, "detail"))
    assert b"Private reason label" in detail.content
    assert ticket_url(ticket).encode() not in detail.content
    assert client.get(ticket_url(ticket)).status_code == 403

    PortalAccess.objects.create(user=clinic_portal, client=clinic, whole_organization=True)
    client.force_login(clinic_portal)
    portal = client.get(reverse("portal:request-detail", args=[ticket.number]))
    assert portal.status_code == 200 and b"Private reason label" not in portal.content
    assert client.get(ticket_url(ticket)).status_code == 403
    assert client.post(ticket_url(ticket), data).status_code == 403

    sample_category.is_restricted = True
    sample_category.save(update_fields=["is_restricted"])
    client.force_login(agent)
    assert client.get(ticket_url(ticket)).status_code == 404
    assert client.post(ticket_url(ticket), data).status_code == 404
