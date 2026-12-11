"""Which readers old and new workers ask, and what the affected pages tell an operator."""

import os
import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.db import connection
from django.urls import reverse

from accounts.setup import setup_lab
from documents import reading, services
from documents.models import ReadingRequest
from teams.services import add_member

from .test_reading_requests import assign
from .test_reading_roles import assign_role, group_of
from .test_review_reading_roles_round1_upgrade import base_post, base_source  # noqa: F401
from .test_reviews import approve, at, new_document, schedule, submit, upload


def help_item(response, section, label):
    assert response.status_code == 200
    sections = response.context["page_documentation"]["sections"]
    group = next(entry for entry in sections if entry["title"] == section)
    return next(item["description"] for item in group["items"] if item["label"] == label)


def prepared_version(lead, director, team, pdf):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    approve(director, document, version)
    return document, version


@pytest.mark.django_db(transaction=True)
def test_old_schedule_and_team_form_only_ask_role_holders_with_another_assignment(
    module_on,
    client,
    lead,
    director,
    make_user,
    team,
    pdf,
    base_post,  # noqa: F811
):
    day = services.laboratory_today()
    document, version = prepared_version(lead, director, team, pdf)
    role_only = make_user("role-only", "technical")
    named_role = make_user("named-role", "technical")
    team_role = make_user("team-role", "technical")
    joiner = make_user("joining-role", "technical")
    named_only = make_user("named-only", "account_manager")
    assign_role(lead, document, "technical")
    assign(lead, document, person=named_role)
    assign(lead, document, person=named_only)
    assign(lead, document, team=team)
    add_member(actor=lead, team=team, user=team_role)
    client.force_login(lead)
    guidance = help_item(
        client.get(reverse("documents:version-schedule", args=[document.pk, version.pk])),
        "Rules",
        "During an upgrade",
    )

    base_post(
        lead,
        "documents:version-schedule",
        [document.pk, version.pk],
        effective_from=day.isoformat(),
    )
    requests = ReadingRequest.objects.filter(version=version)
    before_join = {named_role.pk, named_only.pk, team_role.pk}
    assert set(requests.values_list("person_id", flat=True)) == before_join
    scheduled_holders = list(
        requests.filter(person__groups__name="technical")
        .order_by("person__username")
        .values_list("person__username", flat=True)
    )
    assert scheduled_holders == [named_role.username, team_role.username]
    base_post(lead, "teams:team-detail", [team.pk], user=joiner.pk)
    assert set(requests.values_list("person_id", flat=True)) == before_join | {joiner.pk}
    assert not requests.filter(person=role_only).exists()

    root = Path(__file__).resolve().parents[2]
    product = " ".join((root / "docs/product.md").read_text().split())
    claims = [
        (
            "docs/product.md",
            product,
            "but the holders of an assigned role are not asked to read a version it gives its "
            "effective date,",
        ),
        (
            "docs/pages/documents/version-schedule.json",
            guidance,
            "but not the holders of a role the document is assigned to, who are not asked to "
            "read it.",
        ),
    ]
    inaccurate = [path for path, text, exclusion in claims if exclusion in text]
    assert not inaccurate, (
        f"Previous worker asked role holders {scheduled_holders} at scheduling, and omitted "
        f"{role_only.username!r}. The blanket exclusion remains in {', '.join(inaccurate)}."
    )


@pytest.mark.django_db(transaction=True)
def test_upgrade_help_explains_whether_a_later_role_grant_asks_the_reader(
    module_on,
    client,
    lead,
    director,
    make_user,
    team,
    pdf,
    base_post,  # noqa: F811
    base_source,  # noqa: F811
):
    document, version = prepared_version(lead, director, team, pdf)
    assign_role(lead, document, "technical")
    old = make_user("previous-worker-grant", "client_services")
    new = make_user("current-worker-grant", "client_services")
    client.force_login(lead)
    help_text = help_item(
        client.get(reverse("documents:version-schedule", args=[document.pk, version.pk])),
        "Rules",
        "During an upgrade",
    )
    base_post(
        lead,
        "documents:version-schedule",
        [document.pk, version.pk],
        effective_from=services.laboratory_today().isoformat(),
    )
    # Use both releases' public setup command/service after the old worker scheduled this version.
    # The grant must actually commit on each release before checking the corresponding request.
    database = connection.settings_dict["NAME"]
    assert database.startswith("test_")
    url = urlsplit(os.environ["DATABASE_URL"])._replace(path="/" + database)
    env = {**os.environ, "DATABASE_URL": url.geturl(), "PYTHONPATH": ""}
    env.pop("TEST_DATABASE_NAME", None)
    result = subprocess.run(
        [
            sys.executable,
            "manage.py",
            "setup_lab",
            "--lab-name",
            "Review laboratory",
            "--admin-username",
            old.username,
            "--role",
            "technical",
        ],
        cwd=base_source,
        env=env,
        text=True,
        capture_output=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
    setup_lab(lab_name="Review laboratory", username=new.username, roles=["technical"])
    assert old.groups.filter(name="technical").exists()
    assert new.groups.filter(name="technical").exists()
    assert set(
        ReadingRequest.objects.filter(version=version).values_list("person__username", flat=True)
    ) == {new.username}
    # Correcting or qualifying the existing guidance can resolve this without prescribing prose.
    unconditional = "Someone given that role afterwards is still asked."
    assert unconditional not in help_text, (
        f"Both workers granted the role after scheduling. Only {new.username} was asked. "
        f"The scheduling help says: {unconditional}"
    )


@pytest.mark.django_db
def test_help_on_the_scheduling_form_explains_a_role_grant_before_the_effective_day(
    module_on, client, lead, director, team, pdf, make_user
):
    today = services.laboratory_today()
    effective = today + timedelta(days=4)
    document, version = prepared_version(lead, director, team, pdf)
    assign_role(lead, document, "account_manager")
    reader = make_user("before-effective-day", "technical")
    client.force_login(lead)
    description = help_item(
        client.get(reverse("documents:version-schedule", args=[document.pk, version.pk])),
        "Fields and actions",
        "Set effective date",
    )
    schedule(lead, document, version, effective)
    granted = today + timedelta(days=1)
    with at(granted):
        reader.groups.add(group_of("account_manager"))
        row = ReadingRequest.objects.get(version=version, person=reader)
        assert row.asked_on == effective
        assert not reading.to_read(reader, granted).exists()
        assert reading.to_read(reader, effective).get() == row
        # Adapted: signed in again at the moved time. The session from before is over a day old
        # at noon tomorrow whenever the test runs before noon (sessions last 24 hours).
        client.force_login(lead)
        view = client.get(reverse("documents:version-reading", args=[document.pk, version.pk]))
        (shown,) = view.context["requests"]
        assert (shown.asked_on, shown.status) == (effective, reading.LATER)
    inaccurate = "Someone assigned later is asked from the day they are assigned."
    assert inaccurate not in description, (
        f"Role granted {granted}, version effective {effective}, Asked from {row.asked_on}. "
        f"The scheduling help says: {inaccurate}"
    )


@pytest.mark.django_db
def test_to_read_empty_filtered_and_invalid_states_match_the_help_for_a_role_reader(
    module_on, client, lead, director, team, pdf, make_user
):
    document, version = prepared_version(lead, director, team, pdf)
    reader = make_user("empty-list-reader", "technical")
    assign_role(lead, document, "account_manager")
    schedule(lead, document, version, services.laboratory_today())
    client.force_login(reader)
    url = reverse("documents:to-read")
    unassigned = client.get(url)
    assert "role" in help_item(unassigned, "Table controls", "Empty states").lower()
    html = unassigned.content.decode()
    assert re.search(r'class="vr-empty-title[^"]*">Nothing to read<', html)
    assert "role you hold" in html
    role = group_of("account_manager")
    reader.groups.add(role)
    assigned = client.get(url)
    assert [row.version_id for row in assigned.context["page_obj"]] == [version.pk]
    assert "role" in help_item(assigned, "Search and views", "Show").lower()
    filtered = client.get(url, {"q": "unrelated example"})
    assert not list(filtered.context["page_obj"])
    assert re.search(r'class="vr-empty-title[^"]*">Nothing matches<', filtered.content.decode())
    invalid = client.get(url, {"show": "removed filter"})
    assert invalid.context["filter_form"].errors.get("show")
    assert not list(invalid.context["page_obj"])
    reader.groups.remove(role)
    assert not list(client.get(url).context["page_obj"])
    assert ReadingRequest.objects.filter(version=version, person=reader).count() == 1
