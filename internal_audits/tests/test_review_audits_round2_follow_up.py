"""Withdrawn findings keep their links through a module switch and reporting."""

import pytest
from django.urls import reverse

from core.models import LabModule
from core.modules import set_enabled
from internal_audits import services
from internal_audits.models import FindingLink
from internal_audits.tests.conftest import fresh, go, prepare_and_sign
from internal_audits.tests.test_pages import form_inputs, main, record, url

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("removed", ["nc", "capa"])
def test_manager_removes_one_of_two_links_from_a_reported_withdrawn_finding(
    client, make_audit, manager, sup, admin, removed
):
    services.save_settings(
        actor=sup, expected_revision=0, action_classes="", other_classes="Observation"
    )
    audit = make_audit()
    go(
        services.state_independence,
        sup,
        audit,
        reason="The work selected is outside my responsibilities.",
    )
    go(services.start, sup, audit, reason="The audit team is ready to begin.")
    finding = record(audit, sup)
    nc = go(
        services.open_nonconformance,
        sup,
        audit,
        finding=finding,
        title="Tube label",
        description="Intake label unclear.",
        severity="minor",
        reason="Investigate the finding.",
    )
    capa = go(
        services.open_capa,
        sup,
        audit,
        finding=finding,
        title="Label check",
        problem="Check readability at intake.",
        reason="Plan corrective action.",
    )
    records = {"nc": nc, "capa": capa}
    targets = {
        "nc": reverse("nonconformance:detail", args=[nc.pk]),
        "capa": reverse("nonconformance:capa-detail", args=[capa.pk]),
    }
    links = {
        "nc": FindingLink.objects.get(finding=finding, nonconformance=nc),
        "capa": FindingLink.objects.get(finding=finding, capa=capa),
    }
    remove = {
        kind: url("finding-unlink", audit.pk, finding.pk, link.pk) for kind, link in links.items()
    }
    detail = url("detail", audit.pk)
    client.force_login(manager)
    original = form_inputs(client.get(remove[removed]))
    go(services.withdraw_finding, sup, audit, finding=finding, reason="Duplicate entry.")
    prepare_and_sign(sup, audit, summary="Receiving reviewed.")

    for enabled in (False, True):
        module = LabModule.objects.get(key="nonconformance")
        set_enabled(
            actor=admin,
            key=module.key,
            enabled=enabled,
            expected_revision=module.revision,
            reason="Review the module setting.",
        )
        page = main(client.get(detail))
        for kind, target in targets.items():
            assert records[kind].number in page
            assert (f'href="{target}"' in page) == enabled
            assert (f'href="{remove[kind]}"' in page) == enabled
        assert url("finding-link", audit.pk, finding.pk) not in page
        assert url("finding-nc", audit.pk, finding.pk) not in page
        assert url("finding-capa", audit.pk, finding.pk) not in page

    reason = "Remove the association to the duplicate finding."
    stale = client.post(remove[removed], {**original, "reason": reason})
    assert stale.status_code == 200
    assert stale.context["form"]["reason"].value() == reason
    assert fresh(links[removed]).removed_at is None
    current = form_inputs(client.get(remove[removed]))
    assert client.post(remove[removed], {**current, "reason": reason}).status_code == 302
    assert fresh(links[removed]).removal_reason == reason
    assert fresh(links[removed]).removed_by_id == manager.pk
    page = main(client.get(detail))
    assert reason in page
    for kind, target in targets.items():
        assert records[kind].number in page
        assert (f'href="{target}"' in page) == (kind != removed)
        assert (f'href="{remove[kind]}"' in page) == (kind != removed)
        reciprocal = main(client.get(target))
        assert (f'#finding-{finding.number}"' in reciprocal) == (kind != removed)

    go(services.acknowledge, manager, audit, reason="I have reviewed the approved report.")
    assert fresh(audit).is_closed
    for address in remove.values():
        assert address not in main(client.get(detail))
