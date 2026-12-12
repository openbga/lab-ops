"""The link for each examined record at phone and tablet widths on a touch screen."""

import pytest
from conftest import NARROW
from django.urls import reverse
from helpers import sign_in
from test_audit_examined import audit_in_progress, examine
from test_review_audits_round1_browser import change

from accounts.models import User
from internal_audits import services
from links.models import ExternalSystem
from nonconformance.models import Capa, Nonconformance

pytestmark = pytest.mark.django_db(transaction=True)


# Adopted (round 2). The tablet case is a documented, pre-existing limit of the shared table
# styles, not of this change: a link that is a cell's whole value is sized as a touch target in the
# phone layout only (static/css/app.css, the stacked tables), for every table of the application.
TABLET = pytest.param(
    768,
    id="tablet",
    marks=pytest.mark.xfail(
        strict=True, reason="Shared table links are touch targets in the phone layout only"
    ),
)


@pytest.mark.browser_context_args(has_touch=True, is_mobile=True)
@pytest.mark.parametrize("width", [pytest.param(NARROW["width"], id="phone"), TABLET])
def test_each_examined_link_has_a_full_touch_target(page, demo, width):
    audit = audit_in_progress()
    lead = User.objects.get(username="demo_supervisor")
    for model in (Nonconformance, Capa):
        examine(audit, "quality", number=model.objects.order_by("pk").first().number)
    change(
        audit,
        services.link_examined_record,
        lead,
        system=ExternalSystem.objects.get(key="lis"),
        record_type="order",
        identifier="ROUND2-ORDER",
        display_label="R",
        reason="Cite the external evidence.",
    )
    labels = [services.examined_code(row) for row in audit.examined.exclude(kind="record")] + ["R"]
    assert len(labels) == 5
    page.set_viewport_size({"width": width, "height": 920})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    sign_in(page, lead.username, demo.password)
    page.goto(reverse("internal_audits:detail", args=[audit.pk]))
    table = page.locator("table[aria-labelledby=examined-heading]")
    too_small = {}
    for label in labels:
        link = table.get_by_role("link", name=label, exact=True)
        link.scroll_into_view_if_needed()
        box = link.bounding_box()
        if min(box["width"], box["height"]) < 44:
            too_small[label] = (round(box["width"], 1), round(box["height"], 1))
    assert too_small == {}, f"Touch targets below 44 CSS pixels: {too_small}"
