"""Supplier register pages, with synthetic service providers and terms."""

from datetime import date, timedelta

import pytest
from django.urls import reverse

from agreements import services, suppliers
from agreements.models import Approval, Kind, Supplier
from documents.services import laboratory_today
from nonconformance.tests.test_kept_typing import drawn_revision, kept_then_signed_in
from region_access.models import RegionGrant, RegionPolicy

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(f"agreements:{name}", args=args)


def test_register_and_evaluate_supplier(client, module_on, lead):
    client.force_login(lead)
    assert "No current suppliers" in client.get(url("list")).text
    create = url("create")
    detail_fields = {
        "name": "Example Dispatch Partners",
        "kind": Kind.SERVICE,
        "service": "Courier service",
        "certificate_number": "EX-123",
        "approval": Approval.PENDING,
        "evaluation_note": "Evaluation pending.",
    }
    assert client.get(create).context["form"]["approval"].value() == Approval.PENDING
    invalid = client.post(create, {**detail_fields, "approval": Approval.APPROVED})
    assert "evaluated_on" in invalid.context["form"].errors
    assert detail_fields["name"] in invalid.text
    assert not Supplier.objects.exists()

    created = client.post(create, detail_fields, headers={"X-VR-Form": "1"})
    supplier = Supplier.objects.get()
    detail = url("supplier", supplier.pk)
    assert created.status_code == 204
    assert created["HX-Redirect"] == detail
    before = client.get(detail)
    assert "no-store" in before["Cache-Control"]
    assert "No agreements yet" in before.text
    assert supplier.number in before.text
    assert url("supplier-create", supplier.pk) in before.text
    assert reverse("record_history:detail", args=["supplier", supplier.pk]) in before.text

    edit = url("edit", supplier.pk)
    initial = client.get(edit).context["form"]
    assert initial["certificate_number"].value() == "EX-123"
    assert initial["expected_revision"].value() == supplier.revision
    today = laboratory_today()
    change = {
        **detail_fields,
        "approval": Approval.APPROVED,
        "evaluated_on": today.isoformat(),
        "evaluation_note": "Reviewed the courier service terms.",
        "expected_revision": supplier.revision,
    }
    assert "reason" in client.post(edit, change).context["form"].errors
    change["reason"] = "Completed the evaluation."
    invalid = client.post(edit, {**change, "evaluated_on": (today + timedelta(days=1)).isoformat()})
    assert "evaluated_on" in invalid.context["form"].errors
    assert change["evaluation_note"] in invalid.text
    assert client.post(edit, change).url == detail

    stale = client.post(edit, {**change, "name": "Example Office Services"})
    assert stale.context["form"].non_field_errors()
    assert stale.context["form"]["expected_revision"].value() == str(supplier.revision)
    assert "Example Office Services" in stale.text
    page = client.get(detail)
    assert "Approved" in page.text
    assert change["evaluation_note"] in page.text
    assert change["reason"] in page.text
    assert "Example Office Services" not in page.text


def test_register_filters_and_retired_supplier_forms(client, lead, supplier):
    other = suppliers.create(
        actor=lead,
        name="Example Office Services",
        kind=Kind.SUPPLIER,
        service="Office supplies",
        certificate_number="EX-123",
        approval=Approval.APPROVED,
        evaluated_on=date(2025, 2, 1),
    )
    client.force_login(lead)
    register = url("list")

    def rows(**filters):
        return list(client.get(register, filters).context["page_obj"])

    assert rows() == [supplier, other]
    for query in (other.number.lower(), "office services", "supplies", "EX-123"):
        assert rows(q=query) == [other]
    assert rows(kind=Kind.SUPPLIER, approval=Approval.APPROVED) == [other]
    assert rows(sort="-name") == [other, supplier]
    assert "No suppliers match these filters" in client.get(register, {"q": "unknown"}).text
    invalid = client.get(register, {"approval": "invalid"})
    assert "These filters cannot be applied" in invalid.text
    assert not invalid.context["page_obj"]

    retire = url("retire", other.pk)
    revision = other.revision
    assert "reason" in client.post(retire, {"expected_revision": revision}).context["form"].errors
    reason = "Service arrangement completed."
    detail = url("supplier", other.pk)
    assert client.post(retire, {"expected_revision": revision, "reason": reason}).url == detail
    assert rows() == [supplier]
    assert rows(show="retired") == [other]
    assert rows(show="any", sort="status") == [supplier, other]
    retired = client.get(detail)
    assert reason in retired.text
    assert "Retired" in retired.text
    assert "Approved" in retired.text
    assert url("supplier-create", other.pk) not in retired.text
    for path in (retire, url("edit", other.pk)):
        assert path not in retired.text
        blocked = client.get(path)
        assert "This supplier is retired" in blocked.text
        assert (
            'type="submit"'
            not in blocked.text.split('class="vr-form-actions"')[1].split("</form>")[0]
        )
        assert client.post(path, {"expected_revision": revision + 1, "reason": "Retry."}).context[
            "blocked"
        ]
    other.refresh_from_db()
    assert other.revision == revision + 1


def test_supplier_agreement_table_pages_and_keeps_existing_records(client, lead, supplier, pdf):
    unrelated = suppliers.create(
        actor=lead, name="Example Office Services", kind=Kind.SUPPLIER, service="Office supplies"
    )

    def add(record, title):
        return services.create(
            actor=lead,
            supplier=record,
            expected_revision=record.revision,
            title=title,
            starts_on=date(2025, 1, 1),
            files=(pdf,),
        )

    outside = add(unrelated, "Office supplies agreement")
    records = [add(supplier, f"Courier service terms {i + 1}") for i in range(11)]
    suppliers.retire(
        actor=lead,
        supplier=supplier,
        expected_revision=supplier.revision,
        reason="Supplier retired.",
    )

    client.force_login(lead)
    detail = url("supplier", supplier.pk)
    first = client.get(detail)
    second = client.get(detail, {"agreements": "2"})
    assert list(first.context["agreements"]) == list(reversed(records[1:]))
    assert list(second.context["agreements"]) == records[:1]
    assert "?agreements=2#agreements-heading" in first.text
    assert url("detail", records[-1].pk) in first.text
    assert url("detail", records[0].pk) in second.text
    assert url("detail", outside.pk) not in first.text
    assert url("supplier-create", supplier.pk) not in first.text


def test_supplier_pages_require_manager_and_all_regions(
    client, lead, supplier, admin, tech, manager, organization, make_user, module_on
):
    portal = make_user("portal", client=organization)
    superuser = make_user("superuser", is_superuser=True, is_staff=True)
    paths = [url("list"), url("create")]
    paths += [url(name, supplier.pk) for name in ("supplier", "edit", "retire")]

    RegionPolicy.objects.create(is_enabled=True)
    for actor in (tech, manager, portal, superuser, lead):
        client.force_login(actor)
        assert all(client.get(path).status_code == 403 for path in paths)
        assert all(client.post(path).status_code == 403 for path in (paths[1], *paths[3:]))

    client.force_login(lead)
    RegionGrant.objects.create(user=lead, granted_by=admin)
    assert all(client.get(path).status_code == 200 for path in paths)

    module_on.is_enabled = False
    module_on.save(update_fields=["is_enabled"])
    assert all(client.get(path).status_code == 404 for path in paths)
    assert all(client.post(path).status_code == 404 for path in (paths[1], *paths[3:]))


def test_restored_supplier_edit_keeps_the_original_revision(lead, supplier):
    edit = url("edit", supplier.pk)
    original_revision = supplier.revision
    browser, token = kept_then_signed_in(
        lead, edit, {"service": "Updated courier service", "reason": "The route has changed."}
    )
    assert token["v"] == original_revision
    suppliers.edit(
        actor=lead,
        supplier=supplier,
        expected_revision=original_revision,
        reason="Updated the recorded name.",
        name="Example Dispatch Services",
        kind=supplier.kind,
        service=supplier.service,
        certificate_number=supplier.certificate_number,
        approval=supplier.approval,
        evaluated_on=supplier.evaluated_on,
        evaluation_note=supplier.evaluation_note,
    )
    page = browser.get(edit)
    assert drawn_revision(page) == original_revision
    assert "Updated courier service" in page.text
    assert "The route has changed." in page.text
