"""Smoke of the audit programme: write, add items, approve, plan an audit from an item, and draw
every page. Synthetic data only."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from internal_audits import coverage, programme_services, services
from internal_audits.models import Programme, ProgrammeStatus
from internal_audits.tests.conftest import PASSWORD, fresh, today


def _sign_digest(client, url):
    page = client.get(url)
    assert page.status_code == 200, page.status_code
    return page.context["form"].initial["shown_digest"], page.context["form"].initial[
        "expected_revision"
    ]


@pytest.mark.django_db
def test_programme_flow(client, modules_on, sup, aud, tech, plan_args):
    start = today().replace(day=1)
    programme = programme_services.create_programme(
        actor=aud,
        title="Programme 2027",
        period_from=start,
        period_to=start + timedelta(days=364),
        approach="Horizontal and vertical audits; the quality manager reports to the director.",
    )
    assert programme.number.startswith("PRG-")
    item = programme_services.add_item(
        actor=aud,
        programme=programme,
        expected_revision=fresh(programme).revision,
        area="Receiving",
        processes="Receipt",
        requirements="SOP-TEST-001",
        audits_due=2,
        factors=["importance", "complaints"],
        reason="High volume and two complaints last year.",
    )
    # Not approved: an audit cannot be planned from it.
    with pytest.raises(ValidationError):
        services.create_audit(actor=sup, **{**plan_args, "lead": sup, "items": [item]})
    client.force_login(sup)
    url = reverse("internal_audits:programme-approve", args=[programme.pk])
    digest, revision = _sign_digest(client, url)
    response = client.post(
        url,
        {
            "expected_revision": revision,
            "shown_digest": digest,
            "signing_policy_revision": 0,
            "confirm_username": sup.username,
            "confirm_password": PASSWORD,
        },
    )
    assert response.status_code == 302, response.content[:2000]
    programme = fresh(programme)
    assert programme.status == ProgrammeStatus.APPROVED and programme.approved_revision == 1
    assert fresh(item).approved_in == 1
    audit = services.create_audit(actor=sup, **{**plan_args, "lead": sup, "items": [item]})
    assert list(services.live_coverage(audit).values_list("item_id", flat=True)) == [item.pk]
    rows = coverage.programme_coverage(programme, today(), services.Audit.objects.all())
    assert rows[0].windows[0].audits == [audit] or rows[0].windows[1].audits == [audit]
    for name, args in [
        ("programme-list", []),
        ("programme-create", []),
        ("programme-detail", [programme.pk]),
        ("programme-edit", [programme.pk]),
        ("programme-item-add", [programme.pk]),
        ("programme-item-edit", [programme.pk, item.pk]),
        ("programme-item-remove", [programme.pk, item.pk]),
        ("programme-revision", [programme.pk, 1]),
        ("create", []),
        ("plan", [audit.pk]),
        ("detail", [audit.pk]),
    ]:
        page = client.get(reverse(f"internal_audits:{name}", args=args))
        assert page.status_code == 200, (name, page.status_code)
    page = client.get(reverse("internal_audits:create") + f"?item={item.pk}")
    assert page.context["form"].initial["items"] == [item.pk]
    # A change marks it Changed since approval.
    programme_services.update_item(
        actor=aud,
        programme=programme,
        expected_revision=fresh(programme).revision,
        item=item,
        area="Receiving",
        processes="Receipt",
        requirements="SOP-TEST-001",
        audits_due=4,
        factors=["importance"],
        reason="Quarterly now.",
        change_reason="More complaints.",
    )
    assert fresh(programme).status == ProgrammeStatus.CHANGED
    client.force_login(tech)
    assert (
        client.get(reverse("internal_audits:programme-detail", args=[programme.pk])).status_code
        == 200
    )
    assert (
        client.get(reverse("internal_audits:programme-edit", args=[programme.pk])).status_code
        == 403
    )
    assert Programme.objects.count() == 1


def test_windows():
    assert coverage.windows(date(2027, 1, 1), date(2027, 12, 31), 4) == [
        (date(2027, 1, 1), date(2027, 3, 31)),
        (date(2027, 4, 1), date(2027, 6, 30)),
        (date(2027, 7, 1), date(2027, 9, 30)),
        (date(2027, 10, 1), date(2027, 12, 31)),
    ]
    parts = coverage.windows(date(2027, 1, 15), date(2027, 1, 24), 3)
    assert parts[0][0] == date(2027, 1, 15) and parts[-1][1] == date(2027, 1, 24)
    assert len(coverage.windows(date(2027, 1, 1), date(2027, 1, 2), 12)) == 2
