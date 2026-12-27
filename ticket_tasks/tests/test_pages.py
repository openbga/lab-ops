import pytest
from django.urls import reverse

from tests.page_helpers import table_body
from ticket_tasks import services
from ticket_tasks.models import Recipe, Task

pytestmark = pytest.mark.django_db


def test_form_task_setup(client, admin, agent, template):
    url = reverse("ticket_tasks:recipe-add", args=[template.pk])
    client.force_login(agent)
    assert client.get(url).status_code == 403
    client.force_login(admin)
    assert client.get(url).status_code == 200
    data = dict(
        key="check", title="Confirm address", active="on", assign_to="ticket", expected_revision=1
    )
    assert client.post(url, data).status_code == 302
    recipe = Recipe.objects.get()
    assert recipe.active and not recipe.after_approval
    url = reverse("ticket_tasks:recipe-edit", args=[recipe.pk])
    data.update(expected_revision=2, after_approval="on")
    assert client.post(url, data).context["form"].errors["reason"]
    assert client.post(url, dict(data, reason="After review")).status_code == 302
    recipe.refresh_from_db()
    assert recipe.after_approval


def test_ticket_actions_lists_and_workflow(
    client, ticket, admin, agent, quality, join, clinic_portal
):
    member = join(agent, quality)
    url = reverse("ticket_tasks:add", args=[ticket.pk])
    client.force_login(agent)
    assert client.get(url).status_code == 404
    client.force_login(admin)
    assert client.get(url).status_code == 200
    data = dict(
        title="Confirm address",
        assign_to=f"{quality.pk}:{agent.pk}",
        due_date="2020-01-01",
        expected_revision=ticket.revision,
    )
    assert client.post(url, dict(data, assign_to="ticket")).context["form"].errors["assign_to"]
    assert client.post(url, data).status_code == 302
    task = Task.objects.get()
    assert task.assignee == agent
    assert client.post(url, data).context["form"].non_field_errors()
    queue = reverse("ticket_tasks:mine")
    team = reverse("ticket_tasks:team", args=[quality.pk])
    finish = reverse("ticket_tasks:finish", args=[ticket.pk, task.pk])
    client.force_login(clinic_portal)
    for path in (url, queue, team, finish):
        assert client.get(path).status_code == 403
    client.force_login(agent)
    for path in (queue, team):
        page = client.get(path, {"overdue": "1"})
        assert page.status_code == 200
        assert list(page.context["page_obj"]) == [task]
        rows = table_body(page.text)
        assert "Overdue" in rows and "Confirm address" in rows
        assert ticket.subject in rows
        assert list(client.get(path, {"q": "billing"}).context["page_obj"]) == [task]
        missing = client.get(path, {"q": "Other task"})
        assert not list(missing.context["page_obj"])
        assert "No tasks match these filters" in missing.text
    assert client.get(finish).status_code == 200
    member.delete()
    assert client.get(finish).status_code == 404
    assert not list(client.get(queue).context["page_obj"])
    client.force_login(admin)
    data = dict(outcome="cancelled", expected_revision=task.ticket.revision)
    assert client.post(finish, data).context["form"].errors["result"]
    assert client.post(finish, dict(data, result="Duplicate")).status_code == 302
    task.refresh_from_db()
    assert task.outcome == "cancelled" and task.result == "Duplicate"


def test_ticket_panel_shows_stranded_task(client, admin, agent, quality, ticket, join):
    from django.template.loader import render_to_string
    from django.test import RequestFactory

    membership = join(agent, quality)
    task = services.add(
        ticket=ticket,
        actor=admin,
        team=quality,
        assignee=agent,
        title="Address review",
        expected_revision=ticket.revision,
    )
    membership.delete()
    request = RequestFactory().get("/")
    request.user = admin
    panel = render_to_string(
        "ticket_tasks/_tasks.html", {"request": request, "ticket": task.ticket}
    )
    assert "No eligible member" in panel
    assert "Finish task" in panel


def test_portal_raiser_never_sees_task_text(client, clinic_portal, category, quality, admin):
    from desk.services import create_request

    ticket = create_request(
        actor=clinic_portal,
        category=category,
        channel="portal",
        subject="Address change",
        first_entry_kind="reply",
        first_entry_body="Main office",
    )
    task = services.add(
        ticket=ticket,
        actor=admin,
        expected_revision=ticket.revision,
        team=quality,
        title="Private billing check",
        note="Private staff note",
    )
    services.finish(
        actor=admin,
        ticket=ticket,
        task_id=task.pk,
        expected_revision=task.ticket.revision,
        outcome="done",
        result="Private result",
    )
    client.force_login(clinic_portal)
    page = client.get(reverse("portal:request-detail", args=[ticket.number]))
    assert page.status_code == 200
    assert b"Private" not in page.content and b"task-work/" not in page.content


def test_temporary_task_form_does_not_expose_other_work(
    client, admin, ticket, quality, agent, join
):
    from locations.models import PerformingLaboratory
    from region_access.models import RegionPolicy

    quality.laboratory = PerformingLaboratory.objects.create(name="Far", code="FAR")
    quality.save()
    join(agent, quality)
    first = services.add(
        ticket=ticket,
        actor=admin,
        expected_revision=ticket.revision,
        team=ticket.team,
        title="Other work",
    )
    own = services.add(
        ticket=ticket,
        actor=admin,
        expected_revision=first.ticket.revision,
        team=quality,
        assignee=agent,
        title="My work item",
    )
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(agent)
    detail = reverse("desk:request-detail", args=[ticket.pk])
    page = client.get(detail)
    assert page.status_code == 200 and b"My work item" in page.content
    assert b"Other work" not in page.content
    assert client.get(reverse("ticket_tasks:add", args=[ticket.pk])).status_code == 404
    assert client.get(reverse("ticket_tasks:finish", args=[ticket.pk, first.pk])).status_code == 404
    url = reverse("ticket_tasks:finish", args=[ticket.pk, own.pk])
    saved = client.post(
        url, dict(outcome="done", result="Confirmed", expected_revision=own.ticket.revision)
    )
    assert saved.url == reverse("ticket_tasks:mine")
    assert client.get(detail).status_code == 404


def test_team_limit_temporarily_opens_only_the_holders_work(
    client, admin, agent, ticket, quality, join
):
    from django.core.exceptions import ValidationError

    from locations.models import PerformingLaboratory
    from region_access.models import RegionGrant, RegionPolicy
    from teams.models import TeamPolicy
    from ticket_tasks.tests.test_services import add

    quality.laboratory = PerformingLaboratory.objects.create(name="Coast", code="CST")
    quality.save()
    join(admin, ticket.team)
    join(agent, quality)
    TeamPolicy.objects.create(is_enabled=True)
    RegionPolicy.objects.create(is_enabled=True)
    client.force_login(admin)
    form_url = reverse("ticket_tasks:add", args=[ticket.pk])
    choice = f"{quality.pk}:{agent.pk}"
    assert not client.get(form_url).context["form"].fields["assign_to"].valid_value(choice)
    with pytest.raises(ValidationError, match="with access"):
        add(ticket, admin, quality, assignee=agent)
    grant = RegionGrant.objects.create(user=agent, granted_by=admin)
    assert client.get(form_url).context["form"].fields["assign_to"].valid_value(choice)
    task = add(ticket, admin, quality, assignee=agent)
    client.force_login(agent)
    detail = reverse("desk:request-detail", args=[ticket.pk])
    finish = reverse("ticket_tasks:finish", args=[ticket.pk, task.pk])
    body = client.get(detail).content
    assert b"Assigned work" in body and finish.encode() in body
    assert reverse("desk:request-entry", args=[ticket.pk]).encode() not in body
    assert reverse("link_records:request-link-add", args=[ticket.pk]).encode() not in body
    assert client.get(form_url).status_code == 404
    assert client.get(reverse("desk:request-assign", args=[ticket.pk])).status_code == 404
    grant.delete()
    assert client.get(detail).status_code == client.get(finish).status_code == 404
    RegionGrant.objects.create(user=agent, granted_by=admin)
    data = dict(outcome="done", result="Checked", expected_revision=task.ticket.revision)
    assert client.post(finish, data).url == reverse("ticket_tasks:mine")
    assert client.get(detail).status_code == 404
