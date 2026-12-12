"""Accessibility of staff dashboards, laboratory setup and records review."""

import pytest
from accessibility import Audit, page_routes
from django.urls import reverse
from helpers import field, pick
from playwright.sync_api import expect
from test_webhooks import allow_receiver

from accounts.models import User
from audit_review.models import AccessReview, Review
from core.seed import EXPLANATION
from decision_tables.models import DecisionTable
from desk.models import EmergencyAccess
from inbound.services import connect
from links.services import create_system
from locations.models import INITIAL_LABORATORY_ID
from locations.services import save_region
from nonconformance.models import Nonconformance
from request_forms.stock_models import SupplyStockCount
from routing import placement
from routing.models import Rule
from service_levels.models import BusinessCalendar
from service_levels.seed import CALENDAR
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db(transaction=True)


def _dashboard(audit, key):
    audit.visit("dashboard", f"{reverse('dashboard')}?dashboard={key}")


def _spreadsheet_import_pages(audit, page):
    route = "dataimport:upload"
    for kind in ("contacts", "external-ids", "organizations"):
        audit.visit(route, reverse(route, args=[kind]))

    page.locator("input[type=file]").set_input_files(
        {
            "name": "organizations.csv",
            "mimeType": "text/csv",
            "buffer": b"account_code,name\nAXEXAMPLE,Example Practice\n",
        }
    )
    page.get_by_role("button", name="Check file", exact=True).click()
    expect(page.get_by_role("button", name="Import 1 row", exact=True)).to_be_visible()
    audit.check(route)


def test_staff_setup_and_review_accessibility(page, view, demo, settings):
    admin = User.objects.get(username="demo_admin")
    system = create_system(actor=admin, key="example-supplies", name="Example supplies")
    connect(actor=admin, system_id=system.pk)
    allow_receiver(settings, system)

    table = DecisionTable.objects.get(name="Pickup teams and priorities")
    rule = Rule.objects.get(current__name="Route portal pickups")
    calendar = BusinessCalendar.objects.get(name=CALENDAR)
    team = Team.objects.get(slug="client-services")
    logistics = Team.objects.get(slug="logistics")
    stock = SupplyStockCount.objects.get(laboratory=logistics.laboratory)
    category = RequestCategory.objects.get(key="pickup")
    region = save_region(actor=admin, name="Example northern region", countries=["CA"])
    placement.save(
        actor=admin,
        definition=placement.Definition(
            name="Example pickup placement", team=str(team.pk), region=str(region.pk)
        ),
        reason="Route example pickup requests for the northern region.",
    )
    records = {
        "decision_tables:column-reference": ("set_priority",),
        "decision_tables:table-detail": (table.pk,),
        "inbound_admin:detail": (system.pk,),
        "inbound_admin:issue": (system.pk,),
        "lab-profile": (INITIAL_LABORATORY_ID,),
        "routing:rule-detail": (rule.pk,),
        "service_levels:calendar-detail": (calendar.pk,),
        "teams:team-detail": (team.pk,),
        "teams:supply-stock": (logistics.pk,),
        "teams:supply-stock-item": (logistics.pk, stock.item_id),
        "webhooks:detail": (system.pk,),
    }

    audit = Audit(page, view)
    routes = page_routes("setup")
    review_routes = {
        route for route in routes if route.startswith(("audit_review:", "access_review:"))
    }
    reviewer_only = review_routes | {"record_history:detail"}
    interactive = {"dashboard", "dataimport:upload", "routing:placement-try"}
    audit.sign_in("demo_admin", demo.password)
    for route in sorted(routes - reviewer_only - records.keys() - interactive):
        audit.visit(route)
    for route, args in records.items():
        audit.visit(route, reverse(route, args=args))
    for dashboard in (
        "my-work",
        "desk-oversight",
        "client-accounts",
        "quality-work",
        "laboratory-setup",
    ):
        _dashboard(audit, dashboard)
    _spreadsheet_import_pages(audit, page)

    audit.visit("routing:placement-try")
    pick(field(page, "Category"), str(category.pk))
    pick(field(page, "Country"), "CA")
    page.get_by_role("button", name="Try placement", exact=True).click()
    expect(page.get_by_role("region", name="Placement result")).to_be_visible()
    audit.check("routing:placement-try")

    # The demonstration supervisor has the explicit records review capability.
    audit.sign_in("demo_supervisor", demo.password)
    _dashboard(audit, "records-review")
    review_records = {
        "access_review:emergency-use": EmergencyAccess.objects.get(explanation=EXPLANATION).pk,
        "access_review:review": AccessReview.objects.get().pk,
        "audit_review:review": Review.objects.get().pk,
    }
    for route in sorted(review_routes - review_records.keys()):
        audit.visit(route)
    for route, pk in review_records.items():
        audit.visit(route, reverse(route, args=[pk]))

    nc = Nonconformance.objects.get(title="Specimen storage refrigerator above range overnight")
    history = reverse("record_history:detail", args=["nc", nc.pk])
    audit.visit("record_history:detail", f"{history}?earlier=1&later=2")
    expect(page.get_by_role("region", name="Revision comparison")).to_be_visible()

    audit.finish(routes)
