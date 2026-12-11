"""CAPA counts on the quality summary (nonconformance.capa_summary): laboratory months, signed
closings and the days they took, a closing before closings were signed, what a CAPA was opened
for, the areas of its linked nonconformances, effectiveness checks, actions by the month they fall
due and requests for more time; then the page, its access and the counts drawn from the services.
All data is synthetic."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import LabModule, SignOff
from nonconformance import capa_summary
from nonconformance.models import (
    Capa,
    CapaAction,
    CapaActionExtension,
    CapaCheck,
    CapaClosing,
    CapaLink,
    CapaOrigin,
    CapaStatus,
    Nonconformance,
)
from nonconformance.seed import happened_at
from nonconformance.tests.test_capa_services import (
    add,
    approve,
    check,
    close,
    cur,
    finish,
    investigate,
    link_nc,
    make_nc,
    reopen,
    status,
    submit,
    verify,
)
from nonconformance.tests.test_capa_services import ctx as ctx  # noqa: F401
from nonconformance.tests.test_capa_services import helper as helper  # noqa: F401

pytestmark = pytest.mark.django_db

ZONE = ZoneInfo("America/New_York")
TODAY = date(2026, 11, 18)


@pytest.fixture
def lab_zone(settings):
    settings.TIME_ZONE = "America/New_York"
    with timezone.override(ZONE):
        yield


def at(*parts):
    return datetime(*parts, tzinfo=ZONE)


def capa(owner, raised_at, origin=CapaOrigin.NONCONFORMANCE):
    record = Capa.objects.create(
        title="Synthetic CAPA", problem="Synthetic.", origin=origin, owner=owner, raised_by=owner
    )
    Capa.objects.filter(pk=record.pk).update(raised_at=raised_at)
    return Capa.objects.get(pk=record.pk)


def signed_closing(record, signer, signed_at):
    """A signed closing of `record` at `signed_at`, and the CAPA left closed by it."""
    sign_off = SignOff.objects.create(
        record_type="nonconformance.capa",
        record_id=record.pk,
        meaning="approved",
        signed_by=signer,
        signer_name="Synthetic Signer",
        signer_username=signer.username,
        signer_roles="supervisor",
        signed_at=signed_at,
        content="{}",
        checksum="0" * 64,
    )
    number = CapaClosing.objects.filter(capa=record).count() + 1
    CapaClosing.objects.create(capa=record, number=number, sign_off_id=sign_off.pk)
    Capa.objects.filter(pk=record.pk).update(
        status=CapaStatus.CLOSED, closed_at=signed_at, closed_by=signer, closure_note="Closed."
    )


def reopened(record):
    Capa.objects.filter(pk=record.pk).update(
        status=CapaStatus.IMPLEMENTING, closed_at=None, closed_by=None, closure_note=""
    )


def nc(raiser, area):
    return Nonconformance.objects.create(
        title="Synthetic", description="Synthetic", source="internal", severity="minor",
        area=area, raised_by=raiser,
    )  # fmt: skip


def counts(today=TODAY):
    return capa_summary.counts(Capa.objects.all(), today=today)


def month(result, day, key="months"):
    table = result[key] if key == "months" else result[key]["months"]
    return next(row for row in table if row["month"] == day)


def test_the_median_is_the_middle_day_or_halfway_between_two():
    assert capa_summary.median([]) is None
    assert capa_summary.median([5]) == Decimal(5)
    assert capa_summary.median([4, 1]) == Decimal("2.5")
    assert capa_summary.median([10, 1, 3, 2]) == Decimal("2.5")
    assert capa_summary.median([30, 3, 10, 7, 41]) == Decimal(10)


def test_opened_and_closed_count_in_laboratory_months(lab_zone, agent, lead):
    # Opened at 23:30 on 31 October in the laboratory, already November in UTC: October.
    late = capa(agent, at(2026, 10, 31, 23, 30))
    # Closed at 23:30 on 30 November, December in UTC: November, 30 laboratory days after.
    signed_closing(late, lead, at(2026, 11, 30, 23, 30))
    # Opened before the twelve months: only its closing counts.
    old = capa(agent, at(2025, 11, 30, 9), origin=CapaOrigin.COMPLAINT)
    signed_closing(old, lead, at(2026, 1, 10, 9))
    # Closed, reopened and closed again: each closing counts, each from the day it was opened.
    twice = capa(agent, at(2026, 11, 2, 9), origin=CapaOrigin.TREND)
    signed_closing(twice, lead, at(2026, 11, 5, 9))
    reopened(twice)
    signed_closing(twice, lead, at(2026, 11, 12, 9))
    # Closed before closings were signed: no closing row, counted at its closed_at.
    legacy = capa(agent, at(2026, 11, 1, 9), origin=CapaOrigin.OTHER)
    Capa.objects.filter(pk=legacy.pk).update(
        status=CapaStatus.CLOSED,
        closed_at=at(2026, 11, 8, 9),
        closed_by=lead,
        closure_note="Closed long ago.",
    )
    # Closed before the twelve months began: not counted.
    before = capa(agent, at(2025, 10, 1, 9))
    signed_closing(before, lead, at(2025, 11, 15, 9))
    # Opened in the next month (a clock ahead): outside the months counted.
    capa(agent, at(2026, 12, 1, 0, 5))

    result = counts(today=date(2026, 11, 30))
    assert result["first"] == date(2025, 12, 1) and len(result["months"]) == 12
    assert [row["month"] for row in result["months"][:2]] == [date(2026, 11, 1), date(2026, 10, 1)]
    november = month(result, date(2026, 11, 1))
    assert (november["opened"], november["closed"]) == (2, 4)
    assert (november["median_days"], november["longest_days"]) == (Decimal("8.5"), 30)
    october = month(result, date(2026, 10, 1))
    assert (october["opened"], october["closed"], october["median_days"]) == (1, 0, None)
    january = month(result, date(2026, 1, 1))
    assert (january["closed"], january["median_days"], january["longest_days"]) == (1, 41, 41)
    totals = result["totals"]
    assert (totals["opened"], totals["closed"]) == (3, 5)
    assert (totals["median_days"], totals["longest_days"]) == (Decimal(10), 41)
    assert result["counted"]

    by_origin = {row["value"]: (row["opened"], row["closed"]) for row in result["sources"]}
    assert by_origin == {
        "nonconformance": (1, 1),
        "complaint": (0, 1),
        "audit": (0, 0),
        "trend": (1, 2),
        "preventive": (0, 0),
        "other": (1, 1),
    }
    assert [row["value"] for row in result["sources"]] == CapaOrigin.values


def test_a_legacy_closing_counts_only_while_the_capa_stays_closed(lab_zone, agent, lead):
    legacy = capa(agent, at(2026, 11, 1, 9))
    Capa.objects.filter(pk=legacy.pk).update(
        status=CapaStatus.CLOSED, closed_at=at(2026, 11, 3, 9), closed_by=lead, closure_note="x"
    )
    assert counts()["totals"]["closed"] == 1
    reopened(legacy)
    signed_closing(legacy, lead, at(2026, 11, 9, 9))
    # The signed closing replaces it: one closing, not two.
    result = counts()
    assert result["totals"]["closed"] == 1 and result["totals"]["longest_days"] == 8


def test_effectiveness_checks_count_by_month_and_result(lab_zone, agent):
    record = capa(agent, at(2026, 1, 5, 9))
    for number, (moment, result) in enumerate(
        [
            (at(2026, 3, 31, 23, 30), "not_effective"),  # April in UTC: March
            (at(2026, 5, 2, 9), "effective"),
            (at(2025, 11, 20, 9), "effective"),  # before the twelve months
        ],
        start=1,
    ):
        CapaCheck.objects.create(
            capa=record, number=number, plan_revision=1, result=result, note="Checked.",
            checked_by=agent, checked_at=moment,
        )  # fmt: skip
    result = counts()
    march, may = month(result, date(2026, 3, 1)), month(result, date(2026, 5, 1))
    assert (march["effective"], march["not_effective"]) == (0, 1)
    assert (may["effective"], may["not_effective"]) == (1, 0)
    assert (result["totals"]["effective"], result["totals"]["not_effective"]) == (1, 1)
    # A check alone is something to show.
    assert result["counted"]


def test_areas_are_those_of_the_linked_nonconformances(lab_zone, agent, lead):
    reporting, again = nc(agent, " Reporting "), nc(agent, "reporting")
    accessioning, blank = nc(agent, "Accessioning"), nc(agent, "")
    removed = nc(agent, "Storage")
    two_areas = capa(agent, at(2026, 11, 2, 9))
    for linked in (reporting, again, accessioning):
        CapaLink.objects.create(capa=two_areas, nonconformance=linked, added_by=lead)
    CapaLink.objects.create(
        capa=two_areas,
        nonconformance=removed,
        added_by=lead,
        removed_by=lead,
        removed_at=timezone.now(),
        removal_reason="Linked by mistake.",
    )
    signed_closing(two_areas, lead, at(2026, 11, 10, 9))
    one_area = capa(agent, at(2026, 10, 2, 9))
    CapaLink.objects.create(capa=one_area, nonconformance=again, added_by=lead)
    no_area = capa(agent, at(2026, 10, 3, 9))
    CapaLink.objects.create(capa=no_area, nonconformance=blank, added_by=lead)
    capa(agent, at(2026, 10, 4, 9), origin=CapaOrigin.PREVENTIVE)  # nothing linked

    areas = [(row["area"], row["opened"], row["closed"]) for row in counts()["areas"]]
    # Letter case and spaces ignored; the label is one spelling used; a CAPA counts under each of
    # its areas once; a removed link counts for nothing; no area or nothing linked counts as one.
    # Most opened first, then most closed.
    assert areas == [("Reporting", 2, 1), ("", 2, 0), ("Accessioning", 1, 1)]


def action(record, due_on, state="open", finished_at=None, owner=None, verifier=None, **extra):
    values = {
        "capa": record,
        "kind": "corrective",
        "description": "Synthetic action.",
        "owner": owner,
        "due_on": due_on,
        "done_when": "Synthetic.",
        "state": state,
        "created_by": owner,
        "approved_in": None if state in ("planned", "removed") else 1,
    }
    if finished_at:
        values.update(finished_at=finished_at, finished_by=owner, finish_note="Done.")
    if state == "verified":
        values.update(verified_at=finished_at, verified_by=verifier)
    if state == "removed":
        values.update(
            removed_at=timezone.now(), removed_by=verifier, removal_reason="Dropped.",
            removed_after=1,
        )  # fmt: skip
    values.update(extra)
    return CapaAction.objects.create(**values)


def extension(act, asker, state="asked", decider=None, asked_at=None):
    with happened_at(asked_at or timezone.now()):
        row = CapaActionExtension.objects.create(
            action=act,
            due_on_before=act.due_on,
            new_due_on=act.due_on + timedelta(days=7),
            reason="More time.",
            asked_by=asker,
        )
    if state != "asked":
        CapaActionExtension.objects.filter(pk=row.pk).update(
            state=state,
            decided_by=decider,
            decided_at=timezone.now(),
            decision_note="Decided." if state == "refused" else "",
        )
    return row


def test_actions_count_by_the_month_they_fall_due_as_they_stand(lab_zone, agent, tech, lead):
    record = capa(agent, at(2026, 9, 1, 9))
    nov = date(2026, 11, 10)
    # Marked done at 23:30 on the due day, the next day in UTC: on time.
    action(record, nov, "done", at(2026, 11, 10, 23, 30), owner=tech)
    action(record, nov, "done", at(2026, 11, 11, 8), owner=tech)  # late
    action(record, nov, "verified", at(2026, 11, 12, 8), owner=tech, verifier=agent)  # late
    overdue = action(record, date(2026, 11, 17), owner=tech)
    action(record, TODAY, owner=tech)  # due today: not yet overdue
    extended = action(record, date(2026, 10, 30), "done", at(2026, 10, 29, 9), owner=tech)
    refused = action(record, date(2026, 10, 30), "done", at(2026, 10, 30, 9), owner=tech)
    action(record, date(2026, 12, 1), owner=tech)  # due next month: not counted
    action(record, date(2025, 11, 30), "done", at(2025, 11, 1, 9), owner=tech)  # before
    action(record, date(2026, 11, 5), "planned", owner=tech)  # waiting for approval
    action(record, date(2026, 11, 5), "removed", owner=tech, verifier=lead)  # removed
    extension(extended, tech, "granted", decider=lead)
    extension(refused, tech, "refused", decider=lead)
    extension(overdue, tech)  # still waiting: not more time granted

    result = counts()
    november = month(result, date(2026, 11, 1), key="actions")
    assert november == {
        "month": date(2026, 11, 1),
        "due": 5,
        "on_time": 1,
        "late": 2,
        "overdue": 1,
        "not_yet_due": 1,
        "extended": 0,
    }
    october = month(result, date(2026, 10, 1), key="actions")
    assert (october["due"], october["on_time"], october["extended"]) == (2, 2, 1)
    assert result["actions"]["totals"] == {
        "due": 7,
        "on_time": 3,
        "late": 2,
        "overdue": 1,
        "not_yet_due": 1,
        "extended": 1,
    }
    assert [row["month"] for row in result["actions"]["months"]][0] == date(2026, 11, 1)


def test_requests_for_more_time_count_by_the_month_asked(lab_zone, agent, tech, lead):
    record = capa(agent, at(2026, 9, 1, 9))
    acts = [action(record, date(2026, 12, 20), owner=tech) for _ in range(5)]
    extension(acts[0], tech, "granted", lead, asked_at=at(2026, 10, 31, 23, 30))  # October
    extension(acts[1], tech, "refused", lead, asked_at=at(2026, 11, 2, 9))
    extension(acts[2], tech, "lapsed", lead, asked_at=at(2026, 11, 3, 9))
    extension(acts[3], tech, asked_at=at(2026, 11, 4, 9))
    extension(acts[4], tech, "granted", lead, asked_at=at(2025, 11, 30, 9))  # before

    result = counts()
    october = month(result, date(2026, 10, 1), key="extensions")
    november = month(result, date(2026, 11, 1), key="extensions")
    assert (october["asked"], october["granted"]) == (1, 1)
    assert november == {
        "month": date(2026, 11, 1),
        "asked": 3,
        "granted": 0,
        "refused": 1,
        "lapsed": 1,
        "waiting": 1,
    }
    assert result["extensions"]["totals"]["asked"] == 4


def test_nothing_to_count_shows_every_month_at_zero(lab_zone):
    result = counts()
    assert not result["counted"] and result["areas"] == []
    assert len(result["months"]) == 12 and result["totals"]["median_days"] is None
    assert result["actions"]["totals"]["due"] == 0
    assert result["extensions"]["totals"]["asked"] == 0
    assert all(row["opened"] == 0 for row in result["sources"])


def test_only_the_capas_passed_are_counted(lab_zone, agent, lead):
    counted, other = capa(agent, at(2026, 11, 2, 9)), capa(agent, at(2026, 11, 3, 9))
    signed_closing(other, lead, at(2026, 11, 4, 9))
    action(other, date(2026, 11, 10), owner=agent)
    CapaCheck.objects.create(
        capa=other, number=1, plan_revision=1, result="effective", note="Checked.",
        checked_by=agent, checked_at=at(2026, 11, 4, 8),
    )  # fmt: skip
    result = capa_summary.counts(Capa.objects.filter(pk=counted.pk), today=TODAY)
    totals = result["totals"]
    assert (totals["opened"], totals["closed"], totals["effective"]) == (1, 0, 0)
    assert result["actions"]["totals"]["due"] == 0


# ------------------------------------------------------------------------------ through services


def test_a_capa_worked_through_the_services_is_counted(ctx):  # noqa: F811
    today = timezone.localdate()
    investigate(ctx)
    ctx.action = add(ctx, due_on=today)
    submit(ctx)
    approve(ctx)
    finish(ctx)
    verify(ctx)
    link_nc(ctx, make_nc(ctx))
    nc_row = ctx.nc
    Nonconformance.objects.filter(pk=nc_row.pk).update(area="Specimen reception")
    status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    check(ctx)
    close(ctx)

    result = capa_summary.counts(Capa.objects.all(), today=today)
    this_month = result["months"][0]
    assert (this_month["opened"], this_month["closed"], this_month["effective"]) == (1, 1, 1)
    assert this_month["median_days"] == 0
    assert result["actions"]["months"][0]["on_time"] == 1
    assert [(row["area"], row["closed"]) for row in result["areas"]] == [("Specimen reception", 1)]
    assert next(row for row in result["sources"] if row["value"] == "trend")["closed"] == 1

    # Reopening keeps the signed closing on the record and in the count.
    reopen(ctx)
    assert cur(ctx).status != CapaStatus.CLOSED
    assert capa_summary.counts(Capa.objects.all(), today=today)["totals"]["closed"] == 1


# ------------------------------------------------------------------------------ the page


def page(client, user):
    client.force_login(user)
    return client.get(reverse("nonconformance:summary"))


def main_of(response):
    text = response.content.decode()
    return text[text.index("<main") : text.index("</main>")]


@pytest.mark.parametrize("who", ["tech", "agent", "lead"])
def test_every_staff_role_reads_the_capa_counts(client, module_on, request, who):
    response = page(client, request.getfixturevalue(who))
    assert response.status_code == 200
    text = main_of(response)
    for title in (
        "Nonconformances by month and source",
        "Nonconformances by area",
        "CAPAs by month",
        "CAPAs by what they were opened for",
        "CAPAs by area",
        "CAPA actions by month due",
        "Requests for more time by month asked",
    ):
        assert f">{title}</h2>" in text
    context = response.content.decode().split("<main", 1)[0]
    assert '<nav class="vr-page-toc"' in context
    assert 'href="#capa-months-heading"' in context
    assert 'aria-controls="vr-context"' in text
    assert "No CAPAs opened, closed or checked in the last twelve months" in text


@pytest.mark.parametrize("who", ["no_role", "portal"])
def test_accounts_without_a_staff_role_are_refused(client, module_on, request, who):
    assert page(client, request.getfixturevalue(who)).status_code == 403


def test_the_page_does_not_exist_while_the_module_is_off(client, module_on, tech):
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    assert page(client, tech).status_code == 404


def test_anonymous_visitors_sign_in_first(client, module_on):
    response = client.get(reverse("nonconformance:summary"))
    assert response.status_code == 302 and "login" in response["Location"]


def test_the_page_shows_the_counts_and_links_an_origin_to_the_list(client, module_on, agent, lead):
    now = timezone.now()
    record = capa(agent, now - timedelta(minutes=5), origin=CapaOrigin.TREND)
    signed_closing(record, lead, now)
    text = main_of(page(client, agent))
    url = reverse("nonconformance:capa-list")
    link = f'href="{url}?show=any&amp;origin=trend"'
    assert f'{link} aria-label="1 opened for Trend: open the list"' in text
    assert "No CAPAs opened, closed or checked" not in text
    assert "No area recorded" in text
    # The CAPA list's filter opens that CAPA, and only CAPAs opened for a trend.
    Capa.objects.filter(pk=capa(agent, now).pk).update(title="Another synthetic CAPA")
    listed = main_of(client.get(url, {"show": "any", "origin": "trend"}))
    assert record.title in listed and "Another synthetic CAPA" not in listed


def panels(text):
    """{heading id: the panel's markup up to the next panel} of the CAPA panels."""
    ids = [
        "capa-months-heading",
        "capa-sources-heading",
        "capa-areas-heading",
        "capa-actions-heading",
        "capa-extensions-heading",
    ]
    starts = [text.index(f'id="{anchor}"') for anchor in ids] + [len(text)]
    return {
        anchor: text[start:end]
        for anchor, start, end in zip(ids, starts[:-1], starts[1:], strict=True)
    }


EMPTY = {
    "capa-months-heading": "No CAPAs opened, closed or checked in the last twelve months",
    "capa-sources-heading": "No CAPAs opened or closed in the last twelve months",
    "capa-areas-heading": "No CAPAs opened or closed in the last twelve months",
    "capa-actions-heading": "No CAPA actions due in the last twelve months",
    "capa-extensions-heading": "No requests for more time in the last twelve months",
}


def shown(text):
    """The CAPA panels that draw a table rather than their empty state."""
    found = {}
    for anchor, markup in panels(text).items():
        has_table = "<table" in markup
        assert has_table != (EMPTY[anchor] in markup), anchor  # one state, never both
        found[anchor] = has_table
    return {anchor for anchor, has_table in found.items() if has_table}


def old_capa(agent):
    """A CAPA opened about thirteen months ago, before the twelve months counted."""
    return capa(agent, timezone.now() - timedelta(days=400))


def test_each_capa_panel_shows_its_empty_state_when_it_has_nothing(client, module_on, agent):
    assert shown(main_of(page(client, agent))) == set()


def test_actions_and_requests_alone_fill_only_their_tables(client, module_on, agent, tech, lead):
    record = old_capa(agent)
    act = action(record, timezone.localdate(), owner=tech)
    extension(act, tech)
    text = main_of(page(client, agent))
    assert shown(text) == {"capa-actions-heading", "capa-extensions-heading"}


def test_a_closing_of_a_capa_opened_before_fills_the_month_source_and_area_tables(
    client, module_on, agent, lead
):
    signed_closing(old_capa(agent), lead, timezone.now())
    assert shown(main_of(page(client, agent))) == {
        "capa-months-heading",
        "capa-sources-heading",
        "capa-areas-heading",
    }


def test_both_area_tables_name_an_area_with_the_same_spelling(client, module_on, agent, lead):
    # Both tables choose the label in Python over every spelling. On a database with C collation,
    # as in the tests, PostgreSQL's MIN would choose the same one: this pins the label shown, not
    # the place it is chosen.
    now = timezone.now()
    lower, upper = nc(agent, "specimen reception"), nc(agent, "Specimen reception")
    record = capa(agent, now)
    for linked in (lower, upper):
        CapaLink.objects.create(capa=record, nonconformance=linked, added_by=lead)
    text = main_of(page(client, agent))
    nc_areas = text[text.index('id="areas-heading"') : text.index('id="capa-months-heading"')]
    capa_areas = panels(text)["capa-areas-heading"]
    assert '<th scope="row">Specimen reception</th>' in nc_areas
    assert '<th scope="row">Specimen reception</th>' in capa_areas
    assert "specimen reception</th>" not in nc_areas + capa_areas
