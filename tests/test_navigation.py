"""Navigation contract (docs/ui-standards.md section 3 and section 11).

Every named route is classified exactly once: a page that marks one sidebar or portal item (the
mapping in core/templatetags/navigation.py), an account page in the user's shell that marks none,
an entrance page without the shell, or an endpoint that is not a page. Routes that render without
URL arguments (lists, overviews, create forms) are rendered and must mark exactly their declared
item; routes that need a record are checked through the declaration, because the same tag sets
the mark on every page from the resolved view name.
"""

import html
import re

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import SuspiciousOperation
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import NoReverseMatch, get_resolver, reverse
from django.urls.resolvers import URLResolver
from django.utils import translation
from django.views.defaults import bad_request

from accounts.models import User
from clients.models import Client
from core.templatetags.navigation import (
    ACCOUNT_ROUTES,
    ITEMS,
    MENU_GROUPS,
    MENU_TABS,
    PORTAL_NAV,
    ROUTE_ITEMS,
    SECTION_TABS,
    SHARED_ROUTES,
    STAFF_MENU_ROLES,
    STAFF_NAV,
    STAFF_SECTIONS,
    _words,
    menu_descriptions,
    menu_names,
)

pytestmark = pytest.mark.django_db

# allauth pages in the centred entrance layout: no shell, no navigation.
ENTRANCE_ROUTES = {
    "account_login",
    "staff_sso_begin",
    "account_request_login_code",
    "account_confirm_login_code",
    "account_signup",
    "account_inactive",
    "account_reset_password",
    "account_reset_password_done",
    "account_reset_password_from_key",
    "account_reset_password_from_key_done",
    "account_confirm_email",
    "account_email_verification_sent",
    "account_reauthenticate",
    "mfa_authenticate",
    "mfa_reauthenticate",
    "mfa_reauthenticate_webauthn",
}

# Not pages: POST-only actions that redirect, and downloads, PDFs, archives and probes.
NON_PAGE_ROUTES = {
    "staff_sso_callback",
    "announcement-withdraw",
    "lab-logo-remove",
    "lab-logo-image",
    "lab-certificate-file",
    "health",
    "lookup",
    "routing:rule-check",
    "preference",
    "account-session",
    "account-session-continue",
    "account-session-keep",
    "account-session-sign-out",
    "account-sessions-sign-out-others",
    "ready",
    "mfa_download_recovery_codes",
    "mfa_login_webauthn",
    # Desk
    "desk:request-bulk",
    "desk:approval-report-export",  # POST a single request and approval table
    "desk:report-export",  # POST a single monthly table
    "desk:ticket-export",  # POST from the current ticket list
    "desk:request-entry",
    "desk:handover-acknowledge",  # POST from a note in the ticket conversation
    "desk:request-templates",  # Staff composer JSON
    "desk:request-follow",
    "desk:request-take",
    "desk:category-guidance",
    "desk:menu-workspace",  # The open staff menu’s ticket links and counts
    "desk:view-delete",
    "desk:view-move",
    "teams:member-remove",
    "teams:member-lead",
    # Clients and portal
    "portal:request-rate",  # POST a rating or skip on the portal ticket
    # Setup: categories, service levels, external systems
    "taxonomy:category-move",
    "link_records:attachment-shown",
    "link_records:attachment-reveal",
    # Request forms
    "request_forms:template-move",
    "request_forms:field-move",
    "request_forms:item-move",
    "request_details:reveal",
    # Spreadsheet import (M2-A)
    "dataimport:template",
    # Attachments (M2-B): a binary download
    "attachments:download",
    "record_history:print",
    "record_history:csv",
    "assistants:mcp",
    "assistants:token",
    "assistants:protected",
    "assistants:authorization-server",
    "assistants:disconnect",
    "ticket_mail:receive",  # Signed email delivery, never a staff page
    # Machine-only inbound API
    "inbound:capabilities",
    "inbound:nc-open",
    "inbound:nc-read",
    "inbound:nc-link",
    "inbound:ticket-link",
    "inbound:ticket-link-batch",
    "inbound:ticket-link-find",
    "inbound:order-list",
    "inbound:order-reference",
    "inbound:order-detail",
    "audit_review:inbound-export",
    # Controlled documents: a version's file, the master list and who has read a version (CSV)
    "documents:version-file",
    "documents:master-list",
    "documents:version-reading-export",
    "decision_tables:version-export",
    "labeval:run-evidence",
    "labeval:requirement-evidence",
    "labeval:package-print",
    "labeval:package-archive",
    # Nonconformance: a record's file, a binary download
    "nonconformance:file-download",
    # CAPA: an action's evidence file, a binary download
    "nonconformance:capa-evidence-download",
    # Internal audits: an audit's file, a binary download
    "internal_audits:file-download",
    "training:personnel:file",
    "agreements:download",
    # Audit review: CSV exports of its lists
    "audit_review:changes-export",
    "audit_review:access-export",
    "audit_review:sign-ins-export",
    "audit_review:assistants-export",
    "audit_review:people-export",
    "audit_review:uses-export",
    "audit_review:reviews-export",
    # Access review: CSV exports of its lists
    "access_review:accounts-export",
    "access_review:unused-export",
    "access_review:reviews-export",
    "access_review:review-export",
}

# Items whose label is not the title (h1) of the page they open, with the title expected. The
# portal home is titled with the signed-in organization's own name. Stale entries fail the test.
TITLE_MISMATCHES = {"portal-home": "Example Clinic", "requests": "My open"}

STAFF_KEYS = {item.key for item in STAFF_NAV}
PORTAL_KEYS = {item.key for item in PORTAL_NAV}


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture(autouse=True)
def modules_on(db):
    """Every optional module on, so its pages are checked like the others; a module that is off
    hides its items (test_a_module_that_is_off_shows_no_item)."""
    from core.models import LabModule
    from core.modules import MODULES

    LabModule.objects.bulk_create(
        LabModule(key=key, is_enabled=True, revision=1) for key in MODULES
    )


@pytest.fixture
def admin_user(staff):
    """Grant the review and patient capabilities needed to visit every staff destination."""
    admin = staff("nav-admin", "admin")
    admin.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_audit_records"),
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        ),
    )
    return admin


@pytest.fixture
def client_user(db):
    return User.objects.create_user(
        "nav-client",
        "nav-client@example.invalid",
        "test-password-729!",
        client=Client.objects.create(name="Example Clinic"),
    )


def route_names(resolver=None, namespace=None):
    """Every named route outside Django admin, as view names (namespace:name)."""
    resolver = resolver or get_resolver()
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            ns = namespace
            if pattern.namespace:
                ns = f"{namespace}:{pattern.namespace}" if namespace else pattern.namespace
            if ns == "admin":
                continue
            yield from route_names(pattern, ns)
        elif pattern.name:
            yield f"{namespace}:{pattern.name}" if namespace else pattern.name


def no_argument_url(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return None


def text(fragment):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def region(content, start):
    page = content.decode()
    begin = page.find(start)
    return page[begin : page.index("</nav>", begin)] if begin >= 0 else None


def sidebar_current(response):
    nav = region(response.content, '<nav class="vr-sidenav')
    assert nav is not None, "staff shell expected"
    return [
        text(label)
        for label in re.findall(
            r'<a class="vr-navlink"[^>]*aria-current="page"[^>]*>(.*?)</a>', nav, re.S
        )
    ]


def portal_current(response):
    nav = region(response.content, '<nav class="vr-portal-nav"')
    assert nav is not None, "portal shell expected"
    return [
        text(label)
        for label in re.findall(r'<a class="nav-link"[^>]*aria-current="page"[^>]*>(.*?)</a>', nav)
    ]


def heading(response):
    match = re.search(r"<h1\b[^>]*>(.*?)</h1>", response.content.decode(), re.S)
    return text(match.group(1)) if match else None


def test_every_route_is_classified_exactly_once():
    names = set(route_names())
    classes = {
        "item": set(ROUTE_ITEMS),
        "account": set(ACCOUNT_ROUTES),
        "entrance": ENTRANCE_ROUTES,
        "not a page": NON_PAGE_ROUTES,
    }
    problems = []
    for name in sorted(names):
        found = [label for label, members in classes.items() if name in members]
        if len(found) != 1:
            problems.append(f"{name}: {found or 'unclassified'}")
    for label, members in classes.items():
        problems += [f"{name}: declared as {label} but not a route" for name in members - names]
    # Django admin renders its own chrome; its item only links there. allauth registers the
    # request-a-code page only when emailed sign-in codes are enabled.
    optional = {
        "admin:index: declared as item but not a route",
        "account_request_login_code: declared as entrance but not a route",
    }
    problems = [p for p in problems if p not in optional]
    assert not problems, "\n".join(problems)


def test_shared_routes_name_declared_routes_and_other_items():
    for route, alternatives in SHARED_ROUTES.items():
        assert route in ROUTE_ITEMS, route
        assert alternatives and alternatives <= STAFF_KEYS, route
        assert ROUTE_ITEMS[route] not in alternatives, route


def test_search_descriptions_cover_the_staff_menu_and_only_the_supplied_items():
    from core.page_docs import document_for_route

    descriptions = menu_descriptions([{"items": STAFF_KEYS}])
    assert set(descriptions) == {item.url_name for item in STAFF_NAV}
    calendars = ITEMS["business-calendars"].url_name
    guide = document_for_route(calendars)
    assert guide["purpose"] in descriptions[calendars]
    assert guide["summary"] in descriptions[calendars]
    assert guide["tasks"][0]["title"] in descriptions[calendars]
    assert "Workspace controls" not in descriptions[calendars]
    assert menu_descriptions([{"items": ["dashboard"]}]) == {"dashboard": descriptions["dashboard"]}


def test_search_descriptions_add_only_the_names_that_set_a_destination_apart():
    names = {
        item.key: menu_descriptions([{"items": [item.key]}])[item.url_name].split(" | ")
        for item in STAFF_NAV
    }
    # A column or setting whose words no other destination's pages use finds its page.
    assert "Custodian" in names["equipment"]
    assert "Metadata hosts" in names["assistant-access"]
    # Most pages have these, so they would find all of them.
    common = {"Status", "Columns", "Cancel", "Search and actions", "Table controls"}
    assert not any(common.intersection(found) for found in names.values())
    # A link to another destination, or a group's name, finds those destinations instead.
    assert "Service targets" not in names["business-calendars"]
    assert "Announcements" not in names["dashboard"]
    assert "Oversight" not in names["due"]
    # A control that shared Help describes for every page.
    assert "Toggle theme" not in names["accounts-roles"]


def test_every_staff_destination_has_search_terms_that_leave_its_tabs_findable():
    names = menu_names()
    for item in STAFF_NAV:
        assert item.search_terms, f"{item.key}: add what staff call it and what is set up there"
        if item.url_name not in MENU_TABS:
            continue
        # Search menu offers a tab for the words its destination's own name leaves unmatched
        # (static/js/sidebar.js). Terms that cover a whole tab name would hide that tab.
        for tab in MENU_TABS[item.url_name].tabs[1:]:
            covered = all(word in names[item.key] for word in _words(tab.label))
            assert not covered, (item.key, tab.label)


def test_every_staff_destination_has_an_explicit_menu_rule_and_one_section():
    grouped = [key for _, _, keys in STAFF_SECTIONS for key in keys]
    assert len(grouped) == len(set(grouped))
    assert set(grouped) == set(STAFF_MENU_ROLES) == STAFF_KEYS
    sections = {key: items for key, _, items in STAFF_SECTIONS}
    for section, groups in MENU_GROUPS.items():
        rendered = [item for _, items in groups for item in items]
        assert sorted(rendered) == sorted(sections[section])


# Every staff role reads these.
COMMON_MENU = {
    "dashboard",
    "due",
    "requests",
    "to-decide",
    "my-tasks",
    "teams",
    "clients",
    "locations",
    "nonconformances",
    "service-risks",
    "proficiency",
    "documents",
    "training",
    "staff-declarations",
    "internal-audits",
    "external-assessments",
    "equipment",
    "inventory",
    "checklists",
    "management-reviews",
    "lab-eval",
}
ROLE_MENUS = {
    "supervisor": COMMON_MENU
    | {
        "ticket-rules",
        "desk-reports",
        "client-notices",
        "indicators",
        "change-control",
        "suppliers",
        "service-disruptions",
    },
    "client_services": COMMON_MENU | {"import"},  # spreadsheet import (M2-A)
    "account_manager": COMMON_MENU | {"import"},
    "technical": COMMON_MENU,
    # Audit review and Access review also need their capability
    # (test_the_review_capability_adds_audit_review).
    "admin": STAFF_KEYS
    - {
        "accounts-roles",
        "held-email",
        "audit-review",
        "access-review",
        "privacy-requests",
        "disclosures",
        "incidents",
    },
}


def sidebar_links(response):
    nav = region(response.content, '<nav class="vr-sidenav')
    assert nav is not None
    links = re.findall(r'<a class="vr-navlink" href="([^"]+)"', nav)
    assert len(links) == len(set(links)), "Menu destinations must not repeat"
    return {html.unescape(link) for link in links}


def menu_urls(keys):
    return {reverse(ITEMS[key].url_name) for key in keys}


@pytest.mark.parametrize("role", ROLE_MENUS)
def test_staff_menu_matches_work_capabilities_and_every_destination_opens(client, staff, role):
    client.force_login(staff(f"menu-{role}", role))
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert sidebar_links(response) == menu_urls(ROLE_MENUS[role])
    nav = region(response.content, '<nav class="vr-sidenav')
    assert 'id="vr-menu-search"' in nav
    assert ("opening hours and holidays" in nav) == ("business-calendars" in ROLE_MENUS[role])
    # Hidden destinations must not leave empty headings or inaccessible list labels behind.
    for key, label, keys in STAFF_SECTIONS:
        if label:
            assert (f'id="vr-nav-{key}"' in nav) == bool(set(keys) & ROLE_MENUS[role])
    for groups in MENU_GROUPS.values():
        for heading, keys in groups:
            assert (f">{heading}</p>" in nav) == bool(set(keys) & ROLE_MENUS[role])
    for url in sidebar_links(response):
        assert client.get(url).status_code == 200, (role, url)


@pytest.mark.parametrize("role", ROLE_MENUS)
def test_a_module_that_is_off_shows_no_item(client, staff, role):
    from core.models import LabModule
    from core.templatetags.navigation import MODULE_ITEMS

    LabModule.objects.update(is_enabled=False)
    client.force_login(staff(f"module-off-{role}", role))
    response = client.get(reverse("dashboard"))
    assert sidebar_links(response) == menu_urls(ROLE_MENUS[role] - set(MODULE_ITEMS))
    assert 'id="vr-nav-quality"' not in region(response.content, '<nav class="vr-sidenav')
    for key in MODULE_ITEMS:
        assert client.get(reverse(ITEMS[key].url_name)).status_code == 404


def test_training_management_comes_from_the_laboratory_role(client, staff):
    training = reverse("training:list")
    create = reverse("training:create")
    switch = reverse("lab-module", args=["training"])
    technical = staff("training-technical", "technical")
    technical.user_permissions.add(
        *Permission.objects.filter(
            content_type__app_label="accounts",
            codename__in=["approve_policies", "review_audit_records"],
        )
    )
    client.force_login(technical)
    assert training in sidebar_links(client.get(reverse("dashboard")))
    assert client.get(training).status_code == 200
    assert client.get(create).status_code == 403
    assert client.get(switch).status_code == 403

    client.force_login(staff("training-supervisor", "supervisor"))
    assert client.get(create).status_code == 200
    assert client.get(switch).status_code == 403


def test_report_link_follows_current_team_leadership(client, staff):
    from teams.models import Team, TeamMembership

    user = staff("team-report-menu", "technical")
    team = Team.objects.create(name="Example support", slug="example-support")
    membership = TeamMembership.objects.create(team=team, user=user, is_lead=True)
    client.force_login(user)
    url = reverse("desk:reports")
    dashboard = reverse("dashboard")
    response = client.get(dashboard, {"dashboard": "desk-oversight"})
    assert url in sidebar_links(response)
    assert response.content.count(f'href="{url}"'.encode()) >= 2
    assert client.get(url).status_code == 200
    approvals = reverse("desk:approval-reports")
    assert client.get(approvals).status_code == 200
    membership.is_lead = False
    membership.save(update_fields=["is_lead"])
    assert url not in sidebar_links(client.get(dashboard))
    assert client.get(url).status_code == 403
    assert client.get(approvals).status_code == 403


def test_role_favorites_follow_the_menu_on_every_request(client, staff):
    from core.models import Lab, LabModule

    user = staff("favorites", "technical")
    client.force_login(user)
    dashboard = reverse("dashboard")
    lab, _ = Lab.objects.update_or_create(
        pk=1,
        defaults={
            "name": "Example",
            "menu_defaults": {
                "admin": ["menu-defaults"],
                "technical": ["requests", "audit-review", "training", "desk-reports", "due"],
            },
        },
    )
    # A configuration never grants reporting access or an explicit capability.
    response = client.get(dashboard)
    assert 'data-vr-defaults="requests training due"' in response.text
    assert 'href="/menu-defaults/"' not in response.text
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="accounts", codename="review_audit_records")
    )
    LabModule.objects.filter(key="training").update(is_enabled=False)
    assert 'data-vr-defaults="requests audit-review due"' in client.get(dashboard).text
    lab.menu_defaults = {"technical": []}
    lab.save(update_fields=["menu_defaults"])
    assert 'data-vr-defaults=""' in client.get(dashboard).text


def test_combined_roles_and_revocations_change_the_next_menu(client, staff):
    user = staff("combined-menu", "technical")
    user.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(user)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["admin"])
    user.groups.remove(Group.objects.get(name="admin"))
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["technical"])


@pytest.mark.parametrize("group_grant", [False, True])
def test_the_patient_capability_shows_only_enabled_privacy_records(client, staff, group_grant):
    supervisor = staff("capability-menu", "supervisor")
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="view_patient_information"
    )
    grants = supervisor.groups.get().permissions if group_grant else supervisor.user_permissions
    client.force_login(supervisor)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])
    grants.add(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(
        ROLE_MENUS["supervisor"] | {"privacy-requests", "disclosures", "incidents"}
    )
    grants.remove(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])


@pytest.mark.parametrize("group_grant", [False, True])
def test_the_review_capability_adds_audit_review(client, staff, group_grant):
    supervisor = staff("review-menu", "supervisor")
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename="review_audit_records"
    )
    grants = supervisor.groups.get().permissions if group_grant else supervisor.user_permissions
    client.force_login(supervisor)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])
    grants.add(permission)
    with_review = ROLE_MENUS["supervisor"] | {"audit-review", "access-review"}
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(with_review)
    assert 'id="vr-nav-oversight"' in region(
        client.get(reverse("dashboard")).content, '<nav class="vr-sidenav'
    )
    grants.remove(permission)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])


def test_a_group_named_like_the_capability_grants_no_menu_item(client, staff):
    supervisor = staff("review-group-name", "supervisor")
    supervisor.groups.add(Group.objects.create(name="review_audit_records"))
    client.force_login(supervisor)
    assert sidebar_links(client.get(reverse("dashboard"))) == menu_urls(ROLE_MENUS["supervisor"])


def test_hidden_readable_page_does_not_restore_its_menu_or_grant_actions(client, staff):
    client.force_login(staff("technical-related", "technical"))
    response = client.get(reverse("record-retention"))
    assert response.status_code == 200  # staff keep read access to pages outside their menu
    assert sidebar_links(response) == menu_urls(ROLE_MENUS["technical"])
    assert sidebar_current(response) == []
    assert client.get(reverse("clients:client-create")).status_code == 403
    assert client.post(reverse("clients:client-create"), {}).status_code == 403
    assert client.get(reverse("announcement-list")).status_code == 403


@pytest.mark.parametrize(
    "kind", ["anonymous", "inactive", "client", "roleless", "owner", "superuser"]
)
def test_staff_menu_respects_account_boundaries(staff, kind):
    user = AnonymousUser() if kind == "anonymous" else User.objects.create_user(f"boundary-{kind}")
    if kind == "inactive":
        user.groups.add(Group.objects.get_or_create(name="admin")[0])
        user.is_active = False
    elif kind == "client":
        user.client = Client.objects.create(name="Example menu client")
        user.groups.add(Group.objects.get_or_create(name="admin")[0])
        user.is_staff = user.is_superuser = True
    elif kind in {"owner", "superuser"}:
        user.is_superuser = True
        user.is_staff = kind == "owner"
    request = RequestFactory().get("/")
    request.user = user
    rendered = render_to_string("includes/nav_staff.html", {"request": request})
    links = re.findall(r'<a class="vr-navlink" href="([^"]+)"', rendered)
    assert links == ([reverse("admin:index")] if kind == "owner" else [])


@pytest.fixture
def active_mailbox(settings, admin_user):
    from taxonomy.models import RequestCategory
    from ticket_mail import policy
    from ticket_mail.tests.test_provider import key_pair

    settings.TICKET_MAIL_ADDRESS = "desk@lab.example"
    _, settings.SENDGRID_PARSE_PUBLIC_KEY = key_pair()
    category = RequestCategory.objects.create(
        key="mail-client",
        name="Email request",
        client_may_raise=True,
        parent=RequestCategory.objects.create(key="mail-group", name="Example mail"),
    )
    return policy.save(
        actor=admin_user,
        enabled=True,
        category=category,
        text_categories=[],
        expected_revision=0,
        reason="Exercise every menu item.",
    )


def test_pages_without_arguments_mark_their_declared_item(
    client, admin_user, client_user, regional_network, active_mailbox
):
    rendered = 0
    for name, key in ROUTE_ITEMS.items():
        url = no_argument_url(name) if not name.startswith("admin:") else None
        if url is None:
            continue  # needs a record: covered by the declaration test above
        portal = key in PORTAL_KEYS
        client.force_login(client_user if portal else admin_user)
        response = client.get(url)
        assert response.status_code == 200, (name, response.status_code)
        current = portal_current(response) if portal else sidebar_current(response)
        assert current == [ITEMS[key].label], (name, current)
        rendered += 1
    assert rendered >= 8  # every list, overview and create form; fewer means routes went missing


def test_item_labels_equal_their_page_titles(client, admin_user, client_user, active_mailbox):
    problems = []
    for item in STAFF_NAV + PORTAL_NAV:
        if item.url_name.startswith("admin:"):
            continue
        client.force_login(client_user if item.key in PORTAL_KEYS else admin_user)
        title = heading(client.get(reverse(item.url_name)))
        expected = TITLE_MISMATCHES.get(item.key, item.label)
        if title != expected:
            problems.append(f"{item.key}: label {item.label!r}, page title {title!r}")
        if item.key in TITLE_MISMATCHES and title == item.label:
            problems.append(f"{item.key}: matches now; delete it from TITLE_MISMATCHES")
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    "route",
    ["account_change_password", "account-sessions", "assistants:connections", "account-sign-ins"],
)
def test_account_pages_keep_the_shell_and_mark_nothing(client, admin_user, client_user, route):
    url = reverse(route)
    client.force_login(admin_user)
    response = client.get(url)
    assert response.status_code == 200
    assert sidebar_current(response) == []

    client.force_login(client_user)
    response = client.get(url)
    assert response.status_code == 200
    assert portal_current(response) == []
    assert b"vr-sidenav" not in response.content
    assert b'id="vr-lookup-q"' not in response.content


def test_error_pages_keep_the_shell_for_signed_in_users(client, admin_user, client_user):
    missing = "/no-such-page/"
    anonymous = client.get(missing)
    assert anonymous.status_code == 404
    assert b"vr-entrance" in anonymous.content and b"vr-sidenav" not in anonymous.content
    assert heading(anonymous) == "Page not found"

    client.force_login(admin_user)
    signed_in = client.get(missing)
    assert signed_in.status_code == 404
    assert sidebar_current(signed_in) == [] and heading(signed_in) == "Page not found"

    client.force_login(client_user)
    denied = client.get(reverse("clients:client-list"))
    assert denied.status_code == 403
    assert portal_current(denied) == []
    assert heading(denied) == "You do not have access to this page"

    request = RequestFactory().get("/")
    request.user = admin_user
    request.session = {}
    rejected = bad_request(request, SuspiciousOperation())
    assert rejected.status_code == 400
    assert sidebar_current(rejected) == []
    assert heading(rejected) == "The request could not be accepted"


def test_section_tabs_stay_under_one_item_and_mark_the_open_list(client, admin_user):
    client.force_login(admin_user)
    for tab_set in SECTION_TABS.values():
        owners = {ROUTE_ITEMS[tab.url_name] for tab in tab_set.tabs}
        assert len(owners) == 1 and owners <= STAFF_KEYS, tab_set.label
        for tab in tab_set.tabs:
            nav = region(client.get(reverse(tab.url_name)).content, '<nav class="vr-section-tabs"')
            current = re.findall(r'aria-current="page">(.*?)</a>', nav)
            assert current == [tab.label], (tab.url_name, current)


def test_section_links_appear_once_between_the_staff_menu_and_record(client, admin_user):
    clinic = Client.objects.create(name="Example family clinic")
    client.force_login(admin_user)
    body = client.get(reverse("clients:client-detail", args=[clinic.pk])).content.decode()
    assert body.index('id="vr-nav"') < body.index('id="vr-context"') < body.index("<main ")
    assert body.count('aria-controls="vr-context"') == 1
    assert body.count('href="#contacts-heading"') == 1
    assert body.count('id="contacts-heading"') == 1
    assert "vr-context" not in client.get(reverse("clients:client-list")).content.decode()


def test_context_links_keep_their_group_and_count():
    items = [
        {"label": "All", "url": "/all/", "count": 12, "group": "System"},
        {"label": "A & B", "url": "/ab/", "count": 0, "current": True, "group": "Saved"},
    ]
    nav = render_to_string("includes/context_nav.html", {"items": items, "label": "Queues"})
    assert 'aria-label="Queues"' in nav and nav.count('aria-current="page"') == 1
    assert 'href="/ab/" aria-current="page"' in nav
    assert text(nav) == "Queues System All 12 Saved A & B 0"
    assert "offcanvas" not in nav
    assert not render_to_string("includes/context_nav.html", {"items": []}).strip()


@translation.override("fr")
def test_destination_controls_use_the_account_language():
    nav = render_to_string("includes/context_nav.html", {"anchors": [("org", "Organization")]})
    assert 'aria-label="Sur cette page"' in nav
    assert 'aria-label="Fermer Sur cette page"' in nav
    assert 'id="vr-context-title">Sur cette page</h2>' in nav
    items = [{"label": "All", "url": "/all/", "count": 12}]
    picker = render_to_string("includes/context_nav.html", {"items": items})
    assert 'aria-label="Vues"' in picker
    assert text(picker) == "Vues All 12"
