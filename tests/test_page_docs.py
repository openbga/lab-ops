"""Route coverage is a release gate; help stays inside each authorized page response."""

from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.urls import URLResolver, get_resolver, resolve, reverse

from core.page_docs import (
    FRIENDLY_FIELDS,
    document_for_route,
    documentation_for_request,
    read_documents,
)

# Each exclusion is deliberately named: a newly mounted page must acquire help.
# Actions/downloads are explained on their invoking page, not a second endpoint.
NON_PAGE_ROUTES = {
    "routing:rule-check": "Read-only check of draft conditions against sample values (JSON)",
    "assistants:mcp": "Assistant protocol endpoint",
    "assistants:token": "OAuth token exchange",
    "assistants:protected": "Protected resource metadata",
    "assistants:authorization-server": "Issuer metadata",
    "assistants:disconnect": "Post-only action on the list of assistant connections",
    "decision_tables:version-export": "CSV download of a decision table version",
    "labeval:package-archive": "Software evidence archive with inspected files",
    "labeval:package-print": "Printable signed software evidence package",
    "labeval:run-evidence": "Binary evidence recorded with a software test result",
    "labeval:requirement-evidence": "Binary evidence accepted for a software requirement",
    "attachments:download": "Binary file download from a ticket entry's file list",
    "agreements:download": "Binary file download from an agreement's files or reviews",
    "training:personnel:file": "Binary evidence download from a personnel credential",
    "documents:version-file": "Binary file download of a controlled document's version",
    "documents:master-list": "CSV download of the controlled documents' master list",
    "documents:version-reading-export": "CSV download of who has read a document's version",
    "nonconformance:file-download": "Binary file download from a nonconformance's Files panel",
    "nonconformance:capa-evidence-download": "Binary file download from a CAPA's Evidence panel",
    "internal_audits:file-download": "Binary file download from an internal audit's Files panel",
    "audit_review:changes-export": "CSV download of the audit review's Changes list",
    "audit_review:access-export": "CSV download of the audit review's Access records list",
    "audit_review:sign-ins-export": "CSV download of the audit review's Sign-ins list",
    "audit_review:assistants-export": "CSV download of the audit review's Assistants list",
    "audit_review:inbound-export": "CSV download of the audit review's Inbound API list",
    "audit_review:people-export": "CSV download of the audit review's People summary",
    "audit_review:uses-export": "CSV download of the audit review's Workspace use list",
    "audit_review:reviews-export": "CSV download of the audit review's Reviews list",
    "access_review:accounts-export": "CSV download of the access review's Accounts list",
    "access_review:unused-export": "CSV download of the access review's Unused accounts list",
    "access_review:reviews-export": "CSV download of the access review's Reviews list",
    "access_review:review-export": "CSV download of one access review's decisions",
    "record_history:print": "Printable record and history, downloaded from the history page",
    "record_history:csv": "CSV download of a record and its history",
    "ticket_mail:receive": "Signed mail provider delivery",
    "inbound:capabilities": "Connected system capabilities in JSON",
    "inbound:nc-open": "Open a nonconformance from a connected system",
    "inbound:nc-read": "Read a nonconformance status in JSON",
    "inbound:nc-link": "Send a reference from a connected system",
    "inbound:ticket-link": "Send a ticket reference in JSON",
    "inbound:ticket-link-batch": "Send ticket references in JSON",
    "inbound:ticket-link-find": "Find linked ticket numbers in JSON",
    "inbound:order-list": "List orders and pickups in JSON",
    "inbound:order-reference": "Read an order by reference in JSON",
    "inbound:order-detail": "Read an order by number in JSON",
    "health": "JSON process health probe",
    "ready": "JSON database readiness probe",
    "lookup": "JSON option lookup for remote selects (core/lookups.py)",
    "preference": "POST-only per-user presentation setting (core/preferences.py)",
    "account-session": "JSON time left in the session, asked before the sign-out warning",
    "account-session-continue": "POST-only Stay signed in from the sign-out warning (JSON)",
    "account-session-keep": "POST-only keeping of typing after a session limit (JSON)",
    "account-session-sign-out": "POST-only Sign out of one session on Where you are signed in",
    "account-sessions-sign-out-others": "POST-only Sign out of all other sessions on Where you are "
    "signed in",
    "staff_sso_callback": "OpenID Connect callback that redirects without rendering a page",
    "mfa_download_recovery_codes": "Private text download from recovery-code help",
    "mfa_login_webauthn": "JSON passkey challenge and sign-in submission from the sign-in page",
    "admin:login": "Redirect to the application sign-in page",
    "admin:autocomplete": "JSON related-object lookup",
    "admin:jsi18n": "JavaScript translation asset",
    "admin:view_on_site": "Redirect to the object's application URL",
    "admin:accounts_user_delete": "Deletion disabled by AccountAdmin",
    "admin:mfa_authenticator_add": "Creation disabled by AuthenticatorAdmin",
    "admin:account_emailaddress_add": "Creation disabled by EmailAddressAdmin",
    "admin:account_emailaddress_delete": "Deletion disabled by EmailAddressAdmin",
    "admin:auth_group_delete": "Deletion disabled by RoleGroupAdmin",
    "admin:core_lab_add": "Creation disabled by LabAdmin",
    "admin:core_lab_delete": "Deletion disabled by LabAdmin",
    "announcement-withdraw": "POST action on the announcement list",
    "lab-logo-remove": "POST action on the laboratory profile",
    "lab-logo-image": "Logo image previewed on the laboratory profile",
    "dataimport:template": "CSV template download, documented on the spreadsheet import page",
    "lab-certificate-file": "Download evidence from the selected laboratory profile",
    "desk:request-bulk": "POST action on the ticket list (bulk assign, status, close)",
    "desk:handover-acknowledge": "POST action on an internal note in the ticket conversation",
    "desk:approval-report-export": "CSV download of monthly request and approval counts",
    "desk:report-export": "CSV download of one monthly desk report",
    "desk:ticket-export": "CSV download of the authorized ticket list",
    "desk:request-templates": "Available reply or note templates for the staff composer (JSON)",
    "desk:request-entry": "POST action on the ticket page (composer: reply, note, contact)",
    "desk:request-follow": "POST to follow or unfollow a ticket",
    "desk:request-take": "POST action on the ticket page (Take it)",
    "desk:menu-workspace": "Staff menu fragment covered by the Workspace controls guide",
    "desk:category-guidance": "HTMX partial: the intake guidance shown on the new-ticket form",
    "desk:view-delete": "POST action on the saved view's edit page (Delete view)",
    "desk:view-move": "POST action on the saved view's edit page (Move up, Move down)",
    "teams:member-remove": "POST action on the team page (Remove, after confirmation)",
    "teams:member-lead": "POST action on the team page (Make lead, Not lead)",
    "portal:instruction-file": "Download the current approved client instruction file",
    "portal:request-rate": "POST a rating or skip on the portal ticket page",
    "portal:request-reply": "POST-only reply on the portal ticket page",
    "taxonomy:category-move": "POST Move up/down on Ticket categories",
    "link_records:attachment-shown": "POST Show to client / Hide from client on a ticket's Links",
    "link_records:attachment-reveal": "POST Reveal key (HTMX fragment) on a ticket's Links",
    # Ticket forms
    "request_forms:template-move": "POST-only Move up/Move down on the ticket forms list",
    "request_forms:field-move": "POST-only Move up/Move down on the ticket form page",
    "request_forms:item-move": "POST-only Move up/Move down on the catalog page",
    "request_details:reveal": "POST Reveal (HTMX fragment) of a patient-information form value",
}


def named_routes(patterns, namespace=""):
    routes = set()
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            prefix = namespace + (pattern.namespace + ":" if pattern.namespace else "")
            routes |= named_routes(pattern.url_patterns, prefix)
        elif pattern.name:
            routes.add(namespace + pattern.name)
    return routes


def test_every_page_route_has_documentation_and_exclusions_are_current():
    routes = named_routes(get_resolver().url_patterns)
    covered = {route for doc in read_documents() for route in doc["routes"]}
    assert not routes - covered - NON_PAGE_ROUTES.keys(), "Add page help for these routes"
    assert not NON_PAGE_ROUTES.keys() - routes, "Remove stale non-page exclusions"
    assert not covered - routes - {"documentation:shared", "documentation:unavailable"}


def test_content_has_valid_sources_and_no_ambiguous_variant_matches():
    root = Path(__file__).resolve().parent.parent
    docs = read_documents()  # Also validates shape, nonempty entries and duplicate mappings.
    assert docs
    for doc in docs:
        for source in doc["sources"]:
            assert (root / source).is_file(), (doc["id"], source)
        # Two equally-specific predicates for one route must not overlap.
        for other in docs:
            if doc["id"] >= other["id"] or not set(doc["routes"]) & set(other["routes"]):
                continue
            left, right = doc.get("match", {}), other.get("match", {})
            if len(left) == len(right):
                assert any(k in right and right[k] != v for k, v in left.items()), (
                    doc["id"],
                    other["id"],
                )


def test_shared_form_routes_resolve_to_one_guide_for_create_and_edit():
    for create, edit in (
        ("clients:client-create", "clients:client-edit"),
        ("clients:contact-create", "clients:contact-edit"),
        ("lab-certificate-create", "lab-certificate-edit"),
        ("announcement-create", "announcement-edit"),
        ("agreements:create", "agreements:edit"),
        ("agreements:client-create", "agreements:change"),
        ("agreements:supplier-create", "agreements:change"),
        ("continuity:create", "continuity:edit"),
        ("continuity:exercise-create", "continuity:exercise-edit"),
    ):
        guide = document_for_route(create, {})
        assert guide is not None, create
        assert guide == document_for_route(edit, {"pk": 1}), (create, edit)


def test_documentation_is_escaped_and_evidence_is_not_exposed():
    content = {
        "id": "safe",
        "title": "<script>bad()</script>",
        "purpose": "<img src=x>",
        "sources": ["private-evidence-path"],
        "sections": [
            {
                "title": "<b>Heading</b>",
                "paragraphs": ["<iframe>"],
                "items": [{"label": "<i>Field</i>", "description": "<svg onload=x>"}],
            }
        ],
    }
    html = render_to_string("documentation/content.html", {"page_documentation": content})
    # The drawer's own icons are <svg class="vr-icon">; the injected one must stay text.
    for unsafe in ("<script>", "<img", "<iframe>", "<svg onload", "private-evidence-path"):
        assert unsafe not in html
    assert "&lt;script&gt;" in html


def test_paragraph_only_sections_do_not_render_empty_dictionary_items_tables():
    paragraph_only = next(
        section
        for doc in read_documents()
        for section in doc["sections"]
        if section["paragraphs"] and not section["items"]
    )
    html = render_to_string(
        "documentation/content.html",
        {"page_documentation": {"title": "Notes", "sections": [paragraph_only]}},
    )
    assert "<table" not in html
    assert paragraph_only["title"] in html


@pytest.mark.django_db
def test_error_pages_replace_resolved_page_help_and_500_needs_no_database(
    django_assert_num_queries,
):
    from django.contrib.auth.models import AnonymousUser
    from django.views.defaults import page_not_found, permission_denied, server_error

    request = RequestFactory().get("/clients/123/")
    request.user = AnonymousUser()
    request.resolver_match = resolve(request.path)
    for view in (permission_denied, page_not_found):
        response = view(request, Exception("Synthetic error"))
        assert b'data-vr-documentation-id="core-unavailable"' in response.content
        assert b'data-vr-documentation-id="clients-client-detail"' not in response.content
    with django_assert_num_queries(0):
        response = server_error(request)
    assert b"data-vr-documentation-toggle" in response.content
    assert b'data-vr-documentation-id="core-unavailable"' in response.content


def test_request_help_uses_route_not_query_or_record_data():
    request = RequestFactory().get("/clients/?documentation=admin:accounts_user_change")
    request.resolver_match = resolve("/clients/")
    data = documentation_for_request(request)
    assert data["id"] == document_for_route("clients:client-list")["id"]
    assert set(data) <= {"id", "title", "purpose", "sections", *FRIENDLY_FIELDS}
    request.resolver_match = None
    assert documentation_for_request(request)["id"] == "core-unavailable"


@pytest.mark.django_db
def test_help_follows_authorized_page_and_form_fragments(client, staff):
    user = staff("docs-staff", "account_manager")
    client.force_login(user)
    for url, route in (
        ("/clients/", "clients:client-list"),
        ("/clients/new/", "clients:client-create"),
    ):
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"] == document_for_route(route)["id"]
    fragment = client.get("/clients/new/", HTTP_X_VR_FORM="1")
    assert b"data-vr-documentation-source" in fragment.content
    from accounts.models import User
    from clients.models import Client

    customer = Client.objects.create(name="Synthetic docs client")
    portal_user = User.objects.create_user("docs-client", client=customer)
    client.force_login(portal_user)
    assert client.get("/clients/").status_code == 403
    portal = client.get("/portal/")
    assert portal.status_code == 200
    assert portal.context["page_documentation"]["id"] == document_for_route("portal:home")["id"]


@pytest.mark.django_db
def test_onboarding_help_follows_the_client_checklist_and_result_dialog(client, staff):
    from django.utils import timezone

    from checklists.onboarding import services
    from checklists.onboarding.models import Purpose
    from clients.models import Client
    from core.models import LabModule

    switch = LabModule.objects.create(key="checklists", is_enabled=True, revision=1)
    manager = staff("onboarding-docs-manager", "account_manager")
    organization = Client.objects.create(name="Synthetic onboarding client")
    run = services.start(
        actor=manager,
        client=organization,
        expected_revision=organization.revision,
        title="Set up dispatch",
        purpose=Purpose.SETUP,
        labels=["Confirm the courier schedule"],
        assignee=manager,
        due_on=timezone.localdate(),
    )
    step = run.steps.get()
    client.force_login(manager)
    for page, args in (
        ("list", [organization.pk]),
        ("detail", [run.pk]),
        ("record", [run.pk, step.pk]),
    ):
        url = reverse(f"checklists:onboarding-{page}", args=args)
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"] == f"checklists-onboarding-{page}"

    result_url = reverse("checklists:onboarding-record", args=[run.pk, step.pk])
    fragment = client.get(result_url, HTTP_X_VR_FORM="1")
    assert fragment.status_code == 200
    assert b"data-vr-documentation-source" in fragment.content
    assert b"checklists-onboarding-record" in fragment.content

    LabModule.objects.filter(pk=switch.pk).update(is_enabled=False)
    unavailable = client.get(result_url)
    assert unavailable.status_code == 404
    assert b'data-vr-documentation-id="checklists-onboarding-record"' not in unavailable.content


@pytest.mark.django_db
def test_equipment_help_follows_pages_and_dialogs_when_enabled(client, staff):
    from django.utils import timezone

    from core.models import LabModule
    from equipment import services
    from equipment.models import Kind

    switch = LabModule.objects.create(key="equipment", is_enabled=True, revision=1)
    manager = staff("equipment-help-manager", "supervisor")
    asset = services.create(actor=manager, tag="DISP-01", name="Dispatch scale", custodian=manager)
    event = services.record(
        actor=manager,
        asset=asset,
        expected_revision=asset.revision,
        kind=Kind.MAINTENANCE,
        occurred_on=timezone.localdate(),
        note="Service report reference",
    )
    client.force_login(manager)
    for page, args in (("list", ()), ("detail", (asset.pk,))):
        response = client.get(reverse(f"equipment:{page}", args=args))
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"] == f"equipment-{page}"

    for page, args in (
        ("create", ()),
        ("edit", (asset.pk,)),
        ("record", (asset.pk,)),
        ("correct", (asset.pk, event.pk)),
        ("retire", (asset.pk,)),
    ):
        url = reverse(f"equipment:{page}", args=args)
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"] == f"equipment-{page}"
        fragment = client.get(url, HTTP_X_VR_FORM="1")
        assert fragment.status_code == 200
        assert b"data-vr-documentation-source" in fragment.content
        assert f'data-vr-documentation-id="equipment-{page}"'.encode() in fragment.content

    urls = {
        page: reverse(f"equipment:{page}", args=args)
        for page, args in (("list", ()), ("detail", (asset.pk,)), ("record", (asset.pk,)))
    }
    LabModule.objects.filter(pk=switch.pk).update(is_enabled=False)
    for page, url in urls.items():
        response = client.get(url)
        assert response.status_code == 404
        assert f'data-vr-documentation-id="equipment-{page}"'.encode() not in response.content


@pytest.mark.django_db
def test_equipment_link_help_requires_both_modules(client, staff):
    from core.models import LabModule
    from equipment import services as equipment
    from nonconformance import services as nonconformance
    from nonconformance.models import Severity, Source

    equipment_switch = LabModule.objects.create(key="equipment", is_enabled=True, revision=1)
    nc_switch = LabModule.objects.create(key="nonconformance", is_enabled=True, revision=1)
    manager = staff("equipment-links-help", "supervisor")
    asset = equipment.create(actor=manager, tag="DISP-01", name="Dispatch scale", custodian=manager)
    nc = nonconformance.raise_nonconformance(
        actor=manager,
        title="Dispatch record follow-up",
        description="Equipment reference missing from the dispatch record.",
        source=Source.EQUIPMENT,
        severity=Severity.MINOR,
    )
    client.force_login(manager)
    link_url = reverse("equipment:link", args=[nc.pk])
    response = client.get(link_url)
    assert response.status_code == 200
    assert response.context["page_documentation"]["id"] == "equipment-link"
    linked = client.post(
        link_url,
        {
            "equipment": asset.tag,
            "reason": "Add reference to the dispatch record.",
            "expected_revision": nc.revision,
        },
    )
    assert linked.status_code == 302
    nc_url = reverse("nonconformance:detail", args=[nc.pk])
    asset_url = reverse("equipment:detail", args=[asset.pk])
    link_row = nc.equipment_links.get()
    unlink_url = reverse("equipment:unlink", args=[nc.pk, link_row.pk])
    response = client.get(nc_url)
    assert response.status_code == 200
    assert f'href="{unlink_url}"'.encode() in response.content
    fragment = client.get(unlink_url, HTTP_X_VR_FORM="1")
    assert fragment.status_code == 200
    assert b'data-vr-documentation-id="equipment-unlink"' in fragment.content

    LabModule.objects.filter(pk=equipment_switch.pk).update(is_enabled=False)
    nc_page = client.get(nc_url)
    assert nc_page.context["page_documentation"]["id"] == "nonconformance-detail"
    assert f'href="{asset_url}"'.encode() not in nc_page.content
    for url in (link_url, unlink_url):
        response = client.get(url)
        assert response.status_code == 404
        assert b'data-vr-documentation-id="equipment-' not in response.content

    LabModule.objects.filter(pk=equipment_switch.pk).update(is_enabled=True)
    LabModule.objects.filter(pk=nc_switch.pk).update(is_enabled=False)
    asset_page = client.get(asset_url)
    assert asset_page.context["page_documentation"]["id"] == "equipment-detail"
    assert f'href="{nc_url}"'.encode() not in asset_page.content
    for url in (link_url, unlink_url):
        response = client.get(url)
        assert response.status_code == 404
        assert b'data-vr-documentation-id="equipment-' not in response.content


@pytest.mark.django_db
def test_agreement_help_follows_pages_dialogs_and_module_access(client, staff):
    from django.utils import timezone

    from agreements import services, suppliers
    from agreements.models import Kind
    from attachments.inspection import inspect_bytes
    from clients.models import Client
    from core.models import LabModule

    switch = LabModule.objects.create(key="agreements", is_enabled=True, revision=1)
    manager = staff("agreement-help-manager", "account_manager")
    lead = staff("agreement-help-lead", "supervisor")
    organization = Client.objects.create(name="Example Office Services")
    supplier = suppliers.create(
        actor=lead, name="Example Dispatch Partners", kind=Kind.SERVICE, service="Courier service"
    )
    today = timezone.localdate()
    agreement = services.create(
        actor=manager,
        client=organization,
        expected_revision=organization.revision,
        title="Client contact agreement",
        starts_on=today,
        reviewer=manager,
        review_due_on=today,
        files=[inspect_bytes("agreement.txt", b"Example agreement")],
    )

    client.force_login(lead)
    for route, args, page in (
        ("list", (), "supplier-list"),
        ("supplier", (supplier.pk,), "supplier-detail"),
    ):
        url = reverse(f"agreements:{route}", args=args)
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"] == f"agreements-{page}"
    for route, args, page in (
        ("create", (), "supplier-form"),
        ("edit", (supplier.pk,), "supplier-form"),
        ("retire", (supplier.pk,), "supplier-retire"),
        ("supplier-create", (supplier.pk,), "agreement-form"),
    ):
        url = reverse(f"agreements:{route}", args=args)
        response = client.get(url, HTTP_X_VR_FORM="1")
        assert response.status_code == 200
        assert b"data-vr-documentation-source" in response.content
        assert f'data-vr-documentation-id="agreements-{page}"'.encode() in response.content

    client.force_login(manager)
    for route, pk, page in (
        ("client-list", organization.pk, "agreement-list"),
        ("detail", agreement.pk, "agreement-detail"),
    ):
        url = reverse(f"agreements:{route}", args=[pk])
        response = client.get(url)
        assert response.status_code == 200
        assert response.context["page_documentation"]["id"] == f"agreements-{page}"
    for route, pk, page in (
        ("client-create", organization.pk, "agreement-form"),
        ("change", agreement.pk, "agreement-form"),
        ("review", agreement.pk, "agreement-review"),
        ("end", agreement.pk, "agreement-end"),
    ):
        url = reverse(f"agreements:{route}", args=[pk])
        response = client.get(url, HTTP_X_VR_FORM="1")
        assert response.status_code == 200
        assert b"data-vr-documentation-source" in response.content
        assert f'data-vr-documentation-id="agreements-{page}"'.encode() in response.content

    LabModule.objects.filter(pk=switch.pk).update(is_enabled=False)
    response = client.get(reverse("agreements:review", args=[agreement.pk]))
    assert response.status_code == 404
    assert b'data-vr-documentation-id="agreements-agreement-review"' not in response.content


@pytest.mark.django_db
def test_account_and_administration_screens_include_help(client, staff):
    response = client.get("/accounts/login/")
    assert response.context["page_documentation"]["id"] == "accounts-login"
    user = staff("docs-owner", "admin")
    user.is_staff = user.is_superuser = True
    user.save()
    client.force_login(user)
    response = client.get("/admin/accounts/user/")
    assert response.status_code == 200
    assert response.context["page_documentation"]["id"] == "admin-users"
    assert b"data-vr-documentation-toggle" in response.content
    assert b'id="vr-documentation"' in response.content


# ---------------------------------------------------------------- the friendly layer

FRIENDLY = {
    "summary": "Find an organization and see its contacts.",
    "tasks": [
        {"title": "Find an organization", "steps": ["Type a name in [[Search]].", "Select it."]},
        {"title": "Add an organization", "steps": ["Select [[New organization]]."]},
    ],
    "good_to_know": ["One.", "Two.", "Three."],
}


def friendly_document(**changes):
    document = {
        "id": "friendly",
        "title": "Organizations",
        "purpose": "Organizations.",
        "routes": ["friendly"],
        "sources": ["synthetic"],
        "sections": [{"title": "Fields", "items": [{"label": "Search", "description": "Finds."}]}],
        **FRIENDLY,
    }
    document.update(changes)
    return document


def check(document):
    from core.page_docs import check_friendly

    check_friendly("synthetic.json", document)


def test_friendly_layer_is_optional_but_all_or_none():
    check(friendly_document())
    plain = friendly_document()
    for key in FRIENDLY:
        del plain[key]
    check(plain)  # no layer at all is fine
    for key in FRIENDLY:
        partial = friendly_document()
        del partial[key]
        with pytest.raises(ImproperlyConfigured, match="come together"):
            check(partial)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"summary": "x" * 241}, "summary"),
        ({"summary": "Select [[Apply]]."}, "summary is plain text"),
        ({"tasks": FRIENDLY["tasks"][:1]}, "tasks needs 2-5"),
        ({"tasks": FRIENDLY["tasks"] * 3}, "tasks needs 2-5"),
        ({"tasks": [{"title": "x" * 81, "steps": ["a"]}, FRIENDLY["tasks"][1]]}, "title"),
        ({"tasks": [{"title": "Do", "steps": []}, FRIENDLY["tasks"][1]]}, "1-4 steps"),
        ({"tasks": [{"title": "Do", "steps": ["a"] * 5}, FRIENDLY["tasks"][1]]}, "1-4 steps"),
        ({"tasks": [{"title": "Do", "steps": ["x" * 201]}, FRIENDLY["tasks"][1]]}, "over 200"),
        ({"tasks": [{"title": "Do", "steps": [" "]}, FRIENDLY["tasks"][1]]}, "non-blank"),
        ({"good_to_know": ["One.", "Two."]}, "good_to_know needs 3-5"),
        ({"good_to_know": ["a"] * 6}, "good_to_know needs 3-5"),
        ({"good_to_know": ["One.", "Two.", "x" * 201]}, "over 200"),
        ({"good_to_know": ["Open [[Columns.", "Two.", "Three."]}, "closing"),
        ({"good_to_know": ["[[a [[b]] c]]", "Two.", "Three."]}, "closing"),
        ({"good_to_know": ["Stray ]] here.", "Two.", "Three."]}, "closing"),
    ],
)
def test_friendly_layer_limits_and_labels_are_enforced(changes, message):
    with pytest.raises(ImproperlyConfigured, match=message):
        check(friendly_document(**changes))


# The appended workspace sections are not a page of their own.
FRIENDLY_EXEMPT = {"core-shared"}


def test_every_page_has_the_friendly_layer():
    # check_friendly (in read_documents) enforces the limits and labels; this enforces presence,
    # so no page falls back to the plain purpose and an open reference.
    missing = sorted(
        document["id"]
        for document in read_documents()
        if document["id"] not in FRIENDLY_EXEMPT and "tasks" not in document
    )
    assert missing == []


def test_the_drawer_receives_the_friendly_layer_but_not_evidence():
    from core.page_docs import documentation_for_route

    help_ = documentation_for_route("clients:client-list")
    assert help_["summary"] and help_["tasks"] and help_["good_to_know"]
    assert "sources" not in help_ and "routes" not in help_


def test_labels_render_as_chips_after_escaping():
    from core.templatetags.documentation import help_text

    assert help_text("Select [[New organization]].") == (
        'Select <span class="vr-help-ui">New organization</span>.'
    )
    assert help_text("<b>[[x]]</b>") == '&lt;b&gt;<span class="vr-help-ui">x</span>&lt;/b&gt;'
    assert help_text("Use [[<i>]].") == 'Use <span class="vr-help-ui">&lt;i&gt;</span>.'
    assert help_text("no markers") == "no markers"


def test_friendly_page_renders_summary_tasks_tips_and_collapsed_reference():
    html = render_to_string(
        "documentation/content.html", {"page_documentation": friendly_document()}
    )
    assert "Find an organization and see its contacts." in html
    assert 'href="#vr-help-tasks"' in html and 'id="vr-help-know"' in html
    assert html.count('<span class="vr-help-ui">') == 2
    assert '<details class="vr-help-ref" data-vr-help-section>' in html  # closed
    assert 'id="vr-help-filter"' in html


def test_page_without_the_layer_shows_purpose_and_open_reference():
    document = friendly_document()
    for key in FRIENDLY:
        del document[key]
    html = render_to_string("documentation/content.html", {"page_documentation": document})
    assert '<p class="vr-help-summary">Organizations.</p>' in html
    assert "vr-help-jump" not in html and "vr-help-tasks" not in html
    assert '<details class="vr-help-ref" open data-vr-help-section>' in html
    assert "<dt>Search</dt>" in html
