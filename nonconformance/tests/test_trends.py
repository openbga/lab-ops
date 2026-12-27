"""Trend rules and the trends they reach: writing, changing and retiring rules, the count the
scheduled job makes, the notice, the CAPA decision, the database guards, the pages and the
demonstration data. All data is synthetic."""

import threading
from datetime import date, datetime, time, timedelta
from unittest import mock
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent, LabModule, UserPreference
from core.modules import ModuleOff
from desk import notifications
from jobs import registry
from jobs.models import Notice
from nonconformance import capa_services, services, trends
from nonconformance.models import (
    Capa,
    CapaOrigin,
    CapaStatus,
    Nonconformance,
    Status,
    Trend,
    TrendCount,
    TrendRule,
)
from nonconformance.tests.conftest import PASSWORD  # noqa: F401

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize
ZONE = ZoneInfo(settings.TIME_ZONE)
NOW = datetime(2026, 6, 17, 12, 0, tzinfo=ZONE)
REASON = "The laboratory changed its practice."


def local(day, hour, minute=0, second=0):
    return datetime.combine(day, time(hour, minute, second), tzinfo=ZONE)


TODAY = NOW.date()


def fresh(obj):
    return type(obj).objects.get(pk=obj.pk)


def events_of(action):
    return AuditEvent.objects.filter(action=action).order_by("occurred_at", "id")


@pytest.fixture(autouse=True)
def on(module_on):
    return module_on


def nc(actor, *, source="internal", area="", at=None, status=None):
    record = services.raise_nonconformance(
        actor=actor,
        title="Synthetic record title",
        description="Synthetic description.",
        source=source,
        severity="minor",
        area=area,
    )
    changes = {"raised_at": at or NOW - timedelta(hours=1)}
    if status == Status.CLOSED:  # the database wants an owner other than who closed it
        other = type(actor).objects.exclude(pk=actor.pk).first()
        changes |= {
            "status": status,
            "owner": other,
            "closed_by": actor,
            "closed_at": changes["raised_at"],
        }
    elif status:
        changes["status"] = status
    Nonconformance.objects.filter(pk=record.pk).update(**changes)
    return fresh(record)


def many(actor, count, **kwargs):
    return [nc(actor, **kwargs) for _ in range(count)]


def make_rule(by, **kwargs):
    values = {
        "name": "Synthetic rule",
        "sources": [],
        "grouping": "all",
        "period_days": 7,
        "threshold": 3,
        "created_by": by,
    }
    values.update(kwargs)
    return TrendRule.objects.create(**values)


def count(rule, actor, now=NOW):
    with transaction.atomic():
        return trends.count_rule(rule, now=now, actor=actor)


def new_rule(actor, **kwargs):
    values = {
        "name": "Labelling errors",
        "sources": ["internal"],
        "grouping": "area",
        "period_days": 30,
        "threshold": 3,
    }
    values.update(kwargs)
    return trends.create_rule(actor=actor, **values)


@pytest.fixture
def rule(lead):
    return make_rule(lead)


@pytest.fixture
def trend(lead, tech, rule):
    many(tech, 3)
    (reached,) = count(rule, lead)
    return reached


# ------------------------------------------------------------------------------ rules: create


def test_a_supervisor_writes_a_rule_and_it_is_audited(lead):
    created, reached = new_rule(lead, sources=["internal", "complaint"])
    assert reached == []
    assert created.revision == 1 and created.created_by == lead
    assert created.name == "Labelling errors" and not created.is_retired
    (event,) = events_of("trend_rule.created")
    assert event.actor == lead and event.object_id == str(created.pk)
    assert event.after["name"] == "Labelling errors"
    assert event.after["threshold"] == 3


def test_sources_are_stored_in_the_lists_order(lead):
    created, _ = new_rule(lead, sources=["other", "complaint", "audit"])
    assert fresh(created).sources == ["complaint", "audit", "other"]


def test_no_sources_means_every_source(lead):
    created, _ = new_rule(lead, sources=[])
    assert fresh(created).sources == []
    assert trends.describe_sources([]) == "Every nonconformance"


@names(
    "field, value",
    [
        ("name", ""),
        ("name", "   "),
        ("name", "x" * 121),
        ("sources", ["nonsense"]),
        ("grouping", "weekly"),
        ("period_days", 0),
        ("period_days", 366),
        ("period_days", "7"),
        ("threshold", 1),
        ("threshold", 1000),
        ("threshold", None),
    ],
)
def test_a_rule_is_refused_with_a_bad_detail(lead, field, value):
    with pytest.raises(ValidationError) as caught:
        new_rule(lead, **{field: value})
    assert field in caught.value.message_dict
    assert not TrendRule.objects.exists()


@names("period, threshold", [(1, 2), (365, 999)])
def test_the_limits_themselves_are_allowed(lead, period, threshold):
    created, _ = new_rule(lead, period_days=period, threshold=threshold)
    assert (created.period_days, created.threshold) == (period, threshold)


def test_a_rule_name_is_tidied(lead):
    created, _ = new_rule(lead, name="  Labelling   errors ")
    assert created.name == "Labelling errors"


def test_writing_a_rule_counts_it_at_once_and_returns_the_trends(lead, tech):
    many(tech, 3, area="Receiving", at=timezone.now() - timedelta(minutes=5))
    created, reached = new_rule(lead, period_days=7, threshold=3)
    assert len(reached) == 1 and reached[0].rule == created and reached[0].count == 3
    assert Trend.objects.count() == 1


# ------------------------------------------------------------------------------ rule names


def test_a_name_in_use_is_refused_whatever_its_case_and_spacing(lead, rule):
    for name in ("synthetic rule", "  SYNTHETIC   Rule "):
        with pytest.raises(ValidationError) as caught:
            new_rule(lead, name=name)
        assert caught.value.message_dict["name"] == [trends.NAME_IN_USE]
    assert TrendRule.objects.count() == 1


def test_a_change_to_a_name_in_use_is_refused_but_keeping_your_own_is_not(lead, rule):
    other = make_rule(lead, name="Other rule")
    with pytest.raises(ValidationError) as caught:
        change(lead, other, name="SYNTHETIC RULE")
    assert caught.value.message_dict["name"] == [trends.NAME_IN_USE]
    change(lead, other, name="OTHER RULE")  # only its own letter case changes
    assert fresh(other).name == "OTHER RULE"


def test_a_retired_rules_name_may_be_used_again(lead, rule):
    trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason=REASON)
    again, _ = new_rule(lead, name="Synthetic rule")
    assert again.name == "Synthetic rule" and TrendRule.objects.count() == 2


def test_the_service_refuses_a_name_of_a_rule_in_use_written_any_other_way(lead, rule):
    # The services compare the names of the rules in use as they stand (round 2 of the review
    # removed the stored key), so a rule written through the ORM counts too.
    with pytest.raises(ValidationError):
        new_rule(lead, name="SYNTHETIC RULE")
    TrendRule.objects.filter(pk=rule.pk).update(
        retired_at=timezone.now(), retired_by=lead, retire_reason="Done."
    )
    assert new_rule(lead, name="synthetic rule")[0].name == "synthetic rule"


# ------------------------------------------------------------------------------ roles


@names("who", ["tech", "agent"])
def test_staff_without_the_supervisor_role_cannot_write_or_change_a_rule(request, who, rule):
    actor = request.getfixturevalue(who)
    with pytest.raises(PermissionDenied):
        new_rule(actor)
    with pytest.raises(PermissionDenied):
        trends.change_rule(
            actor=actor,
            rule=rule,
            expected_revision=rule.revision,
            name="Other",
            period_days=7,
            threshold=3,
            reason=REASON,
        )
    with pytest.raises(PermissionDenied):
        trends.retire_rule(actor=actor, rule=rule, expected_revision=rule.revision, reason=REASON)
    assert TrendRule.objects.count() == 1 and fresh(rule).revision == 1


def test_an_admin_writes_a_rule(admin):
    created, _ = new_rule(admin)
    assert created.created_by == admin


def test_an_account_deactivated_or_stripped_of_the_role_is_refused(make_user):
    gone = make_user("gone", "supervisor")
    stripped = make_user("stripped", "supervisor")
    type(gone).objects.filter(pk=gone.pk).update(is_active=False)
    stripped.groups.clear()
    for actor in (gone, stripped):
        with pytest.raises(PermissionDenied):
            new_rule(actor)
    assert not TrendRule.objects.exists()


def test_the_module_off_refuses_a_rule(lead, on):
    LabModule.objects.filter(pk=on.pk).update(is_enabled=False)
    with pytest.raises(ModuleOff):
        new_rule(lead)


# ------------------------------------------------------------------------------ rules: change


def change(actor, rule, **kwargs):
    values = {
        "expected_revision": fresh(rule).revision,
        "name": rule.name,
        "period_days": rule.period_days,
        "threshold": rule.threshold,
        "reason": REASON,
    }
    values.update(kwargs)
    return trends.change_rule(actor=actor, rule=rule, **values)


def test_a_rule_changes_with_a_reason_and_the_audit_keeps_before_and_after(lead, rule):
    changed, reached = change(lead, rule, name="Renamed", period_days=14, threshold=5)
    assert reached == []
    row = fresh(rule)
    assert (row.name, row.period_days, row.threshold, row.revision) == ("Renamed", 14, 5, 2)
    (event,) = events_of("trend_rule.changed")
    assert event.before == {"name": "Synthetic rule", "period_days": 7, "threshold": 3}
    assert event.after == {"name": "Renamed", "period_days": 14, "threshold": 5}
    assert event.reason == REASON


def test_a_change_needs_a_reason(lead, rule):
    with pytest.raises(ValidationError) as caught:
        change(lead, rule, name="Renamed", reason="  ")
    assert "reason" in caught.value.message_dict
    assert fresh(rule).name == "Synthetic rule"


def test_a_change_that_changes_nothing_is_refused(lead, rule):
    with pytest.raises(ValidationError, match="Change at least one detail"):
        change(lead, rule)
    assert fresh(rule).revision == 1


def test_a_change_from_an_earlier_reading_is_refused(lead, rule):
    change(lead, rule, name="First")
    with pytest.raises(ValidationError, match="changed after you opened it"):
        change(lead, rule, expected_revision=1, name="Second")
    with pytest.raises(ValidationError, match="changed after you opened it"):
        change(lead, rule, expected_revision=None, name="Second")
    assert fresh(rule).name == "First"


def test_a_change_is_checked_for_its_values(lead, rule):
    with pytest.raises(ValidationError):
        change(lead, rule, threshold=1)
    with pytest.raises(ValidationError):
        change(lead, rule, period_days=400)


def test_a_retired_rule_cannot_change_or_retire_again(lead, rule):
    trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason=REASON)
    with pytest.raises(ValidationError, match="retired"):
        change(lead, rule, name="Renamed")
    with pytest.raises(ValidationError, match="retired"):
        trends.retire_rule(actor=lead, rule=rule, expected_revision=2, reason=REASON)


def test_changing_a_rule_counts_it_and_the_trend_keeps_the_rule_as_it_stood(lead, tech, rule):
    many(tech, 3, at=timezone.now() - timedelta(minutes=5))
    changed, reached = change(lead, rule, name="Renamed", threshold=3, period_days=10)
    (found,) = reached
    assert found.rule_name == "Renamed" and found.period_days == 10
    change(lead, rule, name="Later name", threshold=9, period_days=20)
    found = fresh(found)
    assert (found.rule_name, found.threshold, found.period_days) == ("Renamed", 3, 10)


# ------------------------------------------------------------------------------ rules: retire


def test_retiring_needs_a_reason_and_is_audited(lead, rule):
    with pytest.raises(ValidationError) as caught:
        trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason="")
    assert "reason" in caught.value.message_dict
    retired = trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason=REASON)
    assert retired.is_retired and retired.retired_by == lead and retired.revision == 2
    (event,) = events_of("trend_rule.retired")
    assert event.before == {"retired": False} and event.after == {"retired": True}
    assert event.reason == REASON


def test_retiring_from_an_earlier_reading_is_refused(lead, rule):
    with pytest.raises(ValidationError, match="changed after you opened it"):
        trends.retire_rule(actor=lead, rule=rule, expected_revision=5, reason=REASON)


def test_a_retired_rule_is_not_counted_by_the_job_and_its_waiting_trend_waits(lead, tech):
    rule = make_rule(lead)
    many(tech, 3)
    (waiting_trend,) = count(rule, lead)
    trends.retire_rule(actor=lead, rule=rule, expected_revision=1, reason=REASON)
    many(tech, 3)
    result = trends.count_trends(now=NOW)
    assert result["rules"] == 0 and result["trends"] == 0
    assert Trend.objects.count() == 1
    assert fresh(waiting_trend).is_waiting


# ------------------------------------------------------------------------------ counting


def reached_counts(rule, actor, now=NOW):
    return sorted(t.count for t in count(rule, actor, now))


def test_the_period_starts_on_the_first_laboratory_day(lead, tech):
    rule = make_rule(lead, period_days=5, threshold=2)
    first = TODAY - timedelta(days=4)
    nc(tech, at=local(first - timedelta(days=1), 23, 59, 59))  # the day before: out
    nc(tech, at=local(first, 0, 0, 1))  # just after local midnight of the first day: in
    nc(tech, at=local(first, 0, 0, 0))  # midnight itself: in
    (found,) = count(rule, lead)
    assert found.count == 2 and found.counted_from == first


def test_one_record_before_midnight_is_not_enough(lead, tech):
    rule = make_rule(lead, period_days=5, threshold=2)
    first = TODAY - timedelta(days=4)
    nc(tech, at=local(first - timedelta(days=1), 23, 59, 59))
    nc(tech, at=local(first, 0, 0, 1))
    assert count(rule, lead) == []


def test_the_period_of_one_day_is_today_only(lead, tech):
    rule = make_rule(lead, period_days=1, threshold=2)
    nc(tech, at=local(TODAY - timedelta(days=1), 23, 0))
    nc(tech, at=local(TODAY, 8))
    assert count(rule, lead) == []
    nc(tech, at=local(TODAY, 9))
    assert reached_counts(rule, lead) == [2]


def test_records_raised_after_now_are_not_counted(lead, tech):
    rule = make_rule(lead, threshold=2)
    nc(tech, at=NOW - timedelta(hours=1))
    nc(tech, at=NOW + timedelta(hours=1))
    assert count(rule, lead) == []


def test_the_sources_filter(lead, tech):
    rule = make_rule(lead, sources=["complaint", "audit"], threshold=2)
    nc(tech, source="complaint")
    nc(tech, source="internal")
    nc(tech, source="equipment")
    assert count(rule, lead) == []
    nc(tech, source="audit")
    (found,) = count(rule, lead)
    assert found.count == 2 and found.sources == ["complaint", "audit"]


def test_every_source_counts_when_none_are_named(lead, tech):
    rule = make_rule(lead, sources=[], threshold=3)
    nc(tech, source="complaint")
    nc(tech, source="internal")
    nc(tech, source="equipment")
    assert reached_counts(rule, lead) == [3]


def test_all_together_makes_one_group(lead, tech):
    rule = make_rule(lead, grouping="all", threshold=3)
    nc(tech, area="Receiving", source="audit")
    nc(tech, area="", source="internal")
    nc(tech, area="Pre-analytics", source="complaint")
    (found,) = count(rule, lead)
    assert found.count == 3 and found.group_label


def test_by_area_counts_each_area_on_its_own(lead, tech):
    rule = make_rule(lead, grouping="area", threshold=2)
    many(tech, 2, area="Receiving")
    many(tech, 1, area="Pre-analytics")
    many(tech, 2, area="Chemistry", source="audit")
    found = count(rule, lead)
    assert sorted(t.group_area for t in found) == ["Chemistry", "Receiving"]
    assert all(t.group_source == "" for t in found)


def test_by_source_counts_each_source_on_its_own(lead, tech):
    rule = make_rule(lead, grouping="source", threshold=2)
    many(tech, 2, source="internal", area="A")
    many(tech, 2, source="audit", area="B")
    nc(tech, source="complaint")
    found = count(rule, lead)
    assert sorted(t.group_source for t in found) == ["audit", "internal"]
    assert all(t.group_area == "" for t in found)


def test_by_area_and_source_counts_each_pair(lead, tech):
    rule = make_rule(lead, grouping="area_source", threshold=2)
    many(tech, 2, source="internal", area="Receiving")
    nc(tech, source="audit", area="Receiving")
    many(tech, 2, source="audit", area="Chemistry")
    found = count(rule, lead)
    assert sorted((t.group_area, t.group_source) for t in found) == [
        ("Chemistry", "audit"),
        ("Receiving", "internal"),
    ]


def test_area_spaces_and_case_make_one_group_and_the_first_label_is_kept(lead, tech):
    rule = make_rule(lead, grouping="area", threshold=3)
    nc(tech, area="Cold  Room", at=NOW - timedelta(hours=3))
    nc(tech, area="cold room", at=NOW - timedelta(hours=2))
    nc(tech, area=" COLD ROOM ", at=NOW - timedelta(hours=1))
    (found,) = count(rule, lead)
    assert found.count == 3 and found.group_area == "Cold  Room"  # as written on the oldest
    assert trends.area_key(" Cold   ROOM") == "cold room"


def test_a_blank_area_is_skipped_by_area_groupings_but_counted_by_all_and_source(lead, tech):
    many(tech, 3, area="")
    many(tech, 1, area="   ")
    assert count(make_rule(lead, grouping="area"), lead) == []
    assert count(make_rule(lead, grouping="area_source", name="Both"), lead) == []
    assert reached_counts(make_rule(lead, grouping="all", name="All"), lead) == [4]
    assert reached_counts(make_rule(lead, grouping="source", name="Src"), lead) == [4]


def test_closed_records_count(lead, tech):
    rule = make_rule(lead, threshold=3)
    many(tech, 3, status=Status.CLOSED)
    assert reached_counts(rule, lead) == [3]


def test_the_threshold_boundary(lead, tech):
    rule = make_rule(lead, threshold=4)
    many(tech, 3)
    assert count(rule, lead) == []
    nc(tech)
    assert reached_counts(rule, lead) == [4]


def test_each_record_is_counted_once_per_rule_but_by_every_rule(lead, tech):
    first, second = make_rule(lead), make_rule(lead, name="Another rule")
    many(tech, 3)
    assert reached_counts(first, lead) == [3]
    assert count(first, lead) == []
    assert TrendCount.objects.filter(rule=first).count() == 3
    assert reached_counts(second, lead) == [3]
    assert TrendCount.objects.count() == 6


def test_a_waiting_trend_blocks_its_group_and_a_new_trend_follows_its_decision(lead, tech):
    rule = make_rule(lead, grouping="area", threshold=2)
    many(tech, 2, area="Receiving")
    (first,) = count(rule, lead)
    many(tech, 2, area="Receiving")
    assert count(rule, lead) == []  # the group waits
    assert Trend.objects.count() == 1
    # another group is not blocked
    many(tech, 2, area="Chemistry")
    (other,) = count(rule, lead)
    assert other.group_area == "Chemistry"
    # Decided before the count's clock: a decision recorded after it would still hold the group.
    with mock.patch("django.utils.timezone.now", return_value=NOW - timedelta(minutes=1)):
        trends.record_no_capa(actor=lead, trend=first, expected_revision=1, note="Each corrected.")
    (second,) = count(rule, lead)
    assert second.group_area == "Receiving" and second.count == 2
    counted = set(
        TrendCount.objects.filter(trend=first).values_list("nonconformance_id", flat=True)
    )
    assert not counted & set(second.counted.values_list("nonconformance_id", flat=True))


def test_the_trend_stores_its_facts_and_a_number(lead, tech):
    rule = make_rule(lead, name="Stored", sources=["internal"], grouping="source", threshold=2)
    records = many(tech, 2)
    (found,) = count(rule, lead)
    assert found.number == f"TRD-{found.pk:06d}"
    assert found.rule == rule and found.rule_name == "Stored"
    assert (found.sources, found.grouping) == (["internal"], "source")
    assert (found.period_days, found.threshold, found.count) == (7, 2, 2)
    assert found.counted_from == TODAY - timedelta(days=6) and found.reached_at == NOW
    assert found.raised_by == lead and found.is_waiting
    assert list(trends.counted_records(found)) == records
    (event,) = events_of("trend.reached")
    assert event.after["nonconformance_ids"] == [r.pk for r in records]


def test_the_job_counts_every_rule_that_is_in_use(lead, tech):
    make_rule(lead, name="One")
    make_rule(lead, name="Two", threshold=2)
    many(tech, 3)
    result = trends.count_trends(now=NOW)
    assert result == {"rules": 2, "trends": 2, "busy": 0}
    assert trends.count_trends(now=NOW) == {"rules": 2, "trends": 0, "busy": 0}
    assert {t.raised_by.username for t in Trend.objects.all()} != {"lead"}  # the system account


def test_the_job_does_nothing_with_the_module_off(lead, tech, on):
    make_rule(lead)
    many(tech, 3)
    LabModule.objects.filter(pk=on.pk).update(is_enabled=False)
    assert trends.count_trends(now=NOW) == {"rules": 0, "trends": 0, "busy": 0}
    assert not Trend.objects.exists()


def test_the_job_is_registered_before_the_notices_are_sent():
    keys = [job.name for job in registry.JOBS]
    assert "count_trends" in keys
    assert keys.index("count_trends") < keys.index("send_notices")
    assert "nonconformance.trend" in registry.NOTICE_TOPICS


@pytest.mark.django_db(transaction=True)
def test_the_job_leaves_a_rule_another_transaction_holds_for_the_next_run(make_user, module_on):
    lead = make_user("lead", "supervisor")
    tech = make_user("tech", "technical")
    held, free = make_rule(lead, name="Held"), make_rule(lead, name="Free")
    many(tech, 3)
    holding, release = threading.Event(), threading.Event()

    def hold():
        try:
            with transaction.atomic():
                TrendRule.objects.select_for_update().get(pk=held.pk)
                holding.set()
                release.wait(timeout=30)
        finally:
            connections.close_all()

    keeper = threading.Thread(target=hold)
    keeper.start()
    try:
        assert holding.wait(timeout=10)
        result = trends.count_trends(now=NOW)
    finally:
        release.set()
        keeper.join(timeout=30)
    assert result == {"rules": 1, "trends": 1, "busy": 1}
    assert Trend.objects.get().rule_id == free.pk
    assert trends.count_trends(now=NOW)["trends"] == 1  # the next run reaches the held rule


# ------------------------------------------------------------------------------ notices


def notified():
    return set(
        Notice.objects.filter(topic=trends.TOPIC).values_list("recipient__username", flat=True)
    )


def test_notices_go_to_each_active_supervisor_except_the_one_whose_save_reached_it(
    lead, lead2, admin, tech, agent
):
    many(tech, 3, at=timezone.now() - timedelta(minutes=5))
    new_rule(lead, grouping="all", sources=[], period_days=7, threshold=3)
    assert notified() == {"lead2", "admin"}
    notice = Notice.objects.filter(recipient=admin).get()
    trend = Trend.objects.get()
    assert (notice.object_id, notice.reference) == (trend.pk, trend.number)
    assert notice.events == [trends.EVENT]


def test_the_jobs_account_is_not_told_and_the_rest_are(lead, lead2, tech):
    make_rule(lead, name="Rule")
    many(tech, 3)
    trends.count_trends(now=NOW)
    assert notified() == {"lead", "lead2"}


def test_notices_skip_people_who_cannot_or_will_not_be_told(make_user, clinic, tech):
    make_user("wanted", "supervisor")
    make_user("noemail", "supervisor")
    type(tech).objects.filter(username="noemail").update(email="")
    off = make_user("off", "supervisor")
    UserPreference.objects.create(user=off, key=notifications.OPT_OUT_KEY, value=False)
    inactive = make_user("inactive", "supervisor")
    type(tech).objects.filter(pk=inactive.pk).update(is_active=False)
    make_user("portal_sup", "supervisor", client=clinic)
    actor = make_user("actor", "supervisor")
    people = trends.supervisors_to_tell(exclude=(actor.pk,))
    assert [p.username for p in people] == ["wanted"]


@names("size", [1, 30])
def test_choosing_supervisors_does_not_read_each_notice_setting(
    make_user, size, django_assert_max_num_queries
):
    people = [make_user(f"supervisor-{number}", "supervisor") for number in range(size)]
    muted = make_user("muted", "supervisor")
    UserPreference.objects.create(user=muted, key=notifications.OPT_OUT_KEY, value=False)
    with django_assert_max_num_queries(3):
        assert trends.supervisors_to_tell() == people


def trend_notice(person, a_trend):
    return Notice.objects.create(
        recipient=person,
        topic=trends.TOPIC,
        object_id=a_trend.pk,
        reference=a_trend.number,
        events=[trends.EVENT],
        next_attempt_at=timezone.now(),
    )


def test_a_notice_names_the_trend_and_links_to_it_and_nothing_else(lead, lead2, tech):
    rule = make_rule(lead, name="Secret Rule Name", grouping="area", threshold=2)
    records = many(tech, 2, area="Hidden Area")
    (found,) = count(rule, lead)
    notice = trend_notice(lead2, found)
    prepared = trends.prepare_trend_notice(notice)
    assert prepared.to == lead2.email
    link = quote(reverse("nonconformance:trend-detail", args=[found.pk]), safe="")
    for text in (prepared.subject, prepared.body):
        assert found.number in text
    assert link in prepared.body
    text = prepared.subject + prepared.body
    for secret in ("Secret Rule Name", "Hidden Area", "Synthetic record title"):
        assert secret not in text
    for record in records:
        assert record.number not in text


def test_a_notice_no_longer_applies_once_things_change(lead, lead2, tech, on):
    rule = make_rule(lead, threshold=2)
    many(tech, 2)
    (found,) = count(rule, lead)
    notice = trend_notice(lead2, found)
    assert trends.prepare_trend_notice(notice) is not None
    # recipient loses the role
    lead2.groups.clear()
    assert trends.prepare_trend_notice(notice) is None
    lead2.groups.add(*lead.groups.all())
    assert trends.prepare_trend_notice(notice) is not None
    # recipient deactivated
    type(lead2).objects.filter(pk=lead2.pk).update(is_active=False)
    assert trends.prepare_trend_notice(notice) is None
    type(lead2).objects.filter(pk=lead2.pk).update(is_active=True)
    # module off
    LabModule.objects.filter(pk=on.pk).update(is_enabled=False)
    assert trends.prepare_trend_notice(notice) is None
    LabModule.objects.filter(pk=on.pk).update(is_enabled=True)
    # decided
    trends.record_no_capa(actor=lead, trend=found, expected_revision=1, note="Each corrected.")
    assert trends.prepare_trend_notice(notice) is None


# ------------------------------------------------------------------------------ decisions


def test_opening_a_capa_for_a_trend(lead, tech, trend):
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=lead,
        trend=trend,
        expected_revision=trend.revision,
        title="Labelling",
        problem="Trend problem statement.",
    )
    assert capa.origin == CapaOrigin.TREND and capa.owner is None
    row = fresh(trend)
    assert row.decision == "capa_opened" and row.capa_id == capa.pk
    assert row.decided_by == lead and row.revision == 2
    (decided,) = events_of("trend.decided")
    assert decided.object_id == str(trend.pk) and decided.after["capa_number"] == capa.number
    (linked,) = events_of("capa.trend_linked")
    assert linked.object_id == str(capa.pk) and linked.after["trend_number"] == trend.number


def test_a_capa_opened_for_a_trend_may_have_an_active_staff_owner(lead, tech, agent, trend):
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=lead,
        trend=trend,
        expected_revision=1,
        title="T",
        problem="P",
        owner=agent,
    )
    assert capa.owner == agent


def test_the_owner_of_a_trend_capa_must_be_active_staff(lead, make_user, clinic, trend):
    gone = make_user("gone", "technical")
    type(gone).objects.filter(pk=gone.pk).update(is_active=False)
    for owner in (gone, make_user("portal_owner", client=clinic)):
        with pytest.raises((ValidationError, PermissionDenied)):
            trends.open_capa(
                reason="Follow up on the repeated incidents.",
                actor=lead,
                trend=trend,
                expected_revision=1,
                title="T",
                problem="P",
                owner=owner,
            )
    assert fresh(trend).is_waiting and not Capa.objects.exists()


def make_capa(actor):
    return capa_services.raise_capa(
        actor=actor, title="Existing", problem="Existing problem.", origin=CapaOrigin.OTHER
    )


def test_linking_an_open_capa_advances_its_revision(lead, trend):
    capa = make_capa(lead)
    before = fresh(capa).revision
    trends.link_capa(
        reason="The existing plan addresses the trend.",
        actor=lead,
        trend=trend,
        expected_revision=1,
        capa=capa,
    )
    row = fresh(trend)
    assert row.decision == "capa_linked" and row.capa_id == capa.pk
    assert fresh(capa).revision == before + 1
    assert events_of("capa.trend_linked").filter(object_id=str(capa.pk)).count() == 1


def test_linking_a_closed_or_missing_capa_is_refused(lead, lead2, trend):
    capa = make_capa(lead)
    Capa.objects.filter(pk=capa.pk).update(
        status=CapaStatus.CLOSED,
        owner=lead2,
        closed_at=timezone.now(),
        closed_by=lead,
        closure_note="Done.",
    )
    with pytest.raises(ValidationError, match="closed"):
        trends.link_capa(
            reason="The existing plan addresses the trend.",
            actor=lead,
            trend=trend,
            expected_revision=1,
            capa=capa,
        )
    with pytest.raises(ValidationError, match="No CAPA"):
        trends.link_capa(
            reason="The existing plan addresses the trend.",
            actor=lead,
            trend=trend,
            expected_revision=1,
            capa=999999,
        )
    assert fresh(trend).is_waiting


def test_no_capa_needs_a_note(lead, trend):
    with pytest.raises(ValidationError) as caught:
        trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note=" ")
    assert "note" in caught.value.message_dict
    trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note="Each corrected.")
    row = fresh(trend)
    assert row.decision == "no_capa" and row.decision_note == "Each corrected."
    assert row.capa_id is None


def decide_each_way(lead, trend, how):
    if how == "open":
        return trends.open_capa(
            reason="Follow up on the repeated incidents.",
            actor=lead,
            trend=trend,
            expected_revision=trend.revision,
            title="T",
            problem="P",
        )
    if how == "link":
        return trends.link_capa(
            reason="The existing plan addresses the trend.",
            actor=lead,
            trend=trend,
            expected_revision=trend.revision,
            capa=make_capa(lead),
        )
    return trends.record_no_capa(
        actor=lead, trend=trend, expected_revision=trend.revision, note="Each corrected."
    )


@names("first", ["open", "link", "none"])
@names("second", ["open", "link", "none"])
def test_a_decision_is_recorded_only_once(lead, trend, first, second):
    decide_each_way(lead, trend, first)
    current = fresh(trend)
    with pytest.raises(ValidationError, match="already recorded"):
        decide_each_way(lead, current, second)
    assert fresh(trend).decision == current.decision


def test_a_decision_from_an_earlier_reading_is_refused(lead, trend):
    Trend.objects.filter(pk=trend.pk).update(revision=2)
    with pytest.raises(ValidationError, match="changed after you opened it"):
        trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note="Note.")
    with pytest.raises(ValidationError, match="changed after you opened it"):
        trends.open_capa(
            reason="Follow up on the repeated incidents.",
            actor=lead,
            trend=trend,
            expected_revision=1,
            title="T",
            problem="P",
        )
    assert fresh(trend).is_waiting


@names("who", ["tech", "agent"])
def test_staff_without_the_supervisor_role_cannot_decide(request, who, trend):
    actor = request.getfixturevalue(who)
    with pytest.raises(PermissionDenied):
        trends.open_capa(
            reason="Follow up on the repeated incidents.",
            actor=actor,
            trend=trend,
            expected_revision=1,
            title="T",
            problem="P",
        )
    with pytest.raises(PermissionDenied):
        trends.record_no_capa(actor=actor, trend=trend, expected_revision=1, note="Note.")
    with pytest.raises(PermissionDenied):
        trends.link_capa(
            reason="The existing plan addresses the trend.",
            actor=actor,
            trend=trend,
            expected_revision=1,
            capa=make_capa(trend.raised_by),
        )
    assert fresh(trend).is_waiting


def test_an_admin_decides(admin, trend):
    trends.record_no_capa(actor=admin, trend=trend, expected_revision=1, note="Each corrected.")
    assert fresh(trend).decided_by == admin


# ------------------------------------------------------------------------------ database guards


def refused(statement):
    with pytest.raises(DatabaseError), transaction.atomic():
        statement()


def test_the_database_guards_a_rule(lead, rule):
    refused(lambda: TrendRule.objects.filter(pk=rule.pk).update(sources=["audit"]))
    refused(lambda: TrendRule.objects.filter(pk=rule.pk).update(grouping="area"))
    refused(lambda: TrendRule.objects.filter(pk=rule.pk).delete())
    TrendRule.objects.filter(pk=rule.pk).update(name="Allowed", threshold=4)
    assert fresh(rule).threshold == 4
    TrendRule.objects.filter(pk=rule.pk).update(
        retired_at=timezone.now(), retired_by=lead, retire_reason="Done."
    )
    refused(lambda: TrendRule.objects.filter(pk=rule.pk).update(name="Changed after retiring"))


def test_the_database_guards_a_trend(lead, trend):
    for field, value in [
        ("count", 99),
        ("rule_name", "Other"),
        ("threshold", 9),
        ("grouping", "area"),
        ("group_key", "x"),
        ("counted_from", date(2020, 1, 1)),
    ]:
        refused(lambda f=field, v=value: Trend.objects.filter(pk=trend.pk).update(**{f: v}))
    refused(lambda: Trend.objects.filter(pk=trend.pk).delete())
    trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note="Each corrected.")
    refused(lambda: Trend.objects.filter(pk=trend.pk).update(decision_note="Other"))
    refused(lambda: Trend.objects.filter(pk=trend.pk).update(decision="", decision_note=""))
    refused(lambda: Trend.objects.filter(pk=trend.pk).delete())


def test_the_database_keeps_the_counted_records(trend):
    row = TrendCount.objects.filter(trend=trend).first()
    other = Nonconformance.objects.exclude(pk=row.nonconformance_id).first()
    refused(lambda: TrendCount.objects.filter(pk=row.pk).update(nonconformance=other))
    refused(lambda: TrendCount.objects.filter(pk=row.pk).delete())
    # A record added to a trend after it was reached is refused (migration 0009's trigger),
    # whatever it is.
    with pytest.raises(DatabaseError), transaction.atomic():
        TrendCount.objects.create(
            trend=trend, rule=trend.rule, nonconformance_id=row.nonconformance_id
        )


def test_one_trend_waits_per_rule_and_group(trend):
    with pytest.raises(IntegrityError), transaction.atomic():
        Trend.objects.create(
            rule=trend.rule,
            rule_name="Again",
            grouping=trend.grouping,
            period_days=7,
            threshold=3,
            group_key=trend.group_key,
            counted_from=TODAY,
            reached_at=NOW,
            count=3,
            raised_by=trend.raised_by,
        )


# ------------------------------------------------------------------------------ pages

ROUTES = [
    ("trend-list", False, []),
    ("trend-rules", False, []),
    ("trend-detail", False, ["trend"]),
    ("trend-rule-create", True, []),
    ("trend-rule-edit", True, ["rule"]),
    ("trend-rule-retire", True, ["rule"]),
    ("trend-capa", True, ["trend"]),
    ("trend-decision", True, ["trend"]),
]


def url(name, uses, trend, rule):
    args = [{"trend": trend.pk, "rule": rule.pk}[use] for use in uses]
    return reverse(f"nonconformance:{name}", args=args)


def get(client, user, path):
    if user is not None:
        client.force_login(user)
    return client.get(path)


@names("name, form, uses", ROUTES)
def test_the_routes_by_audience(
    client, name, form, uses, trend, rule, lead, tech, agent, no_role, portal, on
):
    path = url(name, uses, trend, rule)
    sign_in = client.get(path)
    assert sign_in.status_code == 302
    assert urlsplit(sign_in.url).path == reverse("account_login")
    assert get(client, portal, path).status_code == 403
    assert get(client, no_role, path).status_code == 403
    for reader in (tech, agent):
        assert get(client, reader, path).status_code == (403 if form else 200)
    assert get(client, lead, path).status_code == 200
    LabModule.objects.filter(pk=on.pk).update(is_enabled=False)
    for user in (lead, tech, agent, no_role, portal):
        assert get(client, user, path).status_code == 404


def test_a_post_from_a_non_supervisor_is_refused(client, tech, trend, rule):
    client.force_login(tech)
    posts = {
        "trend-rule-create": {"name": "X", "grouping": "all", "period_days": 7, "threshold": 3},
        "trend-decision": {"expected_revision": 1, "decision": "no_capa", "note": "Note."},
        "trend-capa": {
            "reason": "Address the recurring problem.",
            "expected_revision": 1,
            "title": "T",
            "problem": "P",
        },
    }
    for name, data in posts.items():
        uses = {"trend-rule-create": [], "trend-decision": ["trend"], "trend-capa": ["trend"]}[name]
        assert client.post(url(name, uses, trend, rule), data).status_code == 403
    assert fresh(trend).is_waiting and TrendRule.objects.count() == 1


def test_a_supervisor_writes_a_rule_on_the_page(client, lead):
    client.force_login(lead)
    response = client.post(
        reverse("nonconformance:trend-rule-create"),
        {
            "name": "Page rule",
            "sources": ["audit", "complaint"],
            "grouping": "source",
            "period_days": 14,
            "threshold": 4,
        },
    )
    assert response.status_code == 302
    page = TrendRule.objects.get()
    assert page.sources == ["complaint", "audit"] and page.grouping == "source"


def test_a_rule_page_refuses_a_bad_period_and_keeps_the_input(client, lead):
    client.force_login(lead)
    response = client.post(
        reverse("nonconformance:trend-rule-create"),
        {"name": "Kept name", "grouping": "all", "period_days": 400, "threshold": 3},
    )
    assert response.status_code == 200 and "Kept name" in response.content.decode()
    assert not TrendRule.objects.exists()


def test_the_rule_pages_change_and_retire(client, lead, rule):
    client.force_login(lead)
    edit = client.post(
        reverse("nonconformance:trend-rule-edit", args=[rule.pk]),
        {
            "expected_revision": 1,
            "name": "Edited",
            "period_days": 7,
            "threshold": 3,
            "reason": REASON,
        },
    )
    assert edit.status_code == 302 and fresh(rule).name == "Edited"
    retire = client.post(
        reverse("nonconformance:trend-rule-retire", args=[rule.pk]),
        {"expected_revision": 2, "reason": REASON},
    )
    assert retire.status_code == 302 and fresh(rule).is_retired


def test_a_stale_decision_form_shows_the_message_and_keeps_the_note(client, lead, trend):
    Trend.objects.filter(pk=trend.pk).update(revision=2)
    client.force_login(lead)
    response = client.post(
        reverse("nonconformance:trend-decision", args=[trend.pk]),
        {"expected_revision": 1, "decision": "no_capa", "note": "My typed reason"},
    )
    page = response.content.decode()
    assert response.status_code == 200
    assert "changed after you opened it" in page and "My typed reason" in page
    assert fresh(trend).is_waiting


def test_the_decision_page_records_no_capa(client, lead, trend):
    client.force_login(lead)
    page = reverse("nonconformance:trend-decision", args=[trend.pk])
    missing = client.post(page, {"expected_revision": 1, "decision": "no_capa", "note": ""})
    assert missing.status_code == 200 and fresh(trend).is_waiting
    response = client.post(
        page, {"expected_revision": 1, "decision": "no_capa", "note": "Each corrected."}
    )
    assert response.status_code == 302 and fresh(trend).decision == "no_capa"


def test_the_decision_page_links_a_capa_by_number(client, lead, trend):
    capa = make_capa(lead)
    client.force_login(lead)
    response = client.post(
        reverse("nonconformance:trend-decision", args=[trend.pk]),
        {
            "note": "The plan covers this case.",
            "expected_revision": 1,
            "decision": "link",
            "number": capa.number,
        },
    )
    assert response.status_code == 302
    assert fresh(trend).capa_id == capa.pk
    missing = client.post(
        reverse("nonconformance:trend-decision", args=[trend.pk]),
        {
            "note": "The plan covers this case.",
            "expected_revision": 2,
            "decision": "link",
            "number": "CAPA-999999",
        },
    )
    assert missing.status_code == 200 and "No CAPA with that number" in missing.content.decode()


@names("name", ["trend-decision", "trend-capa"])
def test_a_decision_form_for_a_decided_trend_returns_to_the_trend(client, lead, trend, name):
    trends.record_no_capa(actor=lead, trend=trend, expected_revision=1, note="Each corrected.")
    client.force_login(lead)
    response = client.get(reverse(f"nonconformance:{name}", args=[trend.pk]))
    assert response.status_code == 302
    assert response["Location"] == reverse("nonconformance:trend-detail", args=[trend.pk])


def test_the_open_a_capa_form_is_prefilled_with_the_numbers_and_creates_the_capa(
    client, lead, trend
):
    client.force_login(lead)
    path = reverse("nonconformance:trend-capa", args=[trend.pk])
    page = client.get(path).content.decode()
    for record in trends.counted_records(trend):
        assert record.number in page
    assert trend.number in page
    problem = client.get(path).context["form"].initial["problem"]
    response = client.post(
        path,
        {
            "reason": "Address the recurring problem.",
            "expected_revision": 1,
            "title": "From the trend",
            "problem": problem,
            "owner": "",
        },
    )
    assert response.status_code == 302
    capa = Capa.objects.get()
    assert capa.origin == CapaOrigin.TREND and capa.title == "From the trend"
    assert fresh(trend).capa_id == capa.pk


def test_the_capa_page_shows_the_trends_panel_and_the_history_entry(client, lead, trend):
    capa = trends.open_capa(
        reason="Follow up on the repeated incidents.",
        actor=lead,
        trend=trend,
        expected_revision=1,
        title="T",
        problem="P",
    )
    client.force_login(lead)
    page = client.get(reverse("nonconformance:capa-detail", args=[capa.pk])).content.decode()
    assert "Trends" in page and trend.number in page
    assert "Trend linked" in page


def test_the_trend_list_shows_waiting_trends_by_default(client, lead, tech, rule):
    many(tech, 3, area="")
    (waiting_trend,) = count(rule, lead)
    other_rule = make_rule(lead, name="Other rule", threshold=2)
    (decided_trend,) = count(other_rule, lead)
    trends.record_no_capa(
        actor=lead, trend=decided_trend, expected_revision=1, note="Each corrected."
    )
    client.force_login(lead)
    path = reverse("nonconformance:trend-list")

    def shown(query=""):
        page = client.get(path + query).content.decode()
        return waiting_trend.number in page, decided_trend.number in page

    assert shown() == (True, False)
    assert shown("?show=decided") == (False, True)
    assert shown("?show=any") == (True, True)


def test_the_rules_page_offers_change_and_retire_only_to_supervisors(client, lead, tech, rule):
    path = reverse("nonconformance:trend-rules")
    edit = reverse("nonconformance:trend-rule-edit", args=[rule.pk])
    retire = reverse("nonconformance:trend-rule-retire", args=[rule.pk])
    client.force_login(lead)
    page = client.get(path).content.decode()
    assert edit in page and retire in page and rule.name in page
    client.force_login(tech)
    page = client.get(path).content.decode()
    assert rule.name in page and edit not in page and retire not in page


# ------------------------------------------------------------------------------ demonstration data


def test_the_demonstration_data_has_the_rules_and_three_trends(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    assert TrendRule.objects.count() == 4
    decided = Trend.objects.get(rule__name="Complaints about delivering results")
    assert decided.decision == "no_capa" and decided.decision_note
    assert decided.rule_name == "Complaints about delivering results"
    waiting_trend = Trend.objects.get(rule__name="Four or more nonconformances in two weeks")
    assert waiting_trend.is_waiting
    assert waiting_trend.rule_name == "Four or more nonconformances in two weeks"
    ticket_trend = Trend.objects.get(rule__ticket_kind="complaint")
    assert ticket_trend.count == 3 and ticket_trend.decision == "no_capa"
    assert Trend.objects.count() == 3

    snapshot = (
        TrendRule.objects.count(),
        Trend.objects.count(),
        TrendCount.objects.count(),
        AuditEvent.objects.count(),
        Notice.objects.count(),
    )
    call_command("seed_demo", verbosity=0)
    assert (
        TrendRule.objects.count(),
        Trend.objects.count(),
        TrendCount.objects.count(),
        AuditEvent.objects.count(),
        Notice.objects.count(),
    ) == snapshot


def test_the_trend_list_filters_by_rule(client, lead, tech, rule):
    many(tech, 3)
    (first,) = count(rule, lead)
    other = make_rule(lead, name="Another rule", threshold=2)
    (second,) = count(other, lead)
    TrendRule.objects.filter(pk=other.pk).update(
        retired_at=timezone.now(), retired_by=lead, retire_reason="Done."
    )
    client.force_login(lead)
    path = reverse("nonconformance:trend-list")

    def shown(query):
        page = client.get(path + query).content.decode()
        return first.number in page, second.number in page

    assert shown("?show=any") == (True, True)
    assert shown(f"?show=any&rule={rule.pk}") == (True, False)
    assert shown(f"?show=any&rule={other.pk}") == (False, True)  # a retired rule is offered too
    assert shown("?show=any&rule=999999") == (False, False)  # an unknown rule shows no rows
