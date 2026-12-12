"""Administrator decision table pages, preview handoff and safe CSV reference."""

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client as WebClient
from django.urls import reverse

from core.models import AuditEvent
from decision_tables.models import DecisionTable, DecisionTableVersion
from decision_tables.services import import_table, preview_import
from request_forms.models import FieldKind, RequestTemplate, TemplateField
from taxonomy.models import RequestCategory
from teams.models import Team

pytestmark = pytest.mark.django_db
ORIGINAL = b"client_state,set_priority\nNY,high\nCA,normal\nPA,low\n"
REPLACEMENT = b"client_state,set_priority\nCA,normal\nNY,urgent\nNJ,high\n"
BAD = b"client_state,set_priority\nNY,high\n,normal\n"


def url(route, *args):
    return reverse(f"decision_tables:{route}", args=args)


def upload(web, route, content=ORIGINAL, **data):
    return web.post(
        route,
        {"file": SimpleUploadedFile("table.csv", content, content_type="text/csv"), **data},
    )


def confirmation(page, reason="Synthetic coverage"):
    return {
        "step": "confirm",
        "token": page.context["confirm"]["token"].value(),
        "name": page.context["confirm"]["name"].value(),
        "reason": reason,
    }


def publish(admin, content=ORIGINAL, table_id=None):
    args = dict(actor=admin, name="Regions", content=content, table_id=table_id)
    preview = preview_import(**args)
    return import_table(
        **args,
        expected_version=preview.expected_version,
        digest=preview.digest,
        reason="Earlier coverage",
    )


@pytest.fixture
def admin(staff, client):
    actor = staff("decision-tables-admin", "admin")
    client.force_login(actor)
    return actor


def test_entire_file_is_checked_and_confirmation_requires_a_reason(client, admin):
    create = url("table-create")
    checked = upload(client, create, BAD, name="Regions")
    assert checked.status_code == 200
    assert "Rows 2 and 3 overlap" in checked.context["form"]["file"].errors[0]
    assert checked.context["confirm"] is None
    unknown = upload(
        client,
        create,
        b"client_state,set_priority\nUNAVAILABLE_PRIVATE_VALUE,high\n",
        name="Regions",
    )
    assert b"Row 2, client_state" in unknown.content
    assert b"UNAVAILABLE_PRIVATE_VALUE" not in unknown.content

    checked = upload(client, create, name="Regions")
    assert b"Ready to import" in checked.content
    assert b"Rows in new version" in checked.content
    assert b"NY,high" not in checked.content
    assert checked.context["preview"].added == 3
    assert checked.context["preview"].expected_version == 0
    assert "no-store" in checked["Cache-Control"]
    assert not DecisionTable.objects.exists()
    assert not AuditEvent.objects.filter(action="decision_table.imported").exists()

    invalid = client.post(create, confirmation(checked, " "))
    assert invalid.context["confirm"]["reason"].errors
    assert invalid.context["preview"].added == 3
    assert not DecisionTable.objects.exists()

    result = client.post(create, confirmation(checked))
    version = DecisionTableVersion.objects.get()
    assert result["Location"] == url("table-detail", version.table_id)
    assert version.actor == admin
    assert version.reason == "Synthetic coverage"
    replayed = client.post(create, confirmation(checked))
    assert b"Import blocked" in replayed.content
    assert DecisionTableVersion.objects.count() == 1

    duplicate = upload(client, create, name="regions")
    assert b"A table has this name" in duplicate.content
    assert duplicate.context["form"]["name"].errors


def test_replacement_preview_history_and_every_version_export(client, admin):
    first = publish(admin)
    detail = url("table-detail", first.table_id)
    replace = url("table-import", first.table_id)
    checked = upload(client, replace, REPLACEMENT)

    preview = checked.context["preview"]
    assert (preview.added, preview.changed, preview.removed, preview.unchanged) == (1, 1, 1, 1)
    for text in ("Row changes", "Previous result", "New result", "Urgent"):
        assert text.encode() in checked.content
    assert client.post(replace, confirmation(checked))["Location"] == detail

    second = DecisionTableVersion.objects.get(number=2)
    page = client.get(detail)
    assert all(
        word in page.content
        for word in (b"Earlier coverage", b"Synthetic coverage", b"History", b"Match columns")
    )
    assert page.content.index(b"Earlier coverage") < page.content.index(b"Synthetic coverage")
    assert b"Export version 1 CSV" in page.content
    assert b"Export version 2 CSV" in page.content
    for version, expected in ((first, ORIGINAL), (second, REPLACEMENT)):
        exported = client.get(url("version-export", first.table_id, version.number))
        assert exported.status_code == 200
        assert exported["Content-Type"] == "text/csv; charset=utf-8"
        assert "attachment;" in exported["Content-Disposition"]
        assert "no-store" in exported["Cache-Control"]
        assert exported.content.splitlines() == expected.splitlines()
    assert client.get(url("version-export", first.table_id, 3)).status_code == 404


def test_stale_and_expired_previews_keep_reason_without_publishing(client, admin):
    first = publish(admin)
    replace = url("table-import", first.table_id)
    checked = upload(client, replace, REPLACEMENT)
    publish(admin, table_id=first.table_id)
    stale = client.post(replace, confirmation(checked, "Keep this reason"))
    assert b"The table or file changed" in stale.content
    assert stale.context["form"]["reason"].value() == "Keep this reason"
    assert DecisionTableVersion.objects.count() == 2

    checked = upload(client, replace, REPLACEMENT)
    cache.delete(f"decision-table-preview:{admin.pk}:{client.session.session_key}")
    expired = client.post(replace, confirmation(checked, "Still relevant"))
    assert b"This preview is no longer available" in expired.content
    assert expired.context["form"]["reason"].value() == "Still relevant"
    rechecked = upload(
        client, replace, REPLACEMENT, reason=expired.context["form"]["reason"].value()
    )
    assert rechecked.context["confirm"]["reason"].value() == "Still relevant"
    assert DecisionTableVersion.objects.count() == 2


def test_confirm_only_uses_preview_from_current_session(client, admin):
    create = url("table-create")
    checked = upload(client, create, name="Regions")
    same_admin_new_session = WebClient()
    same_admin_new_session.force_login(admin)
    wrong_session = same_admin_new_session.post(create, confirmation(checked))
    assert b"This preview is no longer available" in wrong_session.content
    checked_later = upload(client, create, name="Second table")
    replaced = client.post(create, confirmation(checked))
    assert b"This preview is no longer available" in replaced.content
    assert not DecisionTable.objects.exists()
    assert client.post(create, confirmation(checked_later)).status_code == 302
    assert DecisionTable.objects.get().name == "Second table"


def test_table_setup_pages_and_mutations_require_admin(
    client, admin, staff, portal_user, client_org
):
    first = publish(admin)
    for user in (staff("table-supervisor", "supervisor"), portal_user(client_org)):
        client.force_login(user)
        for route in (
            url("table-list"),
            url("table-detail", first.table_id),
            url("table-create"),
            url("table-import", first.table_id),
            url("version-export", first.table_id, 1),
            url("table-reference"),
            url("column-reference", "team"),
        ):
            assert client.get(route).status_code == 403
        assert upload(client, url("table-create"), name="Unauthorized").status_code == 403
        assert (
            client.post(url("table-import", first.table_id), {"step": "confirm"}).status_code == 403
        )
    assert DecisionTableVersion.objects.count() == 1


def test_reference_only_shows_available_headers_and_configured_codes(client, admin):
    group = RequestCategory.objects.create(name="Orders", key="orders")
    category = RequestCategory.objects.create(name="Supply", key="supply", parent=group)
    form = RequestTemplate.objects.create(
        name="Supply order", key="supply-order", category=category
    )
    visible = TemplateField.objects.create(
        template=form,
        key="purpose",
        kind=FieldKind.CHOICE,
        label="Purpose",
        choices=["Routine", "@Formula option"],
    )
    numeric = TemplateField.objects.create(
        template=form,
        key="quantity",
        kind=FieldKind.NUMBER,
        label="Quantity",
    )
    hidden = TemplateField.objects.create(
        template=form,
        key="hidden",
        kind=FieldKind.CHOICE,
        label="Private label",
        choices=["private-option"],
        holds_patient_information=True,
    )
    active = Team.objects.create(slug="example-service", name="Example service")
    inactive = Team.objects.create(slug="retired-service", name="Retired service", is_active=False)

    listing = client.get(url("table-reference"), {"q": "purpose"})
    assert b"Supply order" in listing.content
    assert f"answer.{visible.pk}".encode() in listing.content
    assert b"Private label" not in listing.content
    assert b"private-option" not in listing.content
    assert client.get(url("column-reference", f"answer.{hidden.pk}")).status_code == 404
    codes = client.get(url("column-reference", f"answer.{visible.pk}"))
    assert b"Routine" in codes.content
    assert b"@Formula option" not in codes.content
    numbers = client.get(url("column-reference", f"answer.{numeric.pk}"))
    assert b"Numeric values" in numbers.content
    assert b"0.5..2.75" in numbers.content

    teams = client.get(url("column-reference", "team"))
    assert (str(active.pk), active.name) in list(teams.context["page_obj"])
    assert inactive.name.encode() not in teams.content


def test_empty_decision_table_list_points_to_creation(admin, client):
    page = client.get(url("table-list"))
    assert page.status_code == 200
    assert "No decision tables yet" in page.content.decode()
    assert url("table-create") in page.content.decode()
