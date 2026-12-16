"""History of quality indicator definitions, entered figures and review decisions."""

from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.formats import date_format

from accounts.models import User
from core import history
from core.models import AuditEvent
from nonconformance import indicators
from nonconformance.indicator_models import Direction, Measure
from nonconformance.indicator_periods import shift, this_month
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


@pytest.fixture
def indicator(module_on, lead):
    return indicators.create_indicator(
        actor=lead,
        name="Service checks",
        definition="Amount recorded by the service check register.",
        owner=lead,
        starts_on=shift(this_month(), -2),
        review_months=2,
        measure=Measure.MANUAL,
        direction=Direction.MINIMUM,
        target=Decimal("0.1001"),
        unit="checks",
    )


def _record_value(indicator, actor, **changes):
    indicator.refresh_from_db()
    values = {
        "value": Decimal("125000000.1001"),
        "note": "Initial total from the separate register.",
        **changes,
    }
    return indicators.record_value(
        actor=actor,
        indicator=indicator,
        expected_revision=indicator.revision,
        month=shift(indicator.starts_on, 1),
        **values,
    )


def _record_review(indicator, actor, **changes):
    indicator.refresh_from_db()
    values = {"action": "No action decided.", **changes}
    return indicators.record_review(
        actor=actor,
        indicator=indicator,
        expected_revision=indicator.revision,
        period_start=indicator.starts_on,
        **values,
    )


def _url(page, family, record):
    return reverse(f"record_history:{page}", args=(family, record.pk))


def _revision_actions(report):
    assert not report.incomplete
    assert [r.number for r in report.revisions] == list(range(1, len(report.entries) + 1))
    return [(r.action, r.actor, r.reason) for r in report.entries]


def test_definition_and_retirement_keep_attributed_revisions(indicator, lead, admin):
    edit_reason = "The team clarified who maintains the register."
    retire_reason = "The service check ended."
    changed = indicators.update_indicator(
        actor=admin,
        indicator=indicator,
        expected_revision=indicator.revision,
        name="Routine service checks",
        definition="Amount confirmed by the operations team.",
        owner=admin,
        reason=edit_reason,
    )
    retired = indicators.retire_indicator(
        actor=lead, indicator=changed, expected_revision=changed.revision, reason=retire_reason
    )

    report = history.read_history(admin, "indicator", retired.pk)
    assert report.url == reverse("nonconformance:indicator-detail", args=(indicator.pk,))
    assert _revision_actions(report) == [
        ("Created", lead.username, ""),
        ("Changed", admin.username, edit_reason),
        ("Retired", lead.username, retire_reason),
    ]
    changes = {item.field: (item.before, item.after) for item in report.compare(1, 3)}
    assert changes["Name"] == ("Service checks", changed.name)
    assert changes["Definition"] == (indicator.definition, changed.definition)
    assert changes["Owner ID"] == (str(lead.pk), str(admin.pk))
    assert changes["Target"] == ("0.1001", "0.1001")
    assert changes["Retired at"] == ("", retired.retired_at.isoformat())


def test_manual_and_review_corrections_keep_exact_values_notes_and_decisions(
    indicator, lead, admin
):
    first = _record_value(indicator, lead)
    review = _record_review(indicator, lead)
    with pytest.raises(ValidationError):
        _record_value(indicator, admin, value=Decimal("0.0002"))
    with pytest.raises(ValidationError):
        _record_review(indicator, admin, action="Check next month's register.")
    reason = "The register entry was transcribed incorrectly."
    corrected = _record_value(
        indicator, admin, value=Decimal("125000000.1002"), note="Verified total.", reason=reason
    )
    review_reason = "The review had agreed a follow-up."
    corrected_review = _record_review(
        indicator, admin, action="Check next month's register.", reason=review_reason
    )
    assert first.pk == corrected.pk and review.pk == corrected_review.pk

    url = reverse(
        "nonconformance:indicator-detail",
        args=(indicator.pk,),
        query={"period": indicator.starts_on.strftime("%Y-%m")},
    )
    values = history.read_history(lead, "indicator_value", first.pk)
    decisions = history.read_history(lead, "indicator_review", review.pk)
    assert values.url == decisions.url == url
    assert _revision_actions(values) == [
        ("Recorded", lead.username, ""),
        ("Corrected", admin.username, reason),
    ]
    assert _revision_actions(decisions) == [
        ("Recorded", lead.username, ""),
        ("Corrected", admin.username, review_reason),
    ]
    assert history.Change("Value", "125000000.1001", "125000000.1002") in values.compare(1, 2)
    assert history.Change("Note", first.note, corrected.note) in values.compare(1, 2)
    assert history.Change("Action decided", review.action, corrected_review.action) in (
        decisions.compare(1, 2)
    )
    assert len(history.read_history(lead, "indicator", indicator.pk).entries) == 1


@pytest.mark.parametrize("route", ["print", "csv"])
@pytest.mark.parametrize("family", ["indicator_value", "indicator_review"])
def test_history_exports_keep_english_months_when_the_page_is_french(
    client, indicator, lead, route, family
):
    entered = "Vérifié par le service."
    if family == "indicator_value":
        record = _record_value(indicator, lead, note=entered)
        month = record.month
    else:
        record = _record_review(indicator, lead, action=entered)
        month = record.period_start
    with translation.override("en"):
        english = date_format(month, "F Y")
    with translation.override("fr"):
        french = date_format(month, "F Y")

    client.force_login(lead)
    assert client.post(reverse("account-language"), {"language": "fr"}).status_code == 302
    assert french in client.get(_url("detail", family, record)).text

    response = client.post(_url(route, family, record))
    assert response.status_code == 200
    body = b"".join(response.streaming_content).decode("utf-8-sig")
    assert english in body
    assert french not in body
    assert entered in body
    assert response["Content-Language"] == "en"


def test_current_scope_applies_to_all_indicators_and_children(
    client, indicator, lead, admin, tech, portal, module_on
):
    value = _record_value(indicator, lead)
    review = _record_review(indicator, lead)
    records = (("indicator", indicator), ("indicator_value", value), ("indicator_review", review))
    RegionPolicy.objects.create(is_enabled=True)
    grant = RegionGrant.objects.create(user=admin, granted_by=admin)
    client.force_login(admin)
    for family, record in records:
        assert history.read_history(admin, family, record.pk).revisions
        for actor in (lead, tech, portal):
            with pytest.raises(PermissionDenied):
                history.read_history(actor, family, record.pk)
    assert client.post(_url("csv", "indicator_review", review)).status_code == 200

    grant.revoked_at = timezone.now()
    grant.revoked_by = admin
    grant.save(update_fields=["revoked_at", "revoked_by"])
    for family, record in records:
        with pytest.raises(PermissionDenied):
            history.read_history(admin, family, record.pk)
        assert client.get(_url("detail", family, record)).status_code == 403
        assert client.post(_url("csv", family, record)).status_code == 403
        assert client.post(_url("print", family, record)).status_code == 403
    assert AuditEvent.objects.filter(action="record_history.exported").count() == 1

    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    for family, record in records:
        with pytest.raises(Http404):
            history.read_history(admin, family, record.pk)
        assert client.get(_url("detail", family, record)).status_code == 404


def test_role_loss_overrides_a_stale_account(indicator, lead, admin):
    value = _record_value(indicator, lead)
    stale = User.objects.prefetch_related("groups").get(pk=admin.pk)
    assert history.read_history(stale, "indicator_value", value.pk).revisions
    admin.groups.clear()
    with pytest.raises(PermissionDenied):
        history.read_history(stale, "indicator_value", value.pk)


def test_computed_readings_are_absent_from_audit_and_history(lead, module_on):
    indicator = indicators.create_indicator(
        actor=lead,
        name="Tickets opened",
        definition="Review the number of new service tickets.",
        owner=lead,
        starts_on=shift(this_month(), -1),
        review_months=1,
        measure=Measure.TICKETS,
        direction=Direction.MAXIMUM,
        target=Decimal("15"),
    )
    review = _record_review(indicator, lead)
    event = AuditEvent.objects.get(action="indicator_review.recorded")
    assert set(event.after) <= {
        "id",
        "indicator",
        "period_start",
        "period_end",
        "action",
        "recorded_by",
        "recorded_at",
        "revision",
    }
    report = history.read_history(lead, "indicator_review", review.pk)
    assert {item.field for item in report.current} == {
        "Indicator ID",
        "First month",
        "Last month",
        "Action decided",
        "Recorded by ID",
        "Recorded at",
    }
