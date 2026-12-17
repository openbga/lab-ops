"""The two due dates follow current assignments and disappear independently."""

from datetime import timedelta

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from due import sources
from due.models import ReminderPolicy
from due.reminders import TOPIC, notice_reminders
from due.tests.links import assert_work_link
from equipment import services
from equipment.models import Kind
from jobs import outbox
from jobs.models import Notice, NotSentReason
from region_access.models import RegionPolicy
from teams.models import Team, TeamMembership


def work(actor, *, overdue=False, **scope):
    return {
        row["kind"]: (row["number"], row["deadline"])
        for row in sources.items(sources.scope_for(actor, **scope), overdue=overdue)
        if row["kind"].startswith("equipment-")
    }


def edit(manager, asset, **kw):
    fields = {
        "tag": asset.tag,
        "name": asset.name,
        "custodian": asset.custodian,
        "calibration_due_on": asset.calibration_due_on,
        "maintenance_due_on": asset.maintenance_due_on,
    }
    return services.edit(
        actor=manager,
        asset=asset,
        expected_revision=asset.revision,
        reason="Review dispatch office coverage.",
        **(fields | kw),
    )


def test_independent_dates_and_current_custodians(client, manager, custodian, asset, make_user):
    other = make_user("second_custodian", "technical")
    assert not work(custodian)
    today = timezone.localdate()
    yesterday = today - timedelta(days=1)
    item = edit(manager, asset, calibration_due_on=today, maintenance_due_on=yesterday)
    team = Team.objects.create(slug="office", name="Office")
    TeamMembership.objects.create(team=team, user=custodian)
    expected = {
        "equipment-maintenance": (item.number, yesterday),
        "equipment-calibration": (item.number, today),
    }
    assert work(custodian) == expected
    assert work(manager, team=team) == work(manager, supervising=True) == expected
    assert work(custodian, overdue=True) == {"equipment-maintenance": (item.number, yesterday)}
    assert not work(other) and not work(manager)
    client.force_login(custodian)
    response = client.get(reverse("due:work"), {"kind": "equipment-calibration"})
    link = reverse("equipment:detail", args=[item.pk])
    assert_work_link(response, link, item.number)
    services.record(
        actor=custodian,
        asset=item,
        expected_revision=item.revision,
        kind=Kind.MAINTENANCE,
        occurred_on=today,
        note="Dispatch visit report EX-50.",
    )
    assert not work(custodian, overdue=True)
    item.refresh_from_db()
    item = edit(manager, item, custodian=other)
    assert not work(custodian) and not work(manager, team=team)
    assert work(other) == {"equipment-calibration": (item.number, today)}
    RegionPolicy.objects.create(is_enabled=True)
    assert not work(manager, supervising=True)
    assert work(other)


@pytest.mark.parametrize("change", ["retire", "reassign", "reschedule", "disable"])
@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
def test_delivery_rechecks_current_record(change, equipment_enabled, manager, custodian, asset):
    today = timezone.localdate()
    item = edit(manager, asset, maintenance_due_on=today)
    ReminderPolicy.objects.create(ahead_days=2, repeat_days=1)
    assert notice_reminders()["notices"] == 1
    assert notice_reminders()["notices"] == 0
    notice = Notice.objects.get(topic=TOPIC, recipient=custodian)
    if change == "retire":
        services.retire(
            actor=manager, asset=item, expected_revision=item.revision, reason="Replaced."
        )
        assert not work(manager, supervising=True)
    elif change == "reassign":
        edit(manager, item, custodian=manager)
    elif change == "reschedule":
        edit(manager, item, maintenance_due_on=today + timedelta(days=10))
    else:
        equipment_enabled.is_enabled = False
        equipment_enabled.save()
    assert outbox.attempt(notice.pk) == "not_sent"
    notice.refresh_from_db()
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
