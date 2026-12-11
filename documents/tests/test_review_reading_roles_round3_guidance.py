"""The corrected upgrade and Asked from guidance on scheduled document versions."""

from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse

from documents import reading, services
from documents.models import ReadingRequest
from teams.services import add_member

from .test_reading_requests import ack, assign, release
from .test_reading_roles import assign_role, group_of
from .test_review_reading_roles_round1_upgrade import base_post, base_source  # noqa: F401
from .test_review_reading_roles_round2_guidance import help_item
from .test_reviews import approve, at, fresh, new_document, schedule, submit, upload


@pytest.mark.django_db(transaction=True)
def test_previous_worker_scheduling_no_new_reading_keeps_the_role_and_acknowledgement_rules(
    module_on,
    lead,
    director,
    team,
    pdf,
    make_user,
    client,
    base_post,  # noqa: F811
):
    today = services.laboratory_today()
    due = today + timedelta(days=4)
    document = new_document(lead, team)
    first = release(lead, director, document, pdf, "1", today - timedelta(days=2))
    role_only = make_user("only-role", "technical")
    named = make_user("named-with-role", "technical")
    read_it = make_user("team-with-role-already-read", "technical")
    joining = make_user("team-join-with-role", "technical")
    late_role = make_user("role-after-scheduling", "client_services")

    assign_role(lead, document, "technical")
    assign(lead, document, team=team)
    add_member(actor=lead, team=team, user=read_it)
    assign(lead, document, person=named)
    ack(read_it, document, first)

    revision = fresh(document).revision
    second = services.add_version(
        actor=lead,
        document=document,
        label="2",
        change_summary="Corrected the page heading.",
        upload=pdf,
        expected_revision=revision,
        needs_reading=False,
    )
    submit(lead, document, second)
    approve(director, document, second)
    client.force_login(lead)
    url = reverse("documents:version-schedule", args=[document.pk, second.pk])
    upgrade_help = help_item(client.get(url), "Rules", "During an upgrade")
    assert "only through a role" in upgrade_help
    assert "upgraded application" in upgrade_help and "previous release" in upgrade_help

    base_post(
        lead, "documents:version-schedule", [document.pk, second.pk], effective_from=due.isoformat()
    )
    requests = ReadingRequest.objects.filter(version=second)
    assert list(requests.values_list("person_id", "asked_on")) == [(named.pk, due)]
    base_post(lead, "teams:team-detail", [team.pk], user=joining.pk)

    with at(today + timedelta(days=1)):
        late_role.groups.add(group_of("technical"))
    assert set(requests.values_list("person_id", "asked_on")) == {
        (named.pk, due),
        (joining.pk, due),
        (late_role.pk, due),
    }
    assert not requests.filter(person__in=[role_only, read_it]).exists()
    assert first.reading_requests.filter(person=read_it, sign_off__isnull=False).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["person", "team", "role"])
@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["before", "on", "after"])
def test_start_day_through_each_assignment_path_around_the_effective_date(
    module_on, lead, director, team, pdf, make_user, client, path, offset
):
    today = services.laboratory_today()
    effective = today + timedelta(days=3)
    added = effective + timedelta(days=offset)
    document = new_document(lead, team)
    reader = make_user("shift-reader", "technical")
    first = release(lead, director, document, pdf, "1", today - timedelta(days=3))
    second = upload(lead, document, pdf, label="2")
    submit(lead, document, second)
    approve(director, document, second)
    client.force_login(lead)
    url = reverse("documents:version-schedule", args=[document.pk, second.pk])
    explanation = help_item(client.get(url), "Fields and actions", "Set effective date")
    assert all(term in explanation for term in ("assigned later", "team", "role", "effective date"))

    if path == "team":
        assign(lead, document, team=team)
    if path == "role":
        assign_role(lead, document, "account_manager")
    schedule(lead, document, second, effective)
    assert not ReadingRequest.objects.filter(person=reader).exists()

    with at(added):
        if path == "person":
            assign(lead, document, person=reader)
        elif path == "team":
            add_member(actor=lead, team=team, user=reader)
        else:
            reader.groups.add(group_of("account_manager"))
        start = effective if added < effective else added
        expected = {(second.pk, start)}
        if added < effective:
            expected.add((first.pk, added))
        assert (
            set(ReadingRequest.objects.filter(person=reader).values_list("version_id", "asked_on"))
            == expected
        )

        url = reverse("documents:version-reading", args=[document.pk, second.pk])
        # Open fresh sessions on the simulated day, after the earlier session has timed out.
        supervisor = Client()
        supervisor.force_login(lead)
        page = supervisor.get(url)
        assert page.status_code == 200
        (row,) = page.context["requests"]
        assert row.asked_on == start
        assert row.status == (reading.LATER if added < effective else reading.WAITING)
        reader_client = Client()
        reader_client.force_login(reader)
        page = reader_client.get(reverse("documents:to-read"))
        assert page.status_code == 200
        waiting = page.context["page_obj"]
        assert [(row.version_id, row.asked_on) for row in waiting] == [
            (first.pk, added) if added < effective else (second.pk, start)
        ]
