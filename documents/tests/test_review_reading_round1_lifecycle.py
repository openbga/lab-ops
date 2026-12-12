"""Reading history across changes of version, audience, account status and laboratory day."""

import codecs
import csv
import io
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from documents import reading, services
from documents.models import ReadingRequest
from teams.services import add_member, remove_member

from .test_reading_requests import ack, assign, release, remove
from .test_reviews import at, fresh, new_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def document(module_on, lead, team):
    return new_document(lead, team)


@pytest.fixture
def today():
    return services.laboratory_today()


def asked(version):
    return dict(version.reading_requests.values_list("person__username", "asked_on"))


def personal_list(client, user, show=""):
    client.force_login(user)
    page = client.get(reverse("documents:to-read"), {"show": show})
    assert page.status_code == 200
    return [r.version.label for r in page.context["page_obj"]]


def check_version(client, lead, document, version, expected_rows):
    """Read the page and CSV independently, and check them against expected people and statuses."""
    client.force_login(lead)
    args = [document.pk, version.pk]
    page = client.get(reverse("documents:version-reading", args=args))
    download = client.get(reverse("documents:version-reading-export", args=args))
    assert page.status_code == download.status_code == 200
    assert download.content.startswith(codecs.BOM_UTF8)
    assert {"no-store", "no-cache", "private"} <= set(download["Cache-Control"].split(", "))
    page_rows = page.context["requests"]
    assert [(row.person.username, row.status_label) for row in page_rows] == expected_rows
    expected_counts = {
        code: sum(status == label for _, status in expected_rows)
        for code, label in reading.STATUS_LABELS.items()
    }
    assert page.context["counts"] == expected_counts
    detail = client.get(reverse("documents:detail", args=[document.pk]))
    detail_row = next(r for r in detail.context["reading_rows"] if r["version"].pk == version.pk)
    assert detail_row["counts"] == expected_counts
    assert detail_row["asked"] == len(expected_rows)
    rows = list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"), newline="")))
    assert [(row["Username"], row["Status"]) for row in rows] == expected_rows
    return rows


def test_reading_chain_stops_at_last_required_version_with_late_signature(
    lead, director, document, pdf, tech, agent, admin, today
):
    assign(lead, document, person=tech)
    assign(lead, document, person=agent)
    v1 = release(lead, director, document, pdf, "1", today)
    ack(tech, document, v1)
    tomorrow = today + timedelta(days=1)
    v2 = release(lead, director, document, pdf, "2", today, effective=tomorrow, needs_reading=False)
    # The second reader signs the old issue after the new issue already has its date.
    ack(agent, document, v1)
    assert asked(v1) == {tech.username: today, agent.username: today}
    assert asked(v2) == {agent.username: tomorrow}
    with at(tomorrow):
        assign(lead, document, person=admin)
        ack(admin, document, v2)
        # Two minor issues can take effect on the same laboratory day.
        v3 = release(lead, director, document, pdf, "3", tomorrow, needs_reading=False)
        assert asked(v2) == {agent.username: tomorrow, admin.username: tomorrow}
        assert asked(v3) == {}
        v4 = release(lead, director, document, pdf, "4", tomorrow)
        ack(agent, document, v4)
        v5 = release(lead, director, document, pdf, "5", tomorrow, needs_reading=False)
        assert asked(v4) == {person.username: tomorrow for person in (tech, agent, admin)}
        assert asked(v5) == {tech.username: tomorrow, admin.username: tomorrow}
        assert list(reading.to_read(agent, tomorrow)) == []


def test_two_assignments_leave_and_rejoin_preserve_both_original_requests(
    client, lead, director, document, pdf, team, tech, today
):
    tomorrow = today + timedelta(days=1)
    effective = today + timedelta(days=3)
    first = release(lead, director, document, pdf, "1", today)
    assign(lead, document, team=team)
    second = release(lead, director, document, pdf, "2", today, effective=effective)
    with at(tomorrow):
        membership = add_member(actor=lead, team=team, user=tech)
        original = list(
            ReadingRequest.objects.order_by("version_id").values_list(
                "pk", "version_id", "asked_on"
            )
        )
        assert [(v, d) for _, v, d in original] == [(first.pk, tomorrow), (second.pk, effective)]
        named, _ = assign(lead, document, person=tech)
        remove_member(actor=lead, membership=membership, reason="Team rotation")
        assert personal_list(client, tech) == ["1"]
        remove(lead, document, named)
        assert personal_list(client, tech) == []
        check_version(client, lead, document, first, [(tech.username, "No longer assigned")])
        check_version(client, lead, document, second, [(tech.username, "No longer assigned")])
        add_member(actor=lead, team=team, user=tech)
        assert personal_list(client, tech) == ["1"]
        check_version(client, lead, document, first, [(tech.username, "Not yet acknowledged")])
        check_version(client, lead, document, second, [(tech.username, "Asked from a later day")])
    with at(effective):
        assert personal_list(client, tech) == ["2"]
        assert personal_list(client, tech, "lapsed") == ["1"]
        check_version(client, lead, document, first, [(tech.username, "Lapsed")])
        check_version(client, lead, document, second, [(tech.username, "Not yet acknowledged")])
    assert (
        list(
            ReadingRequest.objects.order_by("version_id").values_list(
                "pk", "version_id", "asked_on"
            )
        )
        == original
    )


@pytest.mark.parametrize("days_to_retirement", [0, 2])
def test_retirement_keeps_signed_history_and_lapses_only_unacknowledged_rows(
    client, lead, director, document, pdf, team, tech, agent, admin, today, days_to_retirement
):
    effective = today - timedelta(days=3)
    day = today + timedelta(days=days_to_retirement)
    with at(effective):
        assign(lead, document, team=team)
        add_member(actor=lead, team=team, user=tech)
        add_member(actor=lead, team=team, user=agent)
    version = release(lead, director, document, pdf, "1", effective)
    ack(tech, document, version)
    services.retire_document(
        actor=lead,
        document=document,
        retired_on=day,
        reason="Withdrawn from use",
        expected_revision=fresh(document).revision,
    )
    add_member(actor=lead, team=team, user=admin)
    assert asked(version) == {tech.username: effective, agent.username: effective}
    if days_to_retirement:
        assert personal_list(client, agent) == ["1"]
        assert personal_list(client, agent, "lapsed") == []
    with at(day):
        assert personal_list(client, agent) == []
        assert personal_list(client, agent, "lapsed") == ["1"]
        assert personal_list(client, tech, "acknowledged") == ["1"]
        signed, lapsed = check_version(
            client,
            lead,
            document,
            version,
            [(tech.username, "Acknowledged"), (agent.username, "Lapsed")],
        )
        assert signed["Lapsed on"] == ""
        assert lapsed["Lapsed on"] == lapsed["Retired from"] == day.isoformat()
        assert signed["Asked from"] == lapsed["Asked from"] == effective.isoformat()


def change_readability(person, change):
    if change == "deactivate":
        person.is_active = False
        person.save(update_fields=["is_active"])
    else:
        person.groups.clear()


@pytest.mark.parametrize("change", ["deactivate", "remove-role"])
def test_schedule_records_a_request_while_unable_to_read_and_restores_same_row(
    client, lead, director, document, pdf, tech, today, change
):
    assign(lead, document, person=tech)
    group = tech.groups.get()
    change_readability(tech, change)
    version = release(lead, director, document, pdf, "1", today)
    original = version.reading_requests.get(person=tech)
    check_version(client, lead, document, version, [(tech.username, "No longer assigned")])
    tech.is_active = True
    tech.save(update_fields=["is_active"])
    tech.groups.add(group)
    assert list(reading.to_read(tech, today).values_list("pk", flat=True)) == [original.pk]
    assert personal_list(client, tech) == ["1"]
    check_version(client, lead, document, version, [(tech.username, "Not yet acknowledged")])


@pytest.mark.parametrize("change", ["deactivate", "remove-role"])
def test_to_read_query_omits_unavailable_readers(
    lead, director, document, pdf, tech, today, change
):
    assign(lead, document, person=tech)
    version = release(lead, director, document, pdf, "1", today)
    change_readability(tech, change)
    (row,) = reading.version_requests(version, today)
    assert row.status_label == "No longer assigned"
    assert list(reading.to_read(fresh(tech), today).values_list("version__label", flat=True)) == []


def test_csv_uses_signed_name_and_current_name_and_preserves_text_cells(
    client, lead, director, team, pdf, make_user, module_on, today
):
    title = '-Quarterly table, "résumé"'
    document = services.create_document(
        actor=lead,
        number="SOP-CSV-1",
        title=title,
        doc_type="procedure",
        owner_team=team,
    )
    signer = make_user("reader", "technical", first_name="+Initial", last_name="Reader")
    assign(lead, document, person=signer)
    version = release(lead, director, document, pdf, "A.1", today)
    signed = ack(signer, document, version)
    signer.first_name = "＠Current"
    signer.save(update_fields=["first_name"])
    (row,) = check_version(client, lead, document, version, [(signer.username, "Acknowledged")])
    assert row == {
        "Number": document.number,
        "Title": "'" + title,
        "Version": "A.1",
        "Effective from": today.isoformat(),
        "Retired from": "",
        "Person": "'＠Current Reader",
        "Username": signer.username,
        "Status": "Acknowledged",
        "Asked from": today.isoformat(),
        "Acknowledged at": timezone.localtime(signed.acknowledged_at).isoformat(timespec="seconds"),
        "Signed as": "'+Initial Reader",
        "Lapsed on": "",
        "Meaning": "Acknowledged",
        "Performing laboratory": "Whole organization",
        "Reader laboratory filter": "All readers",
    }


def test_member_added_with_module_off_can_sign_existing_request_after_removal(
    client, lead, director, document, pdf, team, tech, today, module_on
):
    today_version = release(lead, director, document, pdf, "1", today)
    assign(lead, document, team=team)
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    member = add_member(actor=lead, team=team, user=tech)
    request = today_version.reading_requests.get(person=tech)
    assert request.asked_on == today

    module_on.is_enabled = True
    module_on.save(update_fields=["is_enabled"])
    assert personal_list(client, tech) == ["1"]
    remove_member(actor=lead, membership=member, reason="Moved to another team")
    assert personal_list(client, tech) == []
    signed = ack(tech, document, today_version)
    assert signed.pk == request.pk
    assert personal_list(client, tech, "acknowledged") == ["1"]
    check_version(client, lead, document, today_version, [(tech.username, "Acknowledged")])
