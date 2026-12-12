"""The notice number supplements a staff attestation. The closing keeps the number as signed."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from client_notices.selectors import today
from client_notices.services import withdraw
from client_notices.tests.factories import post_notice
from core.history import read_history
from core.models import AuditEvent, SignOff
from core.modules import ModuleOff
from nonconformance import services
from nonconformance.models import Nonconformance
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper
from nonconformance.tests.test_capa_services import no_capa, ready_nc

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def no_email(settings):
    settings.EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"


@pytest.fixture
def posted(lead, portal):
    return post_notice(
        lead, client=portal.client, title="Office reception", body="Doors open at nine."
    )


@pytest.fixture
def nc(module_on, lead, agent):
    return services.raise_nonconformance(
        actor=lead,
        title="Office hours",
        description="The posted hours were out of date.",
        source="internal",
        severity="minor",
        owner=agent,
    )


def impact(nc, lead, **kwargs):
    return {
        "expected_revision": nc.revision,
        "impact": "not_applicable",
        "impact_assessment": "Reviewed the office schedule.",
        "client_notice": "told",
        "client_told_on": today(),
        "client_told_how": "Confirmed by phone.",
        "client_told_by": lead,
        "reason": "Record the contact.",
        **kwargs,
    }


def test_link_uses_record_scope_revision_and_existing_attestation(
    nc, posted, lead, agent, tech, module_on
):
    args = impact(nc, lead, notice_evidence=posted.number)
    for actor in (agent, tech):
        with pytest.raises(PermissionDenied):
            services.record_impact(actor=actor, nc=nc, **args)
    for field, value in [
        ("client_notice", "not_needed"),
        ("client_told_how", ""),
        ("client_told_by", None),
        ("client_told_on", None),
        ("client_told_on", today() - timedelta(days=1)),
        ("notice_evidence", "CN-99x"),
        ("notice_evidence", "CN-9999999999999999999"),
        ("reason", ""),
    ]:
        with pytest.raises(ValidationError):
            services.record_impact(actor=lead, nc=nc, **{**args, field: value})
    with pytest.raises(IntegrityError), transaction.atomic():
        Nonconformance.objects.filter(pk=nc.pk).update(notice_evidence=posted)
    assert Nonconformance.objects.get(pk=nc.pk).revision == nc.revision
    saved = services.record_impact(actor=lead, nc=nc, **args)
    assert saved.notice_evidence == posted
    with pytest.raises(ValidationError, match="changed after"):
        services.record_impact(actor=lead, nc=nc, **args)
    module_on.is_enabled = False
    module_on.save()
    with pytest.raises(ModuleOff):
        services.record_impact(actor=lead, nc=nc, **impact(saved, lead, notice_evidence=""))


def test_historical_link_survives_withdrawal_and_owner_edits(client, posted, nc, lead, agent):
    url = reverse("nonconformance:impact", args=[nc.pk])
    detail = reverse("nonconformance:detail", args=[nc.pk])
    notice_url = reverse("client_notices:detail", args=[posted.pk])
    data = impact(nc, lead, client_told_by=lead.pk, notice_evidence=posted.number)
    client.force_login(lead)
    assert "notice_evidence" in client.get(url).context["form"].fields
    assert client.post(url, data).status_code == 302
    nc.refresh_from_db()
    event = AuditEvent.objects.get(action="nonconformance.impact_recorded")
    assert event.actor == lead and event.before["notice_evidence"] is None
    assert event.after["notice_evidence"] == posted.pk
    assert event.reason == data["reason"]
    withdraw(lead, posted, reason="New hours agreed.")
    page = client.get(detail).text
    assert notice_url in page and "(withdrawn)" in page
    client.force_login(agent)
    page = client.get(detail).text
    assert posted.number in page and notice_url not in page
    assert posted.title not in page and posted.body not in page
    assert "notice_evidence" not in client.get(url).context["form"].fields
    data.update(expected_revision=nc.revision, impact_assessment="Reviewed both schedules.")
    refused = client.post(url, {**data, "notice_evidence": ""})
    assert refused.context["form"].non_field_errors()
    data.pop("notice_evidence")
    assert client.post(url, data).status_code == 302
    nc.refresh_from_db()
    assert nc.notice_evidence == posted
    data.update(expected_revision=nc.revision, notice_evidence="", reason="Wrong reference.")
    client.force_login(lead)
    assert client.post(url, data).status_code == 302
    report = read_history(agent, "nc", nc.pk)
    assert not report.incomplete
    assert report.entries[-1].reason == data["reason"]
    assert any(change.before == posted.number for change in report.entries[-1].changes)
    assert posted.body not in str(report)
    nc.refresh_from_db()
    assert nc.notice_evidence is None
    with pytest.raises(ValidationError, match="withdrawn"):
        services.record_impact(actor=lead, nc=nc, **impact(nc, lead, notice_evidence=posted.number))


def test_only_already_issued_notices_including_expired(nc, lead, portal):
    later = post_notice(lead, client=portal.client, starts_on=today() + timedelta(days=1))
    with pytest.raises(ValidationError, match="in effect"):
        services.record_impact(actor=lead, nc=nc, **impact(nc, lead, notice_evidence=later.number))
    then = timezone.now() - timedelta(days=3)
    expired = post_notice(lead, client=portal.client, happened_at=then, ends_on=today(then))
    nc = services.record_impact(
        actor=lead,
        nc=nc,
        **impact(nc, lead, notice_evidence=str(expired.pk), client_told_on=today(then)),
    )
    assert nc.notice_evidence == expired


def test_closing_signs_number_without_notice_content_and_keeps_it_after_reopening(
    client, ctx, posted
):
    nc = ready_nc(ctx)
    no_capa(ctx, nc)
    nc.refresh_from_db()
    assert "notice_evidence" not in services.closing_facts(nc)["impact"]
    nc = services.record_impact(
        actor=ctx.lead, nc=nc, **impact(nc, ctx.lead, notice_evidence=posted.number)
    )
    assert services.closing_facts(nc)["impact"]["notice_evidence"] == posted.number
    client.force_login(ctx.lead2)
    assert posted.number in client.get(reverse("nonconformance:close", args=[nc.pk])).text
    nc = services.close(
        actor=ctx.lead2, nc=nc, expected_revision=nc.revision, note="Review complete."
    )
    signed = SignOff.objects.get(pk=nc.closings.get().sign_off_id)
    assert posted.number in signed.content and posted.body not in signed.content
    assert ctx.portal.username not in signed.content
    with pytest.raises(ValidationError, match="closed"):
        services.record_impact(actor=ctx.lead, nc=nc, **impact(nc, ctx.lead, notice_evidence=""))
    nc = services.reopen(
        actor=ctx.lead, nc=nc, expected_revision=nc.revision, reason="Correct the reference."
    )
    services.record_impact(actor=ctx.lead, nc=nc, **impact(nc, ctx.lead, notice_evidence=""))
    report = read_history(ctx.agent, "nc", nc.pk, kinds=["nc_closing"])
    assert report.signed_boundary.intact
    assert any(change.before == posted.number for change in report.since[-1].changes)


def test_reverse_migration_cannot_drop_evidence(nc, lead, posted):
    services.record_impact(actor=lead, nc=nc, **impact(nc, lead, notice_evidence=posted.number))
    with pytest.raises(IrreversibleError, match="links a client notice"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate([("nonconformance", "0015_performing_laboratory")])
    nc.refresh_from_db()
    assert nc.notice_evidence == posted
