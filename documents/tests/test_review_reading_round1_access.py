"""Round one. Check the audience of each reading page with synthetic accounts and records."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from accounts.models import CapabilityEnd
from documents import reading, services
from documents.models import ReadingAssignment, ReadingRequest
from documents.tests.conftest import signed_submission

from .conftest import grant
from .test_reading_pages import digest_of, url
from .test_reading_requests import assign, release, remove
from .test_reviews import fresh, new_document

pytestmark = pytest.mark.django_db

# Each approver is also tested with a document outside the scope of the grant.
APPROVALS = (
    ("procedure", "approve_procedures"),
    ("policy", "approve_policies"),
    ("form", "approve_forms"),
    ("external", "approve_external_documents"),
)
AUDIENCES = [
    ("anonymous", "procedure", "", "signed_out"),
    ("inactive", "procedure", "", "signed_out"),
    ("no_role", "procedure", "approve_procedures", "nonstaff"),
    ("portal", "procedure", "", "nonstaff"),
    ("client_services", "procedure", "", "reader"),
    ("account_manager", "procedure", "", "reader"),
    ("technical", "procedure", "", "reader"),
    ("supervisor", "procedure", "", "manager"),
    ("admin", "procedure", "", "manager"),
    ("ended", "procedure", "approve_procedures", "reader"),
]
for kind, capability in APPROVALS:
    AUDIENCES.append(("holder", kind, capability, "approver"))
    other_kind = "policy" if kind == "procedure" else "procedure"
    AUDIENCES.append(("holder", other_kind, capability, "reader"))


def addresses(document, version, assignment):
    return {
        "to-read": url("to-read"),
        "acknowledge": url("acknowledge", document.pk, version.pk),
        "version-reading": url("version-reading", document.pk, version.pk),
        "version-reading-export": url("version-reading-export", document.pk, version.pk),
        "reading-assign": url("reading-assign", document.pk),
        "reading-remove": url("reading-remove", document.pk, assignment.pk),
    }


def build_audience(name, capability, make_user, portal, lead, document):
    if name == "anonymous":
        return None
    if name == "portal":
        return portal
    role = (
        name
        if name in {"client_services", "account_manager", "supervisor", "admin"}
        else "technical"
    )
    user = make_user("review-visitor", role, first_name="Review", last_name="Visitor")
    assign(lead, document, person=user)
    if capability:
        user = grant(user, capability)
    if name == "ended":
        CapabilityEnd.objects.create(
            user=user,
            permission=user.user_permissions.get(codename=capability),
            ends_at=timezone.now() - timedelta(days=1),
        )
    if name == "inactive":
        user.is_active = False
        user.save(update_fields=["is_active"])
    if name == "no_role":
        user.groups.remove(Group.objects.get(name=role))
    return user


def expected_statuses(level, page, method):
    if level == "signed_out":
        return {302}
    if page in {"version-reading", "version-reading-export"} and method != "get":
        return {405}
    if level == "nonstaff":
        # The cross-product checks denial. A separate test checks the exact
        # response promised in the reading page's operator help.
        return {403, 404}
    if page in {"version-reading", "version-reading-export"}:
        return {200} if level in {"manager", "approver"} else {404}
    if page in {"reading-assign", "reading-remove"} and level != "manager":
        return {403}
    if method == "post" and page != "to-read":
        return {302}
    return {200}


@pytest.mark.parametrize(("name", "kind", "capability", "level"), AUDIENCES)
def test_visits_and_saves_for_each_audience(
    client, make_user, portal, module_on, lead, team, pdf, name, kind, capability, level
):
    document = new_document(lead, team, doc_type=kind)
    approver = grant(make_user("signer", "technical"), dict(APPROVALS)[kind])
    version = release(lead, approver, document, pdf, "1", services.laboratory_today())
    witness = make_user(
        "sample-colleague", "technical", first_name="Independent", last_name="Reader"
    )
    assignment, _ = assign(lead, document, person=witness)
    visitor = build_audience(name, capability, make_user, portal, lead, document)
    recipient = make_user("sample-new-reader", "technical")
    if visitor:
        client.force_login(visitor)
    routes = addresses(document, version, assignment)
    signing_fields = {}

    for method in ("get", "head", "post"):
        for page, path in routes.items():
            data = {}
            if method == "post":
                if page == "acknowledge":
                    data = signing_fields
                elif page == "reading-assign":
                    data = {
                        "expected_revision": fresh(document).revision,
                        "person": recipient.pk,
                        "reason": "The assignee uses the documented procedure.",
                    }
                elif page == "reading-remove":
                    data = {
                        "expected_revision": fresh(document).revision,
                        "reason": "Duties changed.",
                    }
            response = getattr(client, method)(path, data)
            assert response.status_code in expected_statuses(level, page, method), (method, page)
            assert "no-store" in response["Cache-Control"], (method, page)
            if method == "head":
                assert not response.content
            if level == "signed_out":
                assert "login" in response["Location"]
            if method == "get" and page == "acknowledge" and response.status_code == 200:
                signing_fields = signed_submission(
                    response, reason="Reviewed the document and its current version."
                )
                assert signing_fields["shown_digest"] == digest_of(response)
                assert response.context["own"].person_id == visitor.pk
            if page == "to-read" and method != "head" and response.status_code == 200:
                assert [row.person_id for row in response.context["page_obj"]] == [visitor.pk]
            if page in {"version-reading", "version-reading-export"} and method == "get":
                assert (b"Independent Reader" in response.content) == (
                    level in {"manager", "approver"}
                )

    assert (fresh(assignment).removed_at is not None) == (level == "manager")
    assert ReadingAssignment.objects.filter(document=document, person=recipient).exists() == (
        level == "manager"
    )
    if visitor:
        signed = ReadingRequest.objects.filter(
            version=version, person=visitor, sign_off__isnull=False
        )
        assert signed.exists() == (level in {"reader", "manager", "approver"})
    assert ReadingRequest.objects.filter(
        version=version, person=witness, sign_off__isnull=True
    ).exists()

    # The off switch applies before authentication, role, verb and form processing.
    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    for method in ("get", "head", "post"):
        for page, path in routes.items():
            response = getattr(client, method)(path)
            assert response.status_code == 404, (method, page)


def test_ids_are_scoped_to_the_document_and_own_request(module_on, lead, director, team, pdf, tech):
    a = new_document(lead, team, number="SOP-SCOPE-A")
    b = new_document(lead, team, number="SOP-SCOPE-B")
    day = services.laboratory_today()
    first = release(lead, director, a, pdf, "1", day)
    second = release(lead, director, b, pdf, "1", day)
    assignment, _ = assign(lead, b, person=tech)
    assign(lead, a, person=lead)
    manager, reader = Client(), Client()
    manager.force_login(lead)
    reader.force_login(tech)
    for method in ("get", "head", "post"):
        for client, page, args in (
            (reader, "acknowledge", (a.pk, first.pk)),  # only another person was asked
            (reader, "acknowledge", (a.pk, second.pk)),
            (manager, "reading-remove", (a.pk, assignment.pk)),
            (manager, "version-reading", (a.pk, second.pk)),
            (manager, "version-reading-export", (a.pk, second.pk)),
        ):
            response = getattr(client, method)(url(page, *args))
            if page.startswith("version-reading") and method != "get":
                assert response.status_code == 405
            else:
                assert response.status_code == 404
    assert fresh(assignment).removed_at is None
    assert not ReadingRequest.objects.filter(sign_off__isnull=False).exists()

    remove(lead, b, assignment, reason="Coverage ended.")
    original = fresh(assignment)
    path = url("reading-remove", b.pk, assignment.pk)
    for method in ("get", "head"):
        response = getattr(manager, method)(path)
        assert response.status_code == 302 and response.url == url("detail", b.pk)
    response = manager.post(
        path, {"expected_revision": fresh(b).revision, "reason": "Another removal."}
    )
    assert response.status_code == 200
    assert reading.ALREADY_REMOVED in response.context["form"].non_field_errors()
    assert fresh(assignment).removed_at == original.removed_at
    assert fresh(assignment).removal_reason == "Coverage ended."


def test_version_reading_denial_matches_the_help_for_signed_in_nonstaff(
    client, module_on, lead, director, team, pdf, portal, no_role
):
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", services.laboratory_today())
    statuses = {}
    for person in (portal, no_role):
        client.force_login(person)
        statuses[person.username] = client.get(
            url("version-reading", document.pk, version.pk)
        ).status_code
    # Adapted (round 1 resolution): the help now says other staff get Not found and a client
    # portal account or an account without a laboratory role is refused, as on every page of the
    # module (selectors.staff_documents).
    assert statuses == {"portal": 403, "norole": 403}


@pytest.mark.parametrize("route_name", ["reading-assign", "reading-remove"])
def test_assignment_redraw_uses_the_current_reading_panel_visibility(
    client, make_user, module_on, lead, team, route_name, monkeypatch
):
    from documents import views

    document = new_document(lead, team)
    witness = make_user("witness", "technical", first_name="Roster", last_name="Example")
    assignment, _ = assign(lead, document, person=witness)
    path = (
        url(route_name, document.pk)
        if route_name == "reading-assign"
        else url(route_name, document.pk, assignment.pk)
    )
    client.force_login(lead)
    original = client.get(path)
    assert original.status_code == 200
    roster_name = witness.get_full_name().encode()
    assert roster_name in original.content

    # The same account has only its technical role in the final reading. No
    # assignment is submitted for creation or removal. The synthetic name was on
    # the original form. Put the transition at the redraw boundary deterministically.
    read_account = views.reading_account
    technical, _ = Group.objects.get_or_create(name="technical")

    def technical_snapshot(request):
        lead.groups.set([technical])
        return read_account(request)

    monkeypatch.setattr(views, "reading_account", technical_snapshot)
    revision = original.context["form"]["expected_revision"].value()
    response = client.post(path, {"expected_revision": revision})
    visible = roster_name in response.content
    assert visible is False, "The restricted assignment name is present in the form redraw."


def test_unavailable_acknowledgement_hides_retired_file_facts(
    client, module_on, lead, director, team, tech, pdf, monkeypatch
):
    today = services.laboratory_today()
    tomorrow = today + timedelta(days=1)
    document = new_document(lead, team)
    version = release(lead, director, document, pdf, "1", today)
    assign(lead, document, person=tech)
    services.retire_document(
        actor=lead,
        document=document,
        retired_on=tomorrow,
        reason="End of use.",
        expected_revision=fresh(document).revision,
    )
    path = url("acknowledge", document.pk, version.pk)
    client.force_login(tech)
    original = client.get(path)
    assert original.status_code == 200
    assert version.sha256.encode() in original.content

    # Exercise only the date of the final rendering. The version is current when
    # this reader opens the form. The next reading falls on its retirement date.
    one_day = services.one_day
    monkeypatch.setattr(
        services, "one_day", lambda day=None: one_day(tomorrow if day is None else day)
    )
    response = client.post(path, {"shown_digest": digest_of(original)})
    assert not ReadingRequest.objects.get(person=tech, version=version).sign_off_id
    visible = version.sha256.encode() in response.content
    assert visible is False, (
        "The retired file checksum is present in the ordinary reader’s form redraw."
    )
