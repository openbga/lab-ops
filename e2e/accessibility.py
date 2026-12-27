"""Read the application's page inventory and check rendered, synthetic browser examples."""

import re
from collections import defaultdict
from urllib.parse import unquote, urlsplit

import pytest
from axe_playwright_python.sync_playwright import Axe
from django.urls import resolve, reverse
from helpers import sign_in
from playwright.sync_api import expect

from core.form_surfaces import FORM_SURFACES
from core.page_docs import read_documents

# Keep the groups small enough for the normal browser shards. Form dialogs have their
# own complete catalogue, with an example in the correct state for every action.
GROUPS = {
    "quality": {
        "nonconformance",
        "labeval",
        "internal_audits",
        "management_reviews",
        "checklists",
        "equipment",
        "inventory",
        "agreements",
        "continuity",
        "documents",
        "training",
        "privacy",
    },
    "desk": {
        "client_notices",
        "clients",
        "pickups",
        "portal",
        "portal_forms",
        "approvals",
        "desk",
        "ticket_tasks",
        "ticket_mail",
        "request_details",
        "request_forms",
        "link_records",
        "links",
        "reply_templates",
        "ticket_tags",
        "problem_reasons",
    },
    "setup": {
        "access_review",
        "audit_review",
        "assistants",
        "dataimport",
        "decision_tables",
        "due",
        "inbound_admin",
        "jobs",
        "locations",
        "region_access",
        "routing",
        "service_levels",
        "taxonomy",
        "teams",
        "record_history",
        "webhooks",
        "announcement-list",
        "change-reason-list",
        "dashboard",
        "email-notices",
        "lab-profile",
        "record-retention",
        "retention",
        "security-settings",
        "whats-new",
    },
    "admin": {"admin"},
}
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]


def page_routes(area):
    groups = defaultdict(set)
    routes = {
        route
        for doc in read_documents()
        for route in doc["routes"]
        if not route.startswith("documentation:")
    }
    for route in sorted(routes - FORM_SURFACES.keys() - {"assistants:authorize"}):
        if route.startswith(("account_", "account-", "mfa_", "staff_sso_")):
            groups["accounts"].add(route)
            continue
        prefix = route.partition(":")[0]
        owners = [key for key, names in GROUPS.items() if prefix in names]
        assert len(owners) == 1, f"Assign {route} to one accessibility journey"
        groups[owners[0]].add(route)
    return groups[area]


class Audit:
    """Fail at the end of a journey so a shared issue doesn't hide later pages."""

    def __init__(self, page, view):
        self.page = page
        self.view = view
        self.seen = set()
        self.failures = []
        self.review = defaultdict(set)
        self.engine = Axe()

    def sign_in(self, username, password):
        if self.page.url != "about:blank":
            self.page.context.clear_cookies()
        sign_in(self.page, username, password)
        expect(self.page).not_to_have_url(re.compile(r"/accounts/login/(?:\?.*)?$"))

    def visit(self, route, url=None, *, status=200):
        response = self.page.goto(url or reverse(route))
        assert response is not None and response.status == status, (
            route,
            response.status if response else "no document",
        )
        assert response.headers["content-type"].startswith("text/html"), route
        self.check(route)

    def check(self, route):
        page = self.page
        actual = resolve(unquote(urlsplit(page.url).path)).view_name
        assert actual == route, f"Expected {route}, reached {actual}"
        if route in FORM_SURFACES:
            expect(page.locator("#vr-form-dialog")).to_be_visible()
        self.check_rendered(route)

    def check_rendered(self, route):
        """Check already rendered content, including inert examples of flow-specific pages."""
        page = self.page
        assert page.viewport_size == self.view.viewport
        assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches") == (
            self.view.theme == "dark"
        )
        if route.startswith("admin:"):
            expect(page.locator("html")).to_have_attribute(
                "data-theme", re.compile(rf"^(auto|{self.view.theme})$")
            )
        else:
            expect(page.locator("html")).to_have_attribute("data-bs-theme", self.view.theme)
        # Wait for the measured fonts and the paint that follows enhancement of controls.
        page.evaluate("""async () => {
            await document.fonts.ready;
            await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
        }""")
        response = self.engine.run(
            page,
            options={
                # Admin imports stylesheets. Axe's optional preload copies those imports
                # into inline styles. Read the document's already loaded styles instead.
                "preload": not route.startswith("admin:"),
                "runOnly": {"type": "tag", "values": TAGS},
                "resultTypes": ["violations", "incomplete"],
            },
        ).response
        assert response["passes"] or response["violations"], f"{route} was not evaluated"
        self.seen.add(route)
        for rule in response["incomplete"]:
            self.review[rule["id"]].add(route)
        for rule in response["violations"]:
            for node in rule["nodes"]:
                self.failures.append(
                    f"{route} | {rule['id']} | {node['target']} | {node['failureSummary']}"
                )

    def finish(self, expected):
        assert self.seen == set(expected), (set(expected) - self.seen, self.seen - set(expected))
        for rule, routes in sorted(self.review.items()):
            print(f"Manual check for {rule} on {', '.join(sorted(routes))}")
        if self.failures:
            pytest.fail("\n".join(self.failures), pytrace=False)
