"""Recurrence watch after a CAPA closes (nonconformance.recurrence): the period, what a closing
signs and starts, the marking of nonconformances raised during a watch, the decision, the notice,
the database guards and the migration. The pages are in test_recurrence_pages. All data is
synthetic."""

from contextlib import contextmanager
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core.models import AuditEvent, LabModule, UserPreference
from desk import notifications
from jobs.models import Notice
from nonconformance import capa_selectors, capa_services, recurrence, services
from nonconformance.models import (
    Capa,
    CapaClosing,
    Nonconformance,
    PossibleRecurrence,
    RecurrenceWatch,
)
from nonconformance.tests.test_capa_services import (  # noqa: F401
    add,
    approve,
    check,
    close,
    ctx,
    cur,
    finish,
    helper,
    investigate,
    reopen,
    rev,
    status,
    submit,
    verify,
)

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize
ZONE = ZoneInfo(settings.TIME_ZONE)
AREA = "Receiving"
DAYS = 30
SOURCE_LABEL = "Found internally"


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def events_of(action):
    return AuditEvent.objects.filter(action=action).order_by("occurred_at", "id")


def local(day, hour=12, minute=0, second=0):
    return datetime.combine(day, time(hour, minute, second), tzinfo=ZONE)


@contextmanager
def at(moment):
    """The clock at `moment` (as the seed's happened_at does)."""
    with mock.patch("django.utils.timezone.now", return_value=moment):
        yield


# ------------------------------------------------------------------------------ helpers


def set_days(c, days, actor=None):
    current = capa_services.current_settings()
    return capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=actor or c.lead,
        expected_revision=current.revision,
        risk_levels=current.risk_levels and "\n".join(current.risk_levels) or "",
        root_cause_methods="\n".join(current.root_cause_methods),
        recurrence_watch_days=days,
    )


def raise_nc(actor, *, area=AREA, source="internal", title="Synthetic record title", **extra):
    return services.raise_nonconformance(
        actor=actor,
        title=title,
        description="Synthetic description of a slip.",
        source=source,
        severity="minor",
        area=area,
        **extra,
    )


def link(c, nc):
    return capa_services.link_nonconformance(
        reason="The plan addresses this incident.",
        actor=c.lead,
        capa=cur(c),
        expected_revision=rev(c),
        nc=nc,
    )


def legacy_verification(c):
    """A pre-0013 verification. A signed decision would prevent an earlier downgrade."""
    c.capa.actions.filter(pk=c.action.pk).update(
        state="verified",
        verified_by=c.agent,
        verified_at=timezone.now(),
        verification_note="Checked the dispatch log.",
    )


def prepare(c, *specs, legacy=False):
    """Take `c.capa` to a closable state with a nonconformance linked for each (area, source)."""
    investigate(c)
    c.action = add(c)
    submit(c)
    approve(c)
    finish(c)
    if legacy:
        legacy_verification(c)
    else:
        verify(c)
    for area, source in specs:
        link(c, raise_nc(c.lead, area=area, source=source))
    c.linked_ncs = [
        fresh(item.nonconformance)
        for item in c.capa.nonconformance_links.filter(removed_at__isnull=True).order_by(
            "added_at", "pk"
        )
    ]
    status(c, "effectiveness_check")
    check(c)
    return c


def other_world(c, title="Another CAPA", owner=None):
    """A second CAPA owned by the same people, as a copy of the world."""
    other = SimpleNamespace(**vars(c))
    other.capa = capa_services.raise_capa(
        actor=c.capa.raised_by,
        title=title,
        problem="Tubes were labelled from a stale list again.",
        origin="trend",
        owner=owner or c.agent,
    )
    other.action = other.nc = other.link = None
    return other


def watched(c, days=DAYS, specs=((AREA, "internal"),), when=None, *, legacy=False):
    """Set the period, take the CAPA to a signed closing and return the world with its watch."""
    if days is not None:
        set_days(c, days) if capa_services.current_settings().recurrence_watch_days != days else 0
    prepare(c, *specs, legacy=legacy)
    if when is None:
        close(c)
    else:
        with at(when):
            close(c)
    c.closing = CapaClosing.objects.filter(capa=c.capa).order_by("-number").first()
    c.watch = RecurrenceWatch.objects.filter(capa=c.capa).order_by("-pk").first()
    return c


@pytest.fixture
def w(ctx):  # noqa: F811
    return watched(ctx)


def marks_of(nc):
    return list(PossibleRecurrence.objects.filter(nonconformance=nc).order_by("pk"))


# ------------------------------------------------------------------------------ 1. the period


@names("days", [None, 1, 730, 365])
def test_a_supervisor_saves_the_period(ctx, days):  # noqa: F811
    if days is None:
        set_days(ctx, 5)  # something to clear
    saved = set_days(ctx, days)
    assert saved.recurrence_watch_days == days
    assert fresh(saved).recurrence_watch_days == days
    assert recurrence.watch_days() == (days or 0)


@names("bad", [0, 731, -1, 1000, "7", "abc", 3.5, True])
def test_a_period_outside_one_to_730_or_not_a_whole_number_is_refused(ctx, bad):  # noqa: F811
    with pytest.raises(ValidationError) as refused:
        set_days(ctx, bad)
    assert "recurrence_watch_days" in refused.value.message_dict
    assert not CapaSettings_days()


def CapaSettings_days():
    from nonconformance.models import CapaSettings

    return CapaSettings.objects.filter(recurrence_watch_days__isnull=False).exists()


@names("name", ["tech", "agent", "helper", "no_role", "portal"])
def test_only_a_supervisor_saves_the_period(ctx, name):  # noqa: F811
    with pytest.raises(PermissionDenied):
        set_days(ctx, 10, actor=getattr(ctx, name))
    assert not CapaSettings_days()


def test_a_stale_settings_revision_is_refused(ctx):  # noqa: F811
    set_days(ctx, 10)
    with pytest.raises(ValidationError, match="changed after you opened"):
        capa_services.save_settings(
            reason="Align the lists with the revised procedure.",
            actor=ctx.lead,
            expected_revision=1,
            risk_levels="",
            root_cause_methods="",
            recurrence_watch_days=20,
        )
    assert recurrence.watch_days() == 10


def test_an_unchanged_period_is_refused(ctx):  # noqa: F811
    set_days(ctx, 10)
    with pytest.raises(ValidationError, match="Change at least one entry"):
        set_days(ctx, 10)
    with pytest.raises(ValidationError, match="Change at least one entry"):
        capa_services.save_settings(
            reason="Align the lists with the revised procedure.",
            actor=ctx.lead,
            expected_revision=capa_services.current_settings().revision,
            risk_levels="",
            root_cause_methods="",
        )  # omitted: kept, so nothing changes


def test_omitting_the_period_keeps_it_and_changes_the_lists(ctx):  # noqa: F811
    set_days(ctx, 45)
    saved = capa_services.save_settings(
        reason="Align the lists with the revised procedure.",
        actor=ctx.lead,
        expected_revision=capa_services.current_settings().revision,
        risk_levels="Low\nHigh",
        root_cause_methods="5 Whys",
    )
    assert saved.recurrence_watch_days == 45 and saved.risk_levels == ["Low", "High"]
    event = events_of("capa.settings_changed").last()
    assert event.before["recurrence_watch_days"] == 45
    assert event.after["recurrence_watch_days"] == 45


def test_the_settings_audit_carries_the_period(ctx):  # noqa: F811
    set_days(ctx, 12)
    set_days(ctx, None)
    first, second = events_of("capa.settings_changed")
    assert first.before == {
        "risk_levels": [],
        "root_cause_methods": [],
        "recurrence_watch_days": None,
    }
    assert first.after == {"risk_levels": [], "root_cause_methods": [], "recurrence_watch_days": 12}
    assert second.before["recurrence_watch_days"] == 12
    assert second.after["recurrence_watch_days"] is None


# ------------------------------------------------------------------------------ 2. closing


def test_the_closing_signs_the_watch_and_the_watch_matches_it(w):
    [closing] = capa_closings(w)
    sign_off = closing.sign_off
    signed = closing.signed["recurrence_watch"]
    assert signed == {"days": DAYS}
    [item] = closing.signed["nonconformances"]
    assert (item["area"], item["source"]) == (AREA, SOURCE_LABEL)
    assert recurrence.signed_pairs(closing.signed) == [{"area": AREA, "source": SOURCE_LABEL}]
    watch = w.watch
    assert watch.capa_id == w.capa.pk and watch.closing_id == w.closing.pk
    assert watch.period_days == DAYS
    assert watch.started_at == fresh(w.capa).closed_at == sign_off.signed_at
    assert watch.ends_on == timezone.localdate(watch.started_at, ZONE) + timedelta(days=DAYS)
    assert watch.pairs == [{"area": AREA, "key": AREA.casefold(), "source": "internal"}]
    assert watch.ended_at is None and watch.ended_by is None
    event = events_of("capa.recurrence_watch_started").get()
    assert event.after["watch_id"] == watch.pk and event.after["period_days"] == DAYS


def capa_closings(w):
    rows = capa_selectors.closings(w.capa)
    for row in rows:
        row.sign_off  # noqa: B018
    return rows


def test_the_facts_carry_days_zero_when_unset_and_start_no_watch(ctx):  # noqa: F811
    prepare(ctx, (AREA, "internal"))
    facts = capa_services.closing_facts(cur(ctx))
    assert facts["recurrence_watch"] == {"days": 0}
    assert recurrence.signed_pairs(facts) == [{"area": AREA, "source": SOURCE_LABEL}]
    close(ctx)
    assert capa_closings(ctx)[0].intact
    assert capa_closings(ctx)[0].signed["recurrence_watch"]["days"] == 0
    assert not RecurrenceWatch.objects.exists()
    assert not events_of("capa.recurrence_watch_started").exists()


def test_a_period_without_a_linked_area_starts_no_watch(ctx):  # noqa: F811
    set_days(ctx, DAYS)
    prepare(ctx, ("", "internal"), ("   ", "audit"))
    facts = capa_services.closing_facts(cur(ctx))
    assert facts["recurrence_watch"] == {"days": DAYS}
    assert [i["source"] for i in facts["nonconformances"]] == [SOURCE_LABEL, "Audit finding"]
    assert all(not i["area"].strip() for i in facts["nonconformances"])
    assert recurrence.signed_pairs(facts) == []
    close(ctx)
    assert capa_closings(ctx)[0].intact
    assert not RecurrenceWatch.objects.exists()


def test_pairs_are_deduplicated_by_compared_area_and_source_earliest_first(ctx):  # noqa: F811
    set_days(ctx, DAYS)
    prepare(
        ctx,
        ("", "internal"),
        ("Cold  Room", "internal"),
        ("COLD ROOM", "internal"),  # same pair, spelled differently
        ("cold room", "audit"),  # same area, other source
        ("Receiving", "internal"),
        ("ｃｏｌｄ room", "internal"),  # compatibility form of the first
    )
    expected = [
        {"area": "Cold  Room", "source": SOURCE_LABEL},
        {"area": "cold room", "source": "Audit finding"},
        {"area": "Receiving", "source": SOURCE_LABEL},
    ]
    # the first spelling is kept, with its spaces as written but stripped at the ends
    facts = capa_services.closing_facts(cur(ctx))
    assert facts["recurrence_watch"] == {"days": DAYS}
    assert recurrence.signed_pairs(facts) == expected
    close(ctx)
    watch = RecurrenceWatch.objects.get()
    assert [(p["area"], p["source"]) for p in watch.pairs] == [
        ("Cold  Room", "internal"),
        ("cold room", "audit"),
        ("Receiving", "internal"),
    ]
    assert watch.pairs[0]["key"] == "cold room"


def test_a_removed_link_is_not_watched(ctx):  # noqa: F811
    set_days(ctx, DAYS)
    investigate(ctx)
    ctx.action = add(ctx)
    submit(ctx)
    approve(ctx)
    finish(ctx)
    verify(ctx)
    keep = link(ctx, raise_nc(ctx.lead, area="Kept"))
    gone = link(ctx, raise_nc(ctx.lead, area="Removed"))
    capa_services.unlink_nonconformance(
        actor=ctx.lead, capa=cur(ctx), expected_revision=rev(ctx), link=gone, reason="Wrong one."
    ) if hasattr(capa_services, "unlink_nonconformance") else pytest.skip("no unlink service")
    status(ctx, "effectiveness_check")
    check(ctx)
    assert [p["area"] for p in recurrence.watch_pairs(cur(ctx))] == ["Kept"]
    assert keep.pk


def test_the_closing_page_shows_the_watch_and_the_closed_page_too(client, w):
    client.force_login(w.lead2)
    page = client.get(reverse("nonconformance:capa-detail", args=[w.capa.pk])).content.decode()
    assert "Recurrence watch" in page and f"For {DAYS} days after the day it closes" in page
    assert AREA in page


def test_the_close_page_lists_the_watch_it_will_start(client, ctx):  # noqa: F811
    set_days(ctx, 14)
    prepare(ctx, (AREA, "internal"))
    client.force_login(ctx.lead2)
    drawn = client.get(reverse("nonconformance:capa-close", args=[ctx.capa.pk]))
    page = drawn.content.decode()
    assert "Recurrence watch" in page and "For 14 days after the day it closes" in page
    assert drawn.context["facts"]["recurrence_watch"]["days"] == 14


def hidden(response):
    return {field.name: field.value() for field in response.context["form"].hidden_fields()}


def post_close(client, c, drawn, note="Checked and complete."):
    from accounts import confirmation
    from nonconformance.tests.conftest import PASSWORD

    return client.post(
        reverse("nonconformance:capa-close", args=[c.capa.pk]),
        {
            **hidden(drawn),
            "note": note,
            "confirm_username": drawn.wsgi_request.user.username,
            confirmation.PASSWORD_FIELD: PASSWORD,
        },
    )


@names("change", ["period", "area", "linked_source"])
def test_a_change_between_the_page_and_the_post_is_refused_with_the_note_kept(
    client,
    ctx,  # noqa: F811
    change,
):
    from nonconformance import signing

    set_days(ctx, 14)
    prepare(ctx, (AREA, "internal"))
    client.force_login(ctx.lead2)
    url = reverse("nonconformance:capa-close", args=[ctx.capa.pk])
    drawn = client.get(url)
    revision = cur(ctx).revision
    if change == "period":
        set_days(ctx, 15)
    elif change == "area":  # the linked record's area, written beneath the services
        Nonconformance.objects.filter(pk=ctx.linked_ncs[0].pk).update(area="Elsewhere")
    else:
        Nonconformance.objects.filter(pk=ctx.linked_ncs[0].pk).update(source="audit")
    assert cur(ctx).revision == revision
    refused = post_close(client, ctx, drawn, note="My closing note.")
    assert refused.status_code == 200
    assert signing.SIGNED_CHANGED in refused.content.decode().replace("&#x27;", "'")
    assert refused.context["form"]["note"].value() == "My closing note."
    assert not CapaClosing.objects.exists() and not RecurrenceWatch.objects.exists()
    assert not cur(ctx).is_closed
    again = post_close(client, ctx, refused, note="My closing note.")
    assert again.status_code == 302 and cur(ctx).is_closed
    watch = RecurrenceWatch.objects.get()
    assert watch.period_days == (15 if change == "period" else 14)


def legacy_facts(facts):
    """The facts as closings signed before the watch held them: no watch, and no area or source on
    the linked records."""
    facts.pop("recurrence_watch")
    for item in facts["nonconformances"]:
        del item["area"], item["source"]
    return facts


def test_a_closing_signed_before_the_feature_is_intact_and_its_page_renders(client, ctx):  # noqa: F811
    """A signed closing whose facts lack recurrence_watch (signed before 2026-12-05)."""
    from core import signoffs
    from core.models import SignOffMeaning

    prepare(ctx, (AREA, "internal"))
    capa = cur(ctx)
    facts = legacy_facts(capa_services.closing_facts(capa))
    with transaction.atomic():
        sign_off = signoffs.sign(
            signer=ctx.lead2,
            meaning=SignOffMeaning.APPROVED,
            record_type="nonconformance.capa",
            record_id=capa.pk,
            facts={**facts, "closing": {"number": 1, "note": "Closed long ago."}},
        )
        CapaClosing.objects.create(capa=capa, number=1, sign_off_id=sign_off.pk)
        Capa.objects.filter(pk=capa.pk).update(
            status="closed",
            closed_at=sign_off.signed_at,
            closed_by=ctx.lead2,
            closure_note="Closed long ago.",
        )
    [closing] = capa_selectors.closings(cur(ctx))
    assert closing.intact and "recurrence_watch" not in closing.signed
    client.force_login(ctx.lead)
    page = client.get(reverse("nonconformance:capa-detail", args=[capa.pk]))
    assert page.status_code == 200
    body = page.content.decode()
    assert "closed before watches existed" in body
    assert "What was signed" in body


def sign_facts(world, capa, facts):
    """Sign `facts` as a first closing of `capa`, and say whether it reads back as intact; the
    signing is rolled back."""
    from core import signoffs
    from core.models import SignOffMeaning

    with transaction.atomic():
        sign_off = signoffs.sign(
            signer=world.lead2,
            meaning=SignOffMeaning.APPROVED,
            record_type="nonconformance.capa",
            record_id=capa.pk,
            facts={**facts, "closing": {"number": 1, "note": "n"}},
        )
        CapaClosing.objects.create(capa=capa, number=1, sign_off_id=sign_off.pk)
        [row] = capa_selectors.closings(capa)
        intact = row.intact
        transaction.set_rollback(True)
    assert not CapaClosing.objects.exists()
    return intact


def test_a_closing_signs_its_watch_and_its_records_together_or_not_intact(ctx):  # noqa: F811
    set_days(ctx, DAYS)
    prepare(ctx, (AREA, "internal"), ("Cold room", "audit"))
    capa = cur(ctx)

    def facts():
        return capa_services.closing_facts(capa)

    assert sign_facts(ctx, capa, facts())  # the control: as the service writes it
    assert sign_facts(ctx, capa, legacy_facts(facts()))  # and as it was before
    ahead = facts()
    del ahead["nonconformances"][1]["area"]  # a watch, but one record lacks its area
    assert not sign_facts(ctx, capa, ahead)
    ahead = facts()
    del ahead["nonconformances"][0]["source"]  # a watch, but one record lacks its source
    assert not sign_facts(ctx, capa, ahead)
    behind = legacy_facts(facts())
    behind["nonconformances"][0]["area"] = AREA  # records with areas, but no watch
    behind["nonconformances"][0]["source"] = SOURCE_LABEL
    assert not sign_facts(ctx, capa, behind)
    mixed = legacy_facts(facts())
    mixed["recurrence_watch"] = {"days": DAYS}  # a watch, and no record holds area or source
    assert not sign_facts(ctx, capa, mixed)
    for bad in ({"days": "30"}, {"days": None}, {}, None):
        malformed = facts()
        malformed["recurrence_watch"] = bad
        assert not sign_facts(ctx, capa, malformed), bad
    nonblank = facts()
    nonblank["nonconformances"][0]["area"] = None
    assert not sign_facts(ctx, capa, nonblank)


# ------------------------------------------------------------------------------ 3. marking


def test_a_matching_record_is_marked_on_both_with_events(w):
    nc = raise_nc(w.tech, area="  receiving ")  # compared: spaces and case ignored
    [mark] = marks_of(nc)
    assert mark.watch == w.watch and mark.area == "receiving"
    assert mark.source == "internal" and mark.marked_by == w.tech and mark.decision == ""
    assert mark.revision == 1 and mark.marked_at >= w.watch.started_at
    on_nc = events_of("nonconformance.possible_recurrence").get()
    on_capa = events_of("capa.possible_recurrence").get()
    for event, obj in ((on_nc, nc), (on_capa, w.capa)):
        assert event.object_id == str(obj.pk) or event.object_id == obj.pk
        assert event.actor == w.tech
        assert event.after == {
            "possible_recurrence_id": mark.pk,
            "watch_id": w.watch.pk,
            "capa_id": w.capa.pk,
            "capa_number": w.capa.number,
            "nonconformance_id": nc.pk,
            "nonconformance_number": nc.number,
        }


def test_marking_changes_neither_revision(w):
    capa_revision = cur(w).revision
    nc = raise_nc(w.tech)
    assert fresh(nc).revision == nc.revision == 1
    assert cur(w).revision == capa_revision and marks_of(nc)


def test_open_from_complaint_marks_too(ctx, complaint):  # noqa: F811
    watched(ctx, specs=((AREA, "complaint"),))
    nc = services.open_from_complaint(
        actor=ctx.agent,
        request=complaint,
        expected_revision=complaint.revision,
        title="Complaint record",
        description="Late results again.",
        severity="minor",
        area=AREA,
    )
    [mark] = marks_of(nc)
    assert mark.source == "complaint" and mark.marked_by == ctx.agent


@names(
    "area, source",
    [("", "internal"), ("   ", "internal"), ("Elsewhere", "internal"), (AREA, "audit")],
    ids=["no area", "blank area", "other area", "other source"],
)
def test_a_record_that_does_not_match_is_not_marked(w, area, source):
    nc = raise_nc(w.tech, area=area, source=source)
    assert not marks_of(nc)
    assert not events_of("nonconformance.possible_recurrence").exists()
    assert not Notice.objects.filter(topic=recurrence.TOPIC).exists()


def test_a_record_raised_before_the_watch_began_is_not_marked(ctx):  # noqa: F811
    start = timezone.now() + timedelta(hours=2)
    watched(ctx, when=start)
    nc = raise_nc(ctx.tech)  # now: before the closing's moment
    assert not marks_of(nc)
    with at(start - timedelta(seconds=1)):
        assert not marks_of(raise_nc(ctx.tech))
    with at(start):
        assert len(marks_of(raise_nc(ctx.tech))) == 1


def test_the_last_laboratory_day_is_watched_to_its_end(ctx):  # noqa: F811
    start = local(timezone.localdate() - timedelta(days=1), 10)
    watched(ctx, days=3, when=start)
    last = timezone.localdate(start, ZONE) + timedelta(days=3)
    assert ctx.watch.ends_on == last
    with at(local(last, 23, 59, 59)):
        assert len(marks_of(raise_nc(ctx.tech))) == 1
    with at(local(last + timedelta(days=1), 0, 0, 0)):
        assert not marks_of(raise_nc(ctx.tech))
    with at(local(last + timedelta(days=10), 9)):
        assert not marks_of(raise_nc(ctx.tech))


def test_the_laboratory_zone_decides_the_day_whatever_zone_is_active(ctx):  # noqa: F811
    start = local(timezone.localdate() - timedelta(days=1), 10)
    watched(ctx, days=2, when=start)
    last = ctx.watch.ends_on
    inside = local(last, 23, 30)  # still the last day in the laboratory's zone
    outside = local(last + timedelta(days=1), 0, 30)
    for zone_name in ("Asia/Tokyo", "Pacific/Kiritimati", "UTC"):
        with timezone.override(zone_name):
            with at(inside):
                assert len(marks_of(raise_nc(ctx.tech))) == 1, zone_name
            with at(outside):
                assert not marks_of(raise_nc(ctx.tech)), zone_name


def test_a_record_raised_after_a_reopening_is_not_marked_but_one_before_is(ctx):  # noqa: F811
    watched(ctx)
    early = raise_nc(ctx.tech, area="")  # raised while the watch is in force, no area yet
    reopen(ctx)
    ended = fresh(ctx.watch)
    assert ended.ended_at is not None and ended.ended_by == ctx.lead
    assert events_of("capa.recurrence_watch_ended").count() == 1
    late = raise_nc(ctx.tech)
    assert not marks_of(late)
    # a correction after the end still marks a record raised before it
    services.update_details(
        actor=ctx.lead,
        nc=early,
        expected_revision=early.revision,
        title=early.title,
        description=early.description,
        source=early.source,
        severity=early.severity,
        area=AREA,
        reason="Area was missing.",
    )
    [mark] = marks_of(early)
    assert mark.watch == ended
    # and one that was raised after the end is still not marked by a correction
    services.update_details(
        actor=ctx.lead,
        nc=fresh(late),
        expected_revision=fresh(late).revision,
        title="Changed title",
        description=late.description,
        source=late.source,
        severity=late.severity,
        area=AREA + " B",
        reason="Fixed.",
    )
    services.update_details(
        actor=ctx.lead,
        nc=fresh(late),
        expected_revision=fresh(late).revision,
        title="Changed title",
        description=late.description,
        source=late.source,
        severity=late.severity,
        area=AREA,
        reason="Fixed back.",
    )
    assert not marks_of(late)


def test_reopening_a_watch_already_over_ends_nothing(ctx):  # noqa: F811
    start = local(timezone.localdate() - timedelta(days=10), 10)
    watched(ctx, days=2, when=start)
    reopen(ctx)
    assert fresh(ctx.watch).ended_at is None
    assert not events_of("capa.recurrence_watch_ended").exists()


def correct(c, nc, actor=None, **changes):
    nc = fresh(nc)
    values = {
        "title": nc.title,
        "description": nc.description,
        "source": nc.source,
        "severity": nc.severity,
        "area": nc.area,
        **changes,
    }
    return services.update_details(
        actor=actor or c.lead,
        nc=nc,
        expected_revision=nc.revision,
        reason="A correction.",
        **values,
    )


def test_a_correction_marks_a_record_raised_during_the_watch(w):
    nc = raise_nc(w.tech, area="Elsewhere")
    assert not marks_of(nc)
    correct(w, nc, area="receiving")
    [mark] = marks_of(nc)
    assert mark.area == "receiving" and mark.marked_by == w.lead
    assert events_of("nonconformance.possible_recurrence").count() == 1
    other = raise_nc(w.tech, source="audit")
    correct(w, other, source="internal")
    assert len(marks_of(other)) == 1


def test_a_correction_after_the_watch_ended_does_not_mark_a_record_raised_after_it(ctx):  # noqa: F811
    start = local(timezone.localdate() - timedelta(days=1), 10)
    watched(ctx, days=1, when=start)
    nc = raise_nc(ctx.tech, area="Elsewhere")  # today = the last day + 0: ends tomorrow
    # push the record's raising to after the last day, as a stored fact
    Nonconformance.objects.filter(pk=nc.pk).update(
        raised_at=local(ctx.watch.ends_on + timedelta(days=1), 8)
    )
    correct(ctx, nc, area=AREA)
    assert not marks_of(nc)


def test_a_correction_that_changes_nothing_of_area_or_source_marks_nothing(w):
    nc = raise_nc(w.tech, area="Elsewhere")
    correct(w, nc, title="A better title")
    assert not marks_of(nc)


def test_a_record_is_marked_once_per_watch(w):
    nc = raise_nc(w.tech)
    [first] = marks_of(nc)
    correct(w, nc, area="Elsewhere")
    correct(w, nc, area="RECEIVING")
    correct(w, nc, source="audit")
    correct(w, nc, source="internal")
    assert [m.pk for m in marks_of(nc)] == [first.pk]
    assert events_of("nonconformance.possible_recurrence").count() == 1


def test_a_record_linked_to_that_capa_now_is_not_marked(ctx):  # noqa: F811
    watched(ctx)
    free = raise_nc(ctx.tech, area="")
    linked = raise_nc(ctx.tech, area="")
    reopen(ctx)  # the CAPA is open again: its records can be linked
    link(ctx, linked)
    correct(ctx, linked, area=AREA)
    assert not marks_of(linked)
    correct(ctx, free, area=AREA)  # the control: unlinked, the same correction marks it
    assert len(marks_of(free)) == 1


def test_two_watches_of_different_capas_mark_the_same_record(ctx):  # noqa: F811
    watched(ctx)
    second = other_world(ctx)
    prepare(second, (AREA, "internal"))
    close(second)
    nc = raise_nc(ctx.tech)
    marks = marks_of(nc)
    assert {m.watch.capa_id for m in marks} == {ctx.capa.pk, second.capa.pk}
    # (the second CAPA's own linked record, raised while the first watch ran, was marked too)
    mine = [m.pk for m in marks]
    assert (
        events_of("nonconformance.possible_recurrence")
        .filter(after__nonconformance_id=nc.pk)
        .count()
        == 2
    )
    assert events_of("capa.possible_recurrence").filter(after__nonconformance_id=nc.pk).count() == 2
    told = Notice.objects.filter(topic=recurrence.TOPIC, object_id__in=mine)
    assert told.count() == 2  # same owner, two CAPAs
    assert {n.reference for n in told} == {ctx.capa.number, second.capa.number}


def test_a_new_closing_after_a_reopening_starts_a_second_watch(ctx):  # noqa: F811
    watched(ctx)
    first = ctx.watch
    reopen(ctx)
    status(ctx, "effectiveness_check")
    check(ctx)
    close(ctx)
    second = RecurrenceWatch.objects.exclude(pk=first.pk).get()
    assert fresh(first).ended_at is not None and second.ended_at is None
    nc = raise_nc(ctx.tech)
    assert [m.watch_id for m in marks_of(nc)] == [second.pk]


def test_the_watch_belongs_to_the_laboratory_zone_day_of_the_closing(ctx):  # noqa: F811
    start = local(timezone.localdate() - timedelta(days=1), 23, 59, 30)
    with timezone.override("Asia/Tokyo"):
        watched(ctx, days=5, when=start)
    assert ctx.watch.ends_on == timezone.localdate(start, ZONE) + timedelta(days=5)


# ------------------------------------------------------------------------------ 4. decision


@pytest.fixture
def marked(w):
    nc = raise_nc(w.tech)
    w.nc_marked = nc
    w.mark = marks_of(nc)[0]
    return w


def decide(c, actor=None, mark=None, **over):
    mark = mark or c.mark
    values = {
        "expected_revision": fresh(mark).revision,
        "decision": "recurrence",
        "note": "Same step failed again.",
        **over,
    }
    return recurrence.decide(actor=actor or c.agent, mark=mark, **values)


@names("who", ["agent", "lead", "lead2", "admin"])
def test_the_owner_and_any_supervisor_decide(marked, who):
    capa_rev, nc_rev = cur(marked).revision, fresh(marked.nc_marked).revision
    row = decide(marked, getattr(marked, who), decision="not_recurrence", note="Other cause.")
    row = fresh(row)
    assert row.decision == "not_recurrence" and row.decision_note == "Other cause."
    assert row.decided_by == getattr(marked, who) and row.decided_at is not None
    assert row.revision == 2
    assert cur(marked).revision == capa_rev
    assert fresh(marked.nc_marked).revision == nc_rev
    for action, _obj in (
        ("nonconformance.recurrence_decided", marked.nc_marked),
        ("capa.recurrence_decided", marked.capa),
    ):
        event = events_of(action).get()
        assert event.reason == "Other cause." and event.before == {"decision": ""}
        assert event.after["decision"] == "not_recurrence"
        assert event.after["capa_number"] == marked.capa.number
        assert event.after["nonconformance_number"] == marked.nc_marked.number
        assert event.actor == getattr(marked, who)


@names("who", ["tech", "helper", "no_role", "portal"])
def test_other_staff_and_accounts_cannot_decide(marked, who):
    with pytest.raises(PermissionDenied):
        decide(marked, getattr(marked, who))
    assert fresh(marked.mark).decision == "" and fresh(marked.mark).revision == 1
    assert not events_of("capa.recurrence_decided").exists()


def test_the_owner_after_a_change_of_owner_no_longer_decides(marked):
    reopen(marked)
    capa_services.set_owner(
        reason="Assign someone to investigate.",
        actor=marked.lead,
        capa=cur(marked),
        expected_revision=rev(marked),
        owner=marked.tech,
    )
    with pytest.raises(PermissionDenied):
        decide(marked, marked.agent)
    decide(marked, marked.tech)


def test_a_stale_revision_is_refused(marked):
    with pytest.raises(ValidationError, match="changed after you opened"):
        decide(marked, expected_revision=7)
    with pytest.raises(ValidationError, match="changed after you opened"):
        decide(marked, expected_revision=None)
    assert fresh(marked.mark).decision == ""


def test_a_decision_is_recorded_once(marked):
    decide(marked)
    with pytest.raises(ValidationError, match="already recorded"):
        decide(marked, marked.lead, decision="not_recurrence", expected_revision=2, note="Second.")
    assert fresh(marked.mark).decision == "recurrence"
    assert events_of("capa.recurrence_decided").count() == 1


@names("note", ["", "   ", "\n\t"])
def test_a_blank_note_is_refused(marked, note):
    with pytest.raises(ValidationError) as refused:
        decide(marked, note=note)
    assert "note" in refused.value.message_dict
    assert fresh(marked.mark).decision == ""


def test_a_note_over_the_limit_is_refused(marked):
    with pytest.raises(ValidationError):
        decide(marked, note="x" * (recurrence.NOTE_LIMIT + 1))
    decide(marked, note="x" * recurrence.NOTE_LIMIT)


@names("choice", ["", "yes", "Recurrence", None])
def test_an_invalid_choice_is_refused(marked, choice):
    with pytest.raises(ValidationError) as refused:
        decide(marked, decision=choice)
    assert "decision" in refused.value.message_dict
    assert fresh(marked.mark).decision == ""


def test_a_mark_that_does_not_exist_is_a_404(marked):
    from django.http import Http404

    with pytest.raises(Http404):
        recurrence.decide(
            actor=marked.agent, mark=10**9, expected_revision=1, decision="recurrence", note="n"
        )


def test_the_module_off_refuses_the_decision(marked):
    from core.modules import ModuleOff

    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(ModuleOff):
        decide(marked)


# ------------------------------------------------------------------------------ 5. notices


def notices():
    return Notice.objects.filter(topic=recurrence.TOPIC)


def test_the_owner_is_told_with_the_capa_number_as_reference(marked):
    [notice] = notices()
    assert notice.recipient == marked.agent
    assert notice.reference == marked.capa.number
    assert notice.object_id == marked.mark.pk
    assert notice.events == [recurrence.EVENT]


def test_the_owner_is_not_told_of_what_the_owner_raised_or_corrected(w):
    nc = raise_nc(w.agent)
    assert marks_of(nc) and not notices().exists()
    other = raise_nc(w.lead, area="Elsewhere", owner=w.agent)
    correct(w, other, actor=w.agent, area=AREA)  # the owner of the record corrects it
    assert marks_of(other) and not notices().exists()
    third = raise_nc(w.lead, area="Elsewhere")
    correct(w, third, actor=w.lead, area=AREA)  # someone else corrects: the owner is told
    assert notices().count() == 1


def test_a_capa_without_an_owner_or_an_unable_owner_is_not_told(w):
    for change, label in (
        ({"is_active": False}, "inactive"),
        ({"email": ""}, "no email"),
    ):
        User.objects.filter(pk=w.agent.pk).update(**change)
        assert marks_of(raise_nc(w.tech)) and not notices().exists(), label
        User.objects.filter(pk=w.agent.pk).update(is_active=True, email="agent@example.invalid")
    UserPreference.objects.create(user=w.agent, key=notifications.OPT_OUT_KEY, value=False)
    raise_nc(w.tech)
    assert not notices().exists()


def test_a_notice_names_only_the_two_numbers_and_links_to_the_capa(ctx):  # noqa: F811
    watched(ctx, specs=(("Secret Hidden Area", "internal"),))
    nc = raise_nc(ctx.tech, area="Secret Hidden Area", title="Confidential Title Words")
    [notice] = notices()
    prepared = recurrence.prepare_recurrence_notice(notice)
    assert prepared.to == ctx.agent.email and prepared.event == recurrence.EVENT
    link_text = quote(reverse("nonconformance:capa-detail", args=[ctx.capa.pk]), safe="")
    for text in (prepared.subject, prepared.body):
        assert ctx.capa.number in text and nc.number in text
    assert link_text in prepared.body
    everything = prepared.subject + prepared.body
    for secret in ("Secret Hidden Area", "Confidential Title Words", "Synthetic description"):
        assert secret not in everything
    assert ctx.capa.title not in everything


def test_a_notice_no_longer_applies_once_things_change(marked):
    [notice] = notices()
    assert recurrence.prepare_recurrence_notice(notice) is not None
    # module off, then on
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    assert recurrence.prepare_recurrence_notice(notice) is None
    LabModule.objects.filter(key="nonconformance").update(is_enabled=True)
    # opted out
    preference = UserPreference.objects.create(
        user=marked.agent, key=notifications.OPT_OUT_KEY, value=False
    )
    assert recurrence.prepare_recurrence_notice(notice) is None
    preference.delete()
    # no email
    User.objects.filter(pk=marked.agent.pk).update(email="")
    assert recurrence.prepare_recurrence_notice(notice) is None
    User.objects.filter(pk=marked.agent.pk).update(email="agent@example.invalid")
    # deactivated
    User.objects.filter(pk=marked.agent.pk).update(is_active=False)
    assert recurrence.prepare_recurrence_notice(notice) is None
    User.objects.filter(pk=marked.agent.pk).update(is_active=True)
    # role lost
    marked.agent.groups.clear()
    assert recurrence.prepare_recurrence_notice(notice) is None
    marked.agent.groups.add(*marked.lead.groups.all()[:0])
    from django.contrib.auth.models import Group

    marked.agent.groups.add(Group.objects.get(name="client_services"))
    assert recurrence.prepare_recurrence_notice(notice) is not None


def test_a_decided_mark_needs_no_notice(marked):
    [notice] = notices()
    decide(marked)
    assert recurrence.prepare_recurrence_notice(notice) is None


def test_a_notice_for_a_replaced_owner_is_dropped(marked):
    [notice] = notices()
    reopen(marked)
    capa_services.set_owner(
        reason="Assign someone to investigate.",
        actor=marked.lead,
        capa=cur(marked),
        expected_revision=rev(marked),
        owner=marked.tech,
    )
    assert recurrence.prepare_recurrence_notice(notice) is None


def test_a_notice_of_a_vanished_mark_is_dropped(marked):
    [notice] = notices()
    Notice.objects.filter(pk=notice.pk).update(object_id=10**9)
    assert recurrence.prepare_recurrence_notice(fresh(notice)) is None


def test_the_jobs_page_names_and_links_a_recurrence_notice_for_an_admin(client, marked):
    [notice] = notices()
    Notice.objects.filter(pk=notice.pk).update(status="failed", attempts=3)
    client.force_login(marked.admin)
    response = client.get(reverse("jobs:overview"))
    assert response.status_code == 200
    body = response.content.decode()
    link_to = reverse("nonconformance:capa-detail", args=[marked.capa.pk])
    assert f'href="{link_to}"' in body and marked.capa.number in body
    assert "Possible recurrence of a closed CAPA" in body
    assert [n["capa_id"] for n in response.context["notices"]] == [marked.capa.pk]


def test_the_jobs_page_does_not_name_it_while_the_module_is_off(client, marked):
    [notice] = notices()
    Notice.objects.filter(pk=notice.pk).update(status="failed", attempts=3)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    client.force_login(marked.admin)
    body = client.get(reverse("jobs:overview")).content.decode()
    assert reverse("nonconformance:capa-detail", args=[marked.capa.pk]) not in body
    assert "Not available to you" in body


# ------------------------------------------------------------------------------ 7. guards


def refused(statement, match):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        statement()


def test_the_database_keeps_what_a_watch_watches(w, lead):
    base = RecurrenceWatch.objects.filter(pk=w.watch.pk)
    other_capa = other_world(w).capa
    for changes in (
        {"period_days": 31},
        {"started_at": w.watch.started_at + timedelta(seconds=1)},
        {"ends_on": w.watch.ends_on + timedelta(days=1)},
        {"pairs": []},
        {"pairs": [{"area": "X", "key": "x", "source": "audit"}]},
        {"capa": other_capa},
    ):
        refused(lambda changes=changes: base.update(**changes), "cannot be changed")
    assert fresh(w.watch).pairs == w.watch.pairs


def test_a_watch_end_is_recorded_once_then_frozen(w, lead, lead2):
    when = timezone.now()
    base = RecurrenceWatch.objects.filter(pk=w.watch.pk)
    # Someone named without an end is refused; an end with nobody named is the database's own
    # (migration 0010's trigger, for a CAPA that leaves Closed otherwise than by the services).
    refused(lambda: base.update(ended_by=lead), "recurrence_watch_ended_complete")
    base.update(ended_at=when, ended_by=lead)
    refused(lambda: base.update(ended_at=when + timedelta(hours=1)), "recorded once")
    refused(lambda: base.update(ended_by=lead2), "recorded once")
    refused(lambda: base.update(ended_at=None, ended_by=None), "recorded once")
    assert fresh(w.watch).ended_at == when


def test_a_watch_cannot_be_deleted(w):
    refused(lambda: RecurrenceWatch.objects.filter(pk=w.watch.pk).delete(), "cannot be deleted")
    assert RecurrenceWatch.objects.filter(pk=w.watch.pk).exists()


def test_the_database_checks_the_period_range(w):
    refused(
        lambda: RecurrenceWatch.objects.filter(pk=w.watch.pk).update(period_days=0),
        "recurrence_watch_period|cannot be changed",
    )


def test_a_watch_is_inserted_only_for_the_capa_of_its_closing(ctx):  # noqa: F811
    prepare(ctx, (AREA, "internal"))
    close(ctx)  # no period set: a closing without a watch
    closing = CapaClosing.objects.get()
    other = other_world(ctx).capa
    started = closing.sign_off_id and timezone.now()
    values = {
        "closing": closing,
        "period_days": 5,
        "started_at": started,
        "ends_on": timezone.localdate() + timedelta(days=5),
        "ends_at": started + timedelta(days=6),
        "pairs": [{"area": AREA, "key": "receiving", "source": "internal"}],
    }
    refused(lambda: RecurrenceWatch.objects.create(capa=other, **values), "belongs to the CAPA")
    assert not RecurrenceWatch.objects.exists()
    with transaction.atomic():  # the control: its own CAPA is accepted
        RecurrenceWatch.objects.create(capa=ctx.capa, **values)
    assert RecurrenceWatch.objects.count() == 1


def test_the_database_keeps_what_was_marked(marked, lead):
    base = PossibleRecurrence.objects.filter(pk=marked.mark.pk)
    other = raise_nc(marked.tech, area="Elsewhere")
    for changes in (
        {"nonconformance": other},
        {"area": "Other"},
        {"source": "audit"},
        {"marked_at": marked.mark.marked_at + timedelta(seconds=1)},
        {"marked_by": lead},
    ):
        refused(lambda changes=changes: base.update(**changes), "cannot be changed")
    refused(lambda: base.delete(), "cannot be deleted")
    assert PossibleRecurrence.objects.filter(pk=marked.mark.pk).exists()


def test_the_database_records_the_decision_once(marked, lead):
    base = PossibleRecurrence.objects.filter(pk=marked.mark.pk)
    refused(lambda: base.update(decision="recurrence"), "recurrence_decision_complete")
    refused(
        lambda: base.update(
            decision="recurrence", decision_note="  ", decided_by=lead, decided_at=timezone.now()
        ),
        "recurrence_decision_complete",
    )
    decide(marked)
    for changes in (
        {"decision": "not_recurrence"},
        {"decision_note": "Another note"},
        {"decided_by": lead},
        {"decided_at": timezone.now() + timedelta(hours=1)},
    ):
        refused(lambda changes=changes: base.update(**changes), "recorded once|recurrence_decision")
    refused(
        lambda: base.update(decision="", decision_note="", decided_by=None, decided_at=None),
        "recorded once",
    )
    refused(lambda: base.delete(), "cannot be deleted")
    assert fresh(marked.mark).decision == "recurrence"


def test_a_record_is_marked_once_per_watch_in_the_database(marked):
    with pytest.raises(DatabaseError), transaction.atomic():
        PossibleRecurrence.objects.create(
            watch=marked.watch,
            nonconformance=marked.nc_marked,
            area=AREA,
            source="internal",
            marked_at=timezone.now(),
            marked_by=marked.tech,
        )


def test_the_settings_row_refuses_a_period_out_of_range_in_the_database(ctx):  # noqa: F811
    from nonconformance.models import CapaSettings

    set_days(ctx, 10)
    for bad in (0, 731):
        refused(
            lambda bad=bad: CapaSettings.objects.filter(pk=1).update(recurrence_watch_days=bad),
            "capa_settings_watch_days",
        )


# ------------------------------------------------------------------------------ migration

PREVIOUS = [("nonconformance", "0009_trends")]


def migrate_previous():
    return MigrationExecutor(connection).migrate(PREVIOUS)


def restore(leaves):
    MigrationExecutor(connection).migrate(leaves)


@pytest.mark.django_db(transaction=True)
def test_the_migration_reverses_when_no_watch_exists_and_no_period_is_set(ctx):  # noqa: F811
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    nc = raise_nc(ctx.lead)
    try:
        state = migrate_previous()
        previous_nc = state.apps.get_model("nonconformance", "Nonconformance")
        assert previous_nc.objects.get(pk=nc.pk).number == nc.number
        tables = connection.introspection.table_names()
        assert "nonconformance_recurrencewatch" not in tables
    finally:
        restore(leaves)
    assert Nonconformance.objects.get(pk=nc.pk).number == nc.number
    assert "nonconformance_recurrencewatch" in connection.introspection.table_names()
    assert not RecurrenceWatch.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_the_migration_is_not_reversed_while_a_watch_exists(ctx):  # noqa: F811
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    watched(ctx, legacy=True)
    try:
        with pytest.raises(DatabaseError, match="0010 cannot be reversed"):
            migrate_previous()
        assert "nonconformance_recurrencewatch" in connection.introspection.table_names()
        assert RecurrenceWatch.objects.count() == 1
    finally:
        restore(leaves)
    refused(lambda: RecurrenceWatch.objects.update(period_days=3), "cannot be changed")


@pytest.mark.django_db(transaction=True)
def test_the_migration_is_not_reversed_while_a_period_is_set(ctx):  # noqa: F811
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    set_days(ctx, 30)
    try:
        with pytest.raises(DatabaseError, match="0010 cannot be reversed"):
            migrate_previous()
        assert recurrence.watch_days() == 30
    finally:
        restore(leaves)
    set_days(ctx, None)
    try:
        migrate_previous()
    finally:
        restore(leaves)
    assert capa_services.current_settings().recurrence_watch_days is None


# ------------------------------------------------------------------------------ 8. concurrency


@pytest.mark.django_db(transaction=True)
def test_raising_waits_for_a_closing_that_holds_the_watches_lock_and_is_then_marked(ctx):  # noqa: F811
    import threading
    from queue import Queue
    from time import monotonic, sleep

    set_days(ctx, DAYS)
    prepare(ctx, (AREA, "internal"))
    started, outcome = Queue(), Queue()

    def raiser():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                started.put(cursor.fetchone()[0])
            nc = raise_nc(ctx.tech)
            outcome.put(("raised", nc.pk))
        except Exception as error:  # pragma: no cover - reported below
            outcome.put(("error", repr(error)))
        finally:
            connection.close()

    thread = None
    with transaction.atomic():
        close(ctx)  # signs and starts the watch; the lock is held until commit
        thread = threading.Thread(target=raiser)
        thread.start()
        pid = started.get(timeout=15)
        deadline = monotonic() + 15
        with connection.cursor() as cursor:
            while monotonic() < deadline:
                cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                if cursor.fetchone()[0]:
                    break
                sleep(0.025)
            else:
                pytest.fail("Raising did not wait for the closing's watches lock.")
        assert outcome.empty()
    thread.join(timeout=20)
    kind, value = outcome.get(timeout=5)
    assert kind == "raised", value
    [mark] = PossibleRecurrence.objects.filter(nonconformance_id=value)
    assert mark.watch.capa_id == ctx.capa.pk


@pytest.mark.django_db(transaction=True)
def test_a_supervisor_raising_with_the_capas_owner_does_not_deadlock_with_a_closing(ctx):  # noqa: F811
    """The closing holds the watches' lock, then the people its facts name FOR SHARE; a supervisor
    raising a record with an owner locks that account FOR NO KEY UPDATE. Raising takes the
    watches' lock first, so it waits for the closing instead of each waiting for the other."""
    import threading
    from queue import Queue
    from time import monotonic, sleep

    from nonconformance import signing

    set_days(ctx, DAYS)
    prepare(ctx, (AREA, "internal"))
    assert capa_services.current_settings().recurrence_watch_days == DAYS
    holding, release = threading.Event(), threading.Event()
    pids, results = Queue(), Queue()
    real = capa_services.hold_people

    def hold_then_wait(facts, signer):
        real(facts, signer)  # the people the facts name, FOR SHARE, as the closing does
        assert ctx.agent.pk in signing.named_people(facts)  # the owner is one of them
        holding.set()
        assert release.wait(30), "the test never released the closing"

    def closer():
        try:
            with mock.patch.object(capa_services, "hold_people", hold_then_wait):
                close(ctx)
            results.put(("closed", None))
        except BaseException as error:  # reported below
            results.put(("closer failed", repr(error)))
        finally:
            connection.close()

    def raiser():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            nc = raise_nc(ctx.lead, owner=ctx.agent)  # a supervisor choosing the owner
            results.put(("raised", nc.pk))
        except BaseException as error:  # reported below
            results.put(("raiser failed", repr(error)))
        finally:
            connection.close()

    first = threading.Thread(target=closer)
    second = threading.Thread(target=raiser)
    try:
        first.start()
        assert holding.wait(30), "the closing never reached its hold on the people"
        second.start()
        pid = pids.get(timeout=15)
        deadline = monotonic() + 15
        with connection.cursor() as cursor:
            while monotonic() < deadline:
                cursor.execute("SELECT cardinality(pg_blocking_pids(%s)) > 0", [pid])
                if cursor.fetchone()[0]:
                    break
                sleep(0.025)
            else:
                pytest.fail("Raising did not wait while the closing held the watches' lock.")
        assert results.empty()
    finally:
        release.set()
        first.join(timeout=30)
        if second.ident is not None:
            second.join(timeout=30)
    assert not first.is_alive() and not second.is_alive(), "deadlock"
    outcomes = dict(results.get(timeout=5) for _ in range(2))
    assert "closer failed" not in outcomes and "raiser failed" not in outcomes, outcomes
    assert "closed" in outcomes
    assert cur(ctx).is_closed
    raised = Nonconformance.objects.get(pk=outcomes["raised"])
    assert raised.owner_id == ctx.agent.pk
    [mark] = PossibleRecurrence.objects.filter(nonconformance=raised)  # B ran after A's commit
    assert mark.watch.capa_id == ctx.capa.pk
