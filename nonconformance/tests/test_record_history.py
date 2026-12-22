"""History across a quality record's children, decisions and related records."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from core import preferences
from core.audit import record_event
from core.history import read_history
from core.models import AuditEvent, LabModule, RecordRevision, UserPreference
from locations.timezones import display_time
from nonconformance import capa_services, recurrence, services
from nonconformance.models import CapaSettings, CorrectiveAction, PossibleRecurrence
from nonconformance.tests import test_capa_evidence as evidence
from nonconformance.tests import test_capa_services as work
from nonconformance.tests import test_recurrence as watch
from nonconformance.tests.conftest import PASSWORD
from nonconformance.tests.test_capa_pages import hidden_fields
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper

pytestmark = pytest.mark.django_db


def test_missing_action_reason_rolls_back_and_event_is_mandatory(ctx, monkeypatch):
    nc = work.make_nc(ctx)
    values = dict(
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        description="Check the shipping log.",
        assignee=ctx.tech,
        due_on=timezone.localdate(),
    )
    before = AuditEvent.objects.count()
    with pytest.raises(ValidationError, match="reason"):
        services.add_action(**values)
    monkeypatch.setattr(services, "record_event", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="change event"):
        services.add_action(**values, reason="Check for other missed shipments.")
    nc.refresh_from_db()
    assert nc.revision == 1 and not CorrectiveAction.objects.exists()
    assert AuditEvent.objects.count() == before
    assert len(read_history(ctx.agent, "nc", nc.pk).entries) == 1


def test_history_follows_current_access_to_a_linked_ticket(ctx, restricted_ticket):
    nc = work.make_nc(ctx)
    reason = "The quality team filed a separate request."
    services.link_ticket(
        actor=ctx.lead,
        nc=nc,
        expected_revision=nc.revision,
        request=restricted_ticket,
        reason=reason,
    )
    own = read_history(ctx.lead, "nc", nc.pk)
    assert own.entries[-1].reason == reason
    assert any(item.field.startswith("Ticket link ") for item in own.compare(1, 2))
    limited = read_history(ctx.tech, "nc", nc.pk)
    assert reason not in str(limited) and "Ticket link " not in str(limited)
    assert limited.boundary != own.boundary
    with pytest.raises(PermissionDenied):
        read_history(ctx.portal, "nc", nc.pk)
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(Http404):
        read_history(ctx.lead, "nc", nc.pk)


def test_shared_links_and_automatic_marks_and_decisions_record_both_sides(ctx):
    watch.watched(ctx)
    nc = watch.raise_nc(ctx.agent)
    mark = PossibleRecurrence.objects.get(nonconformance=nc)
    capa = read_history(ctx.agent, "capa", ctx.capa.pk, kinds=["capa_closing"])
    assert capa.signed_boundary.intact
    assert len(capa.since) == 1 and "watch" in capa.since[0].reason
    assert any("Possible recurrence" in item.field for item in capa.since[0].changes)
    note = "Checked both shifts. The same step was missed."
    recurrence.decide(
        actor=ctx.agent,
        mark=mark,
        expected_revision=mark.revision,
        decision="recurrence",
        note=note,
    )
    for family, pk in [("capa", ctx.capa.pk), ("nc", nc.pk)]:
        last = read_history(ctx.agent, family, pk).entries[-1]
        assert last.reason == note and any(c.after == note for c in last.changes)


def test_approval_history_includes_action_evidence_without_uploaded_content(ctx):
    evidence.opened(ctx)
    [upload] = evidence.add_files(ctx)
    work.finish(ctx)
    work.verify(ctx)
    report = read_history(ctx.agent, "capa", ctx.capa.pk, kinds=["capa_plan"])
    assert report.signed_boundary.intact and len(report.since) == 3
    assert {s.kind for s in report.signatures} == {"capa_plan", "capa_verification"}
    assert upload.sha256 in str(report.since[0].changes)
    assert any(change.field.endswith(" · Scan status at upload") for change in report.current)
    stored = list(
        RecordRevision.objects.filter(family="capa", record_id=ctx.capa.pk).values("delta")
    )
    assert upload.original_name not in str(stored)
    assert upload.description not in str(stored)


def test_stale_history_refuses_an_otherwise_current_signature(client, ctx):
    work.to_plan_approval(ctx)
    client.force_login(ctx.lead)
    url = reverse("nonconformance:capa-approve", args=[ctx.capa.pk])
    shown = client.get(url)
    assert "Changes since the last signature" in shown.text
    assert f"tech (#{ctx.tech.pk})" in shown.text
    assert f"Action {ctx.action.pk} · Owner ID" not in shown.text
    data = {
        **hidden_fields(shown),
        "confirm_username": ctx.lead.username,
        "confirm_password": PASSWORD,
        "reason": "The plan covers the affected sites.",
        "history_boundary": "wrong",
    }
    response = client.post(url, data)
    assert response.status_code == 200
    assert "Review it before signing" in response.text
    assert not ctx.capa.plan_approvals.exists()
    assert response.context["form"]["reason"].value() == data["reason"]


def test_lists_need_a_reason_after_the_first_save(ctx):
    settings = capa_services.save_settings(
        actor=ctx.lead, expected_revision=1, risk_levels="Low", root_cause_methods="Review"
    )
    changes = dict(
        actor=ctx.lead,
        expected_revision=settings.revision,
        risk_levels="Low\nHigh",
        root_cause_methods="Review",
    )
    with pytest.raises(ValidationError, match="reason"):
        capa_services.save_settings(**changes)
    reason = "Add the higher risk category."
    capa_services.save_settings(**changes, reason=reason)
    history = read_history(ctx.tech, "capa-settings", settings.pk)
    assert history.entries[-1].reason == reason
    assert any(
        value.before == "Low" and value.after == "Low\nHigh" for value in history.compare(1, 2)
    )


def test_older_settings_require_a_reason_and_keep_only_known_fields(client, ctx):
    # Earlier data may lack the time and account of the first save.
    settings = CapaSettings.objects.create(pk=1, revision=7, risk_levels=["Low", "High"])
    record_event(
        actor=ctx.lead,
        action="capa.settings_changed",
        obj=settings,
        before={"risk_levels": ["Low"], "unrelated": "Private draft"},
        after={"risk_levels": settings.risk_levels},
        reason="Add high risk.",
    )
    client.force_login(ctx.lead)
    page = client.get(reverse("nonconformance:capa-settings"))
    assert page.context["form"].fields["reason"].required
    assert reverse("record_history:detail", args=("capa-settings", 1)) in page.text
    changes = dict(
        actor=ctx.lead,
        expected_revision=7,
        risk_levels="Low\nMedium\nHigh",
        root_cause_methods="",
    )
    with pytest.raises(ValidationError, match="reason"):
        capa_services.save_settings(**changes)
    capa_services.save_settings(**changes, reason="Add medium risk.")
    report = read_history(ctx.agent, "capa-settings", 1)
    old, current = report.entries
    assert report.incomplete and old.partial and old.number is None
    assert old.reason == "Add high risk." and "Private draft" not in str(report)
    assert old.changes[0].before == "Low" and old.changes[0].after == "Low\nHigh"
    assert current.number == 1 and current.changes[0].before == old.changes[0].after


def test_history_shows_action_people_and_times_without_changing_the_record(
    client, ctx, regional_network
):
    nc = work.make_nc(ctx)
    note = "2026-12-18T08:14:50.449861+00:00"
    action = services.add_action(
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        description=note,
        assignee=ctx.tech,
        due_on=timezone.localdate(),
        reason="Check the shipping log.",
    )
    original = read_history(ctx.lead, "nc", nc.pk)
    ctx.tech.first_name = "Pat <Bench>"
    ctx.tech.save(update_fields=["first_name"])
    zone = "Asia/Tokyo"
    UserPreference.objects.create(user=ctx.lead, key=preferences.TIME_ZONE_KEY, value=zone)
    client.force_login(ctx.lead)
    url = reverse("record_history:detail", args=["nc", nc.pk])
    page = client.get(url, {"earlier": 1, "later": 2})
    # The same values appear in the comparison, current fields and timeline.
    assert page.text.count(f"Pat &lt;Bench&gt; (#{ctx.tech.pk})") == 3
    assert f"Action {action.pk} · Assignee ID" not in page.text
    assert page.text.count(display_time(action.created_at, zone, "Y-m-d H:i:s.u T")) >= 3
    assert page.text.count(note) == 3
    assert "Not recorded" in page.text and "–" in page.text and ">Blank<" not in page.text
    assert page.context["history"] == original
    for route in ("csv", "print"):
        response = client.post(reverse(f"record_history:{route}", args=["nc", nc.pk]))
        copy = b"".join(response.streaming_content).decode()
        assert f"Action {action.pk} · Assignee ID" in copy
        assert action.created_at.isoformat() in copy
        assert "Pat &lt;Bench&gt;" not in copy and "Pat <Bench>" not in copy
