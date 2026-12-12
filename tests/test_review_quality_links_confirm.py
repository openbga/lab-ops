"""Confirmation of operator-facing contracts for linked records and nonconformances."""

import json
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import AuditEvent
from dataimport.importing import EXTERNAL_IDS, commit_file, preview_file
from dataimport.tests.test_external_ids import HEADER
from links import services as link_services
from links.models import ExternalRecordLink, ExternalSystem, LinkAttachment
from nonconformance import services, views
from nonconformance.models import ExternalLink
from nonconformance.tests.conftest import admin as admin
from nonconformance.tests.conftest import agent as agent
from nonconformance.tests.conftest import clinic as clinic
from nonconformance.tests.conftest import group as group
from nonconformance.tests.conftest import lead as lead
from nonconformance.tests.conftest import make_user as make_user
from nonconformance.tests.conftest import module_on as module_on
from nonconformance.tests.conftest import plain_category as plain_category
from nonconformance.tests.conftest import plain_ticket as plain_ticket
from nonconformance.tests.conftest import quick_password_hasher as quick_password_hasher
from nonconformance.tests.conftest import tech as tech
from nonconformance.tests.test_kept_typing import browser_for, drawn_revision
from nonconformance.tests.test_links import audit_state, fresh, link, main, nc_url
from nonconformance.tests.test_links import lis as lis
from nonconformance.tests.test_links import owned as owned
from nonconformance.tests.test_links import second as second
from tests.test_review_quality_links import (
    quality_post_drawn,
    record_input,
    relation_input,
    while_uncommitted,
)
from tests.test_review_quality_links import race_system as race_system
from tests.test_review_quality_links_verify import post_around_record_read

pytestmark = pytest.mark.django_db


def help_section(page_key, title):
    page_file = Path(settings.BASE_DIR) / "docs" / "pages" / f"{page_key}.json"
    sections = json.loads(page_file.read_text())["sections"]
    return next(section["items"] for section in sections if section["title"] == title)


def test_base_address_reference_limits_its_lower_case_instruction_to_the_scheme(client, admin):
    client.force_login(admin)
    address = "https://Catalog.example.invalid/Lab/Orders?Site=West#Index"
    response = client.post(
        reverse("links:system-create"),
        {
            "key": "case-catalog",
            "name": "Case-sensitive catalog",
            "kind": "lis",
            "base_url": address,
        },
    )
    assert response.status_code == 302
    assert ExternalSystem.objects.get(key="case-catalog").base_url == address
    fields = help_section("links/system-form", "Fields")
    help_text = next(field["description"] for field in fields if field["label"] == "Base address")
    assert "address, written in lower case" not in help_text, help_text


def test_removal_field_reference_explains_the_identifier_used_to_confirm_the_order(
    client, agent, owned, lis
):
    row = link(agent, owned, identifier="REF-042", identifier_scheme="placer", system=lis)
    client.force_login(agent)
    response = client.get(nc_url("record-unlink", owned.pk, row.pk))
    assert response.status_code == 200
    assert "REF-042" in main(response) and "placer" in main(response)
    fields = help_section("nonconformance/record-unlink", "Fields and actions")
    reference = " ".join(f"{item['label']} {item['description']}" for item in fields).lower()
    assert "identifier" in reference and "scheme" in reference, reference


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["relation-add", "record-link"])
def test_retry_of_a_field_refusal_after_a_competing_save_explains_the_stale_revision(
    action, owned, second, agent, lead, race_system, monkeypatch
):
    operator, supervisor = browser_for(agent), browser_for(lead)
    address = nc_url(action, owned.pk)
    revision = drawn_revision(operator.get(address))
    if action == "relation-add":
        fields = {
            "reason": "These incidents concern the same process.",
            "other": "NC-999999",
            "relation": "related",
            "expected_revision": revision,
        }
        first_error = views.NO_RECORD
        correction = {"other": second.number}
    else:
        fields = record_input(race_system, "SYN-ORDER-060", expected_revision=revision, role="")
        first_error = "This field is required."
        correction = {"role": "involved"}

    def competing_save():
        quality_post_drawn(
            supervisor,
            nc_url("relation-add", owned.pk),
            relation_input(second),
        )

    with monkeypatch.context() as paused:
        refused = post_around_record_read(
            paused, operator, address, agent, fields, "_record_or_404", "after", competing_save
        )
    assert refused.status_code == 200 and first_error in main(refused)
    assert drawn_revision(refused) == revision
    before = audit_state()
    retry = operator.post(address, {**fields, **correction})
    assert retry.status_code == 200 and services.STALE in main(retry)
    assert drawn_revision(retry) == revision
    assert audit_state() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first_change", ["carrier", "label"])
def test_carrier_insert_and_shared_label_correction_wait_in_either_order(
    plain_ticket, owned, agent, race_system, first_change
):
    attachment, _ = link_services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=race_system,
        record_type="order",
        identifier="SYN-ORDER-CONFIRM",
        display_label="Original order",
    )

    def insert_carrier():
        # Exercise the trigger itself. The service separately takes a stronger lock on the
        # shared row, which would make this test pass even without the trigger's shared lock.
        return ExternalLink.objects.create(
            nonconformance_id=owned.pk,
            link_id=attachment.link_id,
            role="involved",
            added_by_id=agent.pk,
        )

    def correct_label():
        return link_services.update_link(
            actor=agent,
            link_id=attachment.link_id,
            expected_revision=attachment.link.revision,
            display_label="Reconciled order",
            reason="Confirmed with the order register.",
        )

    if first_change == "carrier":
        while_uncommitted(insert_carrier, correct_label)
    else:
        while_uncommitted(correct_label, insert_carrier)
    carrier = ExternalLink.objects.select_related("link").get(nonconformance=owned)
    assert carrier.link_id == attachment.link_id
    assert (carrier.link.record_type, carrier.link.display_label) == ("order", "Reconciled order")
    assert carrier.link.revision == attachment.link.revision + 1


CASE_REFUSAL = "Start the address with https:// in lower case."


STORED_ADDRESS = "https://lis.example.invalid/Orders/32?Layout=Full#Results"


MIXED_SCHEME = "hTtPs://lis.example.invalid/Orders/32?Layout=Full#Results"


@pytest.mark.parametrize("already_attached", (False, True), ids=("new-carrier", "existing-carrier"))
@pytest.mark.parametrize("stage", ("preview", "commit"))
def test_import_does_not_use_the_address_of_a_row_for_a_shared_identifier(
    owned, admin, clinic, lis, stage, already_attached
):
    """Adapted (coordinator, confirmation round): the resolved contract is the importer's own, as
    before this change and now stated in the validator's docstring and the release note: a row
    for a link already recorded does not use its address (none is checked) and lists it as not
    applied; the shared link keeps its address. A row that creates a link is refused (the adopted
    verification test)."""
    existing = link(admin, owned, system=lis, identifier="SYN-KNOWN-32", url=STORED_ADDRESS).link
    if already_attached:
        link_services.add_link(
            actor=admin,
            client_id=clinic.pk,
            system=lis,
            record_type="order",
            identifier=existing.identifier,
            role="related",
        )
    known = f"{clinic.account_number},lis,order,,{existing.identifier},related,,{MIXED_SCHEME}"
    extra = f"{clinic.account_number},lis,order,,SYN-OTHER-33,related,,{lis.base_url}Orders/33"
    contents = (HEADER + known + "\r\n" + extra + "\r\n").encode()
    options = {"actor": admin, "data": contents, "filename": "synthetic-order-register.csv"}
    checked = preview_file(EXTERNAL_IDS, **options)
    assert checked.ok, checked.rows[0].errors
    assert checked.rows[0].errors == []
    assert any("url" in note for note in checked.rows[0].not_applied), checked.rows[0].not_applied
    if stage == "commit":
        commit_file(EXTERNAL_IDS, **options, state_token=checked.state_token, reason="")
        assert LinkAttachment.objects.filter(client=clinic, link=existing).count() == 1
        assert ExternalRecordLink.objects.filter(identifier="SYN-OTHER-33").exists()
    assert fresh(existing).url == STORED_ADDRESS


@pytest.mark.parametrize("carrier", ("ticket", "organization", "quality"))
def test_existing_shared_links_on_add_forms_check_the_typed_scheme_before_reuse(
    client, carrier, owned, second, plain_ticket, agent, lead, clinic, lis
):
    existing = link(lead, second, system=lis, identifier="SYN-ORDER-32", url=STORED_ADDRESS).link
    route, carrier_pk = {
        "ticket": ("link_records:request-link-add", plain_ticket.pk),
        "organization": ("link_records:client-link-add", clinic.pk),
        "quality": ("nonconformance:record-link", owned.pk),
    }[carrier]
    address = reverse(route, args=[carrier_pk])
    client.force_login(agent)
    drawn = client.get(address)
    fields = {
        "system": lis.pk,
        "record_type": "order",
        "identifier": existing.identifier,
        "url": MIXED_SCHEME,
        "role": "involved" if carrier == "quality" else "related",
    }
    if carrier == "ticket":
        fields["expected_revision"] = drawn.context["ticket_revision"]
    elif carrier == "quality":
        fields["reason"] = "Link the supporting records."
        fields["expected_revision"] = drawn.context["form"]["expected_revision"].value()
    before = (
        AuditEvent.objects.count(),
        ExternalLink.objects.count(),
        LinkAttachment.objects.count(),
    )
    refused = client.post(address, fields)
    assert refused.status_code == 200
    assert refused.context["form"].errors["url"] == [CASE_REFUSAL]
    assert refused.context["form"]["url"].value() == MIXED_SCHEME
    assert (
        AuditEvent.objects.count(),
        ExternalLink.objects.count(),
        LinkAttachment.objects.count(),
    ) == before
    # Host case is immaterial and the path/query can contain upper-case characters.
    other_address = "https://LIS.Example.Invalid:443/Archive/Other?Sort=DATE"
    saved = client.post(address, {**fields, "url": other_address})
    assert saved.status_code == 302
    assert ExternalRecordLink.objects.filter(identifier=existing.identifier).count() == 1
    assert fresh(existing).url == STORED_ADDRESS
    if carrier == "quality":
        assert ExternalLink.objects.get(nonconformance=owned).link_id == existing.pk
    elif carrier == "ticket":
        assert LinkAttachment.objects.get(request=plain_ticket).link_id == existing.pk
    else:
        assert LinkAttachment.objects.get(client=clinic).link_id == existing.pk


@pytest.mark.parametrize("registered", (False, True), ids=("new-reference", "existing-reference"))
def test_import_with_lower_case_scheme_preserves_case_in_the_address(
    owned, admin, clinic, lis, registered
):
    identifier = "SYN-IMPORT-49"
    address = "https://LIS.Example.Invalid:443/Records/Archive?Sort=Date#SAMPLE"
    if registered:
        link(admin, owned, system=lis, identifier=identifier, url=STORED_ADDRESS)
    line = f"{clinic.account_number},lis,order,,{identifier},related,,{address}\r\n"
    options = {"actor": admin, "data": (HEADER + line).encode(), "filename": "synthetic-ids.csv"}
    preview = preview_file(EXTERNAL_IDS, **options)
    assert preview.ok, preview.rows[0].errors
    assert not LinkAttachment.objects.filter(client=clinic).exists()
    result = commit_file(EXTERNAL_IDS, **options, reason="", state_token=preview.state_token)
    assert result.ok and result.counts["create"] == 1
    attached = LinkAttachment.objects.get(client=clinic)
    assert attached.link.url == (STORED_ADDRESS if registered else address)
    if registered:
        assert any(address in note for note in preview.rows[0].not_applied)
    else:
        assert ("url", "", address) in preview.rows[0].changes


def test_system_and_link_editors_keep_case_outside_the_lower_case_scheme(client, admin, lis, owned):
    client.force_login(admin)
    address = reverse("links:system-edit", args=[lis.pk])
    drawn = client.get(address).context["form"]
    base = "https://LIS.Example.Invalid:443/Archive/?Site=MAIN#Start"
    response = client.post(
        address,
        {
            "name": lis.name,
            "kind": lis.kind,
            "base_url": base,
            "is_active": "on",
            "reason": "Archive directory moved.",
            "expected_revision": drawn["expected_revision"].value(),
        },
    )
    assert response.status_code == 302
    assert fresh(lis).base_url == base
    row = link(admin, owned, system=lis, identifier="SYN-EDIT-42")
    address = reverse("link_records:link-edit", args=[row.link_id])
    form = client.get(address).context["form"]
    typed = "https://LiS.Example.Invalid/Archive/Report?Mode=Full#RESULT"
    edited = client.post(
        address,
        {
            "display_label": row.link.display_label,
            "url": typed,
            "reason": "Moved report.",
            "expected_revision": form["expected_revision"].value(),
        },
    )
    assert edited.status_code == 302
    assert fresh(row.link).url == typed


@pytest.mark.parametrize("carrier", ["ticket", "organization"])
def test_no_label_is_generated_for_a_new_long_identifier_on_tickets_or_organizations(
    client, agent, plain_ticket, clinic, lis, carrier
):
    """Adapted (coordinator, confirmation round): no label is generated any more. A new link whose
    identifier is longer than a label holds needs a label typed, on tickets and organizations as
    on nonconformances, so no two links get one by default."""
    target = {"request_id": plain_ticket.pk} if carrier == "ticket" else {"client_id": clinic.pk}
    prefix = "ORD-" + "A" * 195
    for suffix in ("1", "2"):
        with pytest.raises(ValidationError) as refused:
            link_services.add_link(
                actor=agent, system=lis, record_type="order", identifier=prefix + suffix, **target
            )
        assert refused.value.message_dict["display_label"] == [
            "Give a label of up to 120 characters: the identifier is longer than a label holds."
        ]
    assert not ExternalRecordLink.objects.filter(identifier__startswith=prefix).exists()


@pytest.mark.parametrize("carrier", ["ticket", "organization", "quality"])
def test_shared_link_checks_typed_metadata_before_reuse_and_keeps_the_rejected_values(
    client, agent, owned, plain_ticket, clinic, lis, carrier
):
    identifier = "ORD-" + "A" * 196
    metadata = {
        "identifier": identifier,
        "identifier_scheme": "catalog",
        "record_type": "order",
        "url": lis.base_url + "orders/original",
        "display_label": "Order catalog name",
    }
    if carrier == "quality":
        attachment, _ = link_services.add_link(
            actor=agent, system=lis, request_id=plain_ticket.pk, **metadata
        )
    else:
        attachment = link(agent, owned, system=lis, **metadata)
    original = attachment.link
    client.force_login(agent)
    if carrier == "ticket":
        address = reverse("link_records:request-link-add", args=[plain_ticket.pk])
        revision = {"expected_revision": client.get(address).context["ticket_revision"]}
        resulting_rows = LinkAttachment.objects.filter(request=plain_ticket)
    elif carrier == "organization":
        address = reverse("link_records:client-link-add", args=[clinic.pk])
        revision = {}
        resulting_rows = LinkAttachment.objects.filter(client=clinic)
    else:
        address = reverse("nonconformance:record-link", args=[owned.pk])
        revision = {
            "reason": "Link the supporting records.",
            "expected_revision": client.get(address).context["form"]["expected_revision"].value(),
        }
        resulting_rows = ExternalLink.objects.filter(nonconformance=owned)
    entered = {
        **metadata,
        "system": str(lis.pk),
        "role": "affected" if carrier == "quality" else "replacement",
        **revision,
    }
    before = (fresh(owned).revision, fresh(plain_ticket).revision, AuditEvent.objects.count())
    for field, value in [
        ("display_label", "N" * 121),
        ("url", "https://former.example.invalid/order"),
    ]:
        invalid = {**entered, field: value}
        response = client.post(address, invalid)
        assert response.status_code == 200
        form = response.context["form"]
        assert field in form.errors
        for key in metadata.keys() | {"system", "role"}:
            assert form[key].value() == invalid[key]
        assert not resulting_rows.exists()
        assert (
            fresh(owned).revision,
            fresh(plain_ticket).revision,
            AuditEvent.objects.count(),
        ) == before
    saved = client.post(
        address, {**entered, "display_label": "N" * 120, "url": lis.base_url + "orders/replacement"}
    )
    assert saved.status_code == 302
    assert resulting_rows.get().link_id == original.pk
    assert (fresh(original).display_label, fresh(original).url) == (
        metadata["display_label"],
        metadata["url"],
    )
    assert (
        AuditEvent.objects.filter(
            action="external_link.created", object_id=str(original.pk)
        ).count()
        == 1
    )


@pytest.mark.parametrize("record_type", ["patient", "participant", "donor"])
@pytest.mark.parametrize("length", [7, 8, 200])
def test_person_level_ticket_labels_keep_their_own_default_and_short_key_alias_rule(
    client, agent, plain_ticket, lis, record_type, length
):
    agent.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    client.force_login(agent)
    address = reverse("link_records:request-link-add", args=[plain_ticket.pk])
    identifier = "SYN" + "X" * (length - 7) + "7824"
    entered = {
        "reason": "Link the supporting records.",
        "system": lis.pk,
        "identifier": identifier,
        "record_type": record_type,
        "role": "related",
        "expected_revision": client.get(address).context["ticket_revision"],
    }
    response = client.post(address, entered)
    if length < 8:
        assert response.status_code == 200
        assert "alias" in str(response.context["form"].errors["display_label"])
        assert not ExternalRecordLink.objects.exists()
        response = client.post(address, {**entered, "display_label": "Synthetic alias"})
        expected_label = "Synthetic alias"
    else:
        expected_label = record_type.capitalize() + " ····7824"
    assert response.status_code == 302
    row = LinkAttachment.objects.get(request=plain_ticket)
    assert row.is_person and row.link.is_person
    assert row.link.display_label == expected_label
    assert row.link.identifier == identifier
    event = AuditEvent.objects.get(action="external_link.created", object_id=str(row.link_id))
    assert "identifier" not in event.after and "display_label" not in event.after


def test_release_note_limits_shortened_identifier_defaults_to_new_nonperson_links():
    note = (
        Path(settings.BASE_DIR) / "changelog.d/2026-12-02-nonconformance-linked-records.md"
    ).read_text()
    # The reported issue is the unqualified claim about every ticket, organization and
    # nonconformance. Allow its removal, rewording, or qualification in the surrounding text.
    claim = (
        "A link whose label is left empty, on a ticket, an organization or a nonconformance, "
        "takes its identifier"
    )
    if claim in note:
        label_rule = note[note.index(claim) :].lower()
        assert ("non-person" in label_rule or "masked" in label_rule) and (
            "existing" in label_rule or "new link" in label_rule
        ), "Person-level tickets keep masked labels and a reused link keeps its existing label."
