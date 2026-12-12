"""A form whose record leaves the reader's reach between the page's reading and the service's
lock (the service answers 404) is drawn again with the message, as the audit's own form: the
audit named above it, its breadcrumbs and Cancel back to the audit, never to another module's
address."""

from django.http import Http404
from django.urls import reverse

from internal_audits import services
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_examined import add
from internal_audits.tests.test_pages import main


def test_a_remove_form_whose_record_left_reach_is_drawn_as_the_audit_s_form(
    client, running, aud, monkeypatch, make_ticket
):
    row = add(aud, running, "ticket", make_ticket(subject="Kept out").number)

    def gone(**kwargs):
        raise Http404("No such record examined.")

    monkeypatch.setattr(services, "remove_examined", gone)
    client.force_login(aud)
    response = client.post(
        reverse("internal_audits:examined-remove", args=[running.pk, row.pk]),
        {"expected_revision": fresh(running).revision, "reason": "Typed reason."},
    )
    assert response.status_code == 200
    body = main(response)
    audit_url = reverse("internal_audits:detail", args=[running.pk])
    assert services.EXAMINED_GONE in body.replace("&#x27;", "'")
    assert running.number in body
    assert f'href="{audit_url}' in response.content.decode()
    assert "/nonconformance/" not in body
    # Nothing of the record is drawn again.
    assert "Kept out" not in response.content.decode()


def test_a_finding_link_form_whose_link_left_reach_is_drawn_as_the_audit_s_form(
    client, running, aud, sup, monkeypatch
):
    from internal_audits.tests.conftest import go
    from nonconformance import services as nc_services
    from nonconformance.models import Nonconformance, Severity

    services.save_settings(
        actor=sup, expected_revision=0, action_classes="Major nonconformity", other_classes=""
    )
    finding = go(
        services.record_finding,
        aud,
        running,
        statement="Two tubes unlabelled.",
        finding_class="Major nonconformity",
        requirement="SOP-TEST-001 4.2",
        evidence="Tubes T-1 and T-2.",
        respond_by=services.laboratory_today(),
        reason="Document the inspection evidence.",
    )
    nc = nc_services.raise_nonconformance(
        actor=sup,
        title="Synthetic gone-path record",
        description="Synthetic.",
        source=Nonconformance._meta.get_field("source").choices[0][0],
        severity=Severity.MINOR,
    )
    link = go(
        services.link_record,
        sup,
        running,
        finding=finding,
        number=nc.number,
        reason="Track follow-up work.",
    )

    def gone(**kwargs):
        raise Http404("No such link.")

    monkeypatch.setattr(services, "unlink_record", gone)
    client.force_login(sup)
    response = client.post(
        reverse("internal_audits:finding-unlink", args=[running.pk, finding.pk, link.pk]),
        {"expected_revision": fresh(running).revision, "reason": "Typed reason."},
    )
    assert response.status_code == 200
    page = response.content.decode()
    assert f'href="{reverse("internal_audits:detail", args=[running.pk])}' in page
    assert "/nonconformance/" + str(running.pk) + "/" not in main(response)
    assert "Typed reason." in main(response)
