"""Second confirmation of linked-record behavior on synthetic data."""

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.urls import reverse

from clients.models import Client as Organization
from core.models import AuditEvent
from dataimport.importing import EXTERNAL_IDS, commit_file, preview_file
from dataimport.tests.test_external_ids import HEADER
from desk.services import create_request
from links import services as link_services
from links.identifiers import check_https_url
from links.models import ExternalRecordLink, LinkAttachment
from nonconformance import services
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
from nonconformance.tests.test_links import fresh, link
from nonconformance.tests.test_links import lis as lis
from nonconformance.tests.test_links import owned as owned
from tests.test_review_quality_links import race_system as race_system
from tests.test_review_quality_links import while_uncommitted

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("scenario", ["new-long-key", "existing-short-key"])
def test_release_note_qualifies_the_blank_label_rule_for_person_level_tickets(
    client, agent, lis, plain_ticket, plain_category, clinic, scenario
):
    agent.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    client.force_login(agent)
    key = "SYN-" + "X" * 117 if scenario == "new-long-key" else "SYN-42"

    def submit(ticket, label):
        route = reverse("link_records:request-link-add", args=[ticket.pk])
        return client.post(
            route,
            {
                "reason": "Link the supporting records.",
                "system": lis.pk,
                "record_type": "donor",
                "identifier": key,
                "role": "related",
                "display_label": label,
                "expected_revision": client.get(route).context["ticket_revision"],
            },
        )

    if scenario == "new-long-key":
        assert submit(plain_ticket, "").status_code == 302
        link = LinkAttachment.objects.get(request=plain_ticket).link
        assert link.is_person and link.display_label == "Donor ····XXXX"
        claim = "A label left empty for an identifier longer than 120 characters is refused"
    else:
        assert submit(plain_ticket, "Donor alias Kestrel").status_code == 302
        original = LinkAttachment.objects.get(request=plain_ticket).link
        other = create_request(
            actor=agent,
            client=clinic,
            category=plain_category,
            subject="Follow up",
            first_entry_kind="note",
            first_entry_body="Synthetic follow-up request.",
            channel="phone",
        )
        refused = submit(other, "")
        assert refused.status_code == 200
        assert "alias" in refused.context["form"].errors["display_label"][0]
        assert not LinkAttachment.objects.filter(request=other).exists()
        assert submit(other, "Another alias").status_code == 302
        assert LinkAttachment.objects.get(request=other).link_id == original.pk
        claim = "reusing a link that exists needs no label"

    release_note = (
        Path(settings.BASE_DIR) / "changelog.d/2026-12-02-nonconformance-linked-records.md"
    ).read_text()
    for sentence in re.split(r"(?<=\.)\s+", release_note):
        if claim in sentence:
            assert re.search(r"non.person|ordinary|except|masked|alias", sentence, re.I), sentence


@pytest.mark.xfail(
    strict=True,
    reason="Pre-existing importer behaviour, not changed by this batch (follow-up recorded): the "
    "import decides which links exist when it reads the file, before its lock and its first row's "
    "write, so a link created earlier in the file or by a ticket meanwhile gets the first values.",
)
@pytest.mark.django_db(transaction=True)
def test_import_rechecks_the_preview_after_waiting_for_a_ticket_to_create_the_link(
    agent, admin, plain_ticket, clinic, race_system
):
    identifier = "CONFIRM-ORDER"
    ticket_url = race_system.base_url + "tickets/Order"
    csv_url = race_system.base_url + "import/Order"
    options = external_id_csv(
        admin, import_row(clinic, race_system, identifier, "Import label", csv_url)
    )
    preview = preview_file(EXTERNAL_IDS, **options)
    assert preview.ok and ("url", "", csv_url) in preview.rows[0].changes

    def write_ticket():
        return link_services.add_link(
            actor=agent,
            system=race_system,
            request_id=plain_ticket.pk,
            identifier=identifier,
            record_type="order",
            identifier_scheme="receipt",
            display_label="Ticket label",
            url=ticket_url,
        )

    def confirm_csv():
        return commit_file(EXTERNAL_IDS, **options, state_token=preview.state_token, reason="")

    (attachment, created), result = while_uncommitted(write_ticket, confirm_csv)
    assert created and attachment.link.url == ticket_url
    assert isinstance(result, ValidationError), (
        f"After waiting for the ticket, confirmation reported {result.rows[0].changes}, "
        f"but stored {LinkAttachment.objects.get(client=clinic).link.url}."
    )
    assert "different from the preview" in str(result)
    assert not LinkAttachment.objects.filter(client=clinic).exists()


def test_import_address_contract_describes_when_an_existing_address_is_listed_as_not_applied(
    admin, lis, clinic
):
    identifier = "CONFIRM-SAME-URL"
    address = lis.base_url + "Orders/37"
    link_services.add_link(
        actor=admin,
        system=lis,
        client_id=clinic.pk,
        record_type="order",
        identifier_scheme="receipt",
        identifier=identifier,
        display_label="Order 37",
        url=address,
    )
    options = external_id_csv(admin, import_row(clinic, lis, identifier, "Order 37", address))
    preview = preview_file(EXTERNAL_IDS, **options)
    result = commit_file(EXTERNAL_IDS, **options, state_token=preview.state_token, reason="")
    for checked in (preview, result):
        assert checked.ok and checked.counts["unchanged"] == 1
        assert checked.not_applied_count == 0
    description = " ".join(check_https_url.__doc__.split())
    assert "does not use its address and lists it as not applied" not in description, description


@pytest.fixture
def second_import_org(db):
    return Organization.objects.create(
        name="Synthetic reference laboratory", account_number="SYNREF"
    )


def external_id_csv(actor, *rows):
    data = HEADER + "".join(",".join(row) + "\r\n" for row in rows)
    return {"actor": actor, "data": data.encode(), "filename": "synthetic-identifiers.csv"}


def import_row(org, system, identifier, label="", address="", scheme="receipt"):
    return (org.account_number, system.key, "order", scheme, identifier, "related", label, address)


@pytest.mark.parametrize(
    ("id_length", "label_length", "existing", "expected_error"),
    [
        (120, 0, False, ""),
        (121, 0, False, "needs-label"),
        (200, 0, False, "needs-label"),
        (200, 120, False, ""),
        (200, 121, False, "label-too-long"),
        (201, 120, False, "identifier"),
        (121, 0, True, ""),
        (200, 0, True, ""),
        (200, 120, True, ""),
        (200, 121, True, "label-too-long"),
    ],
)
def test_import_preview_and_commit_observe_label_and_identifier_boundaries(
    admin, clinic, second_import_org, lis, id_length, label_length, existing, expected_error
):
    identifier = "REG-" + "A" * (id_length - 4)
    label = "L" * label_length
    original_label = "Recorded order"
    if existing:
        link_services.add_link(
            actor=admin,
            client_id=second_import_org.pk,
            system=lis,
            record_type="order",
            identifier_scheme="receipt",
            identifier=identifier,
            display_label=original_label,
        )
    options = external_id_csv(admin, import_row(clinic, lis, identifier, label))
    initial_counts = (
        ExternalRecordLink.objects.count(),
        LinkAttachment.objects.count(),
        AuditEvent.objects.count(),
    )
    preview = preview_file(EXTERNAL_IDS, **options)
    assert initial_counts == (
        ExternalRecordLink.objects.count(),
        LinkAttachment.objects.count(),
        AuditEvent.objects.count(),
    )
    if expected_error:
        message = {
            "needs-label": "display_label: " + link_services.LONG_IDENTIFIER,
            "label-too-long": "display_label: longer than 120 characters.",
            "identifier": "identifier: Keep the identifier to 200 characters.",
        }[expected_error]
        assert preview.rows[0].errors == [message]
        with pytest.raises(ValidationError, match="Nothing was imported"):
            commit_file(EXTERNAL_IDS, **options, state_token=preview.state_token, reason="")
        assert initial_counts == (
            ExternalRecordLink.objects.count(),
            LinkAttachment.objects.count(),
            AuditEvent.objects.count(),
        )
    else:
        assert preview.ok, preview.rows[0].errors
        actual = commit_file(EXTERNAL_IDS, **options, state_token=preview.state_token, reason="")
        assert actual.counts["create"] == 1
        attached = LinkAttachment.objects.get(client=clinic).link
        assert attached.identifier == identifier and attached.identifier_scheme == "receipt"
        assert attached.display_label == (original_label if existing else label or identifier)


@pytest.mark.parametrize("scope", ("combined", "split"))
def test_a_second_organization_can_import_an_already_labelled_long_key_without_a_label(
    scope, admin, clinic, second_import_org, lis
):
    identifier = "REG-" + "B" * 196
    rows = (
        import_row(clinic, lis, identifier, "Order on receipt 42"),
        import_row(second_import_org, lis, identifier),
    )
    batches = (rows,) if scope == "combined" else ((rows[0],), (rows[1],))
    for batch in batches:
        options = external_id_csv(admin, *batch)
        approval = preview_file(EXTERNAL_IDS, **options)
        assert approval.ok, [row.errors for row in approval.rows]
        commit_file(EXTERNAL_IDS, **options, state_token=approval.state_token, reason="")
    shared = ExternalRecordLink.objects.get()
    assert (shared.identifier, shared.display_label) == (identifier, "Order on receipt 42")
    assert set(shared.attachments.values_list("client_id", flat=True)) == {
        clinic.pk,
        second_import_org.pk,
    }


@pytest.mark.xfail(
    strict=True,
    reason="Pre-existing importer behaviour, not changed by this batch (follow-up recorded): the "
    "import decides which links exist when it reads the file, before its lock and its first row's "
    "write, so a link created earlier in the file or by a ticket meanwhile gets the first values.",
)
@pytest.mark.parametrize("stage", ("preview", "commit"))
@pytest.mark.parametrize("address_kind", ("other-valid", "mixed-scheme"))
def test_import_reports_an_address_discarded_by_a_reference_created_earlier_in_the_csv(
    stage, address_kind, admin, clinic, second_import_org, lis
):
    first_address = lis.base_url + "Orders/32"
    next_address = lis.base_url + "Archive/32"
    if address_kind == "mixed-scheme":
        next_address = next_address.replace("https://", "HtTpS://")
    identifier = "SYN-COMMON-32"
    first = import_row(clinic, lis, identifier, "Receipt 32", first_address)
    second = import_row(second_import_org, lis, identifier, "Archive receipt 32", next_address)
    options = external_id_csv(admin, first, second)
    checked = preview_file(EXTERNAL_IDS, **options)
    assert not LinkAttachment.objects.exists() and not ExternalRecordLink.objects.exists()
    if stage == "commit":
        checked = commit_file(EXTERNAL_IDS, **options, state_token=checked.state_token, reason="")
        shared = ExternalRecordLink.objects.get(identifier=identifier)
        assert shared.url == first_address and shared.display_label == "Receipt 32"
        assert set(shared.attachments.values_list("client_id", flat=True)) == {
            clinic.pk,
            second_import_org.pk,
        }
    assert checked.ok, [row.errors for row in checked.rows]
    assert checked.counts["create"] == 2
    reused = checked.rows[1]
    assert any(next_address in note for note in reused.not_applied), reused.changes
    assert all(name not in ("display_label", "url") for name, _, _ in reused.changes)


def test_import_column_reference_tells_when_a_new_identifier_needs_a_label(
    client, admin, clinic, lis
):
    client.force_login(admin)
    instructions = client.get(reverse("dataimport:upload", args=["external-ids"]))
    assert instructions.status_code == 200
    column = next(
        item for item in instructions.context["columns"] if item["name"] == "display_label"
    )
    identifier = "REG-" + "C" * 117
    assert len(identifier) == 121
    options = external_id_csv(admin, import_row(clinic, lis, identifier))
    checked = preview_file(EXTERNAL_IDS, **options)
    assert checked.rows[0].errors == ["display_label: " + link_services.LONG_IDENTIFIER]
    # The Format column's limit describes an explicit label. The Help column must explain
    # what happens when it is left empty for a new identifier longer than that limit.
    assert "120" in column["help"] and "identifier" in column["help"], column


@pytest.mark.parametrize("already_recorded", (False, True), ids=("new", "previous-import"))
@pytest.mark.parametrize(
    "address_type",
    (
        "empty",
        "lower-case",
        "mixed-scheme",
        "http",
        "other-host",
        "other-port",
        "no-base",
        "user-name",
        "at-column-limit",
        "over-column-limit",
    ),
)
def test_csv_address_cells_on_new_keys_and_keys_saved_by_an_earlier_import(
    address_type, already_recorded, admin, clinic, second_import_org, lis
):
    identifier = "SYN-FILE-19"
    original_address = lis.base_url + "Orders/19"
    if already_recorded:
        original = external_id_csv(
            admin, import_row(second_import_org, lis, identifier, "Order 19", original_address)
        )
        preview = preview_file(EXTERNAL_IDS, **original)
        assert preview.ok
        commit_file(EXTERNAL_IDS, **original, reason="", state_token=preview.state_token)
    if address_type == "no-base":
        link_services.update_system(
            actor=admin,
            system_id=lis.pk,
            expected_revision=lis.revision,
            base_url="",
            reason="Archive address moved.",
        )
    cases = {
        "empty": ("", ""),
        "lower-case": (lis.base_url + "Archive/19?Sort=A#Final", ""),
        "mixed-scheme": ("HtTpS://lis.example.invalid/Archive/19", "in lower case"),
        "http": ("http://lis.example.invalid/Archive/19", "Use an https:// address"),
        "other-host": ("https://old.example.invalid/Archive/19", "system's own host"),
        "other-port": ("https://lis.example.invalid:8443/Archive/19", "system's own host"),
        "no-base": (original_address, "has no base address"),
        "user-name": (
            "https://operator@lis.example.invalid/Archive/19",
            "must not contain a user name",
        ),
        "at-column-limit": (lis.base_url.ljust(500, "A"), ""),
        "over-column-limit": (lis.base_url.ljust(501, "A"), "longer than 500 characters"),
    }
    address, problem = cases[address_type]
    options = external_id_csv(admin, import_row(clinic, lis, identifier, "Another label", address))
    before = AuditEvent.objects.count()
    checked = preview_file(EXTERNAL_IDS, **options)
    if problem and (not already_recorded or address_type == "over-column-limit"):
        assert not checked.ok and any(problem in error for error in checked.rows[0].errors)
        with pytest.raises(ValidationError, match="Nothing was imported"):
            commit_file(EXTERNAL_IDS, **options, state_token=checked.state_token, reason="")
        assert AuditEvent.objects.count() == before
        assert not LinkAttachment.objects.filter(client=clinic).exists()
    else:
        assert checked.ok, checked.rows[0].errors
        if already_recorded and address != original_address:
            assert any("url:" in note for note in checked.rows[0].not_applied)
        result = commit_file(EXTERNAL_IDS, **options, state_token=checked.state_token, reason="")
        assert result.counts["create"] == 1
        saved = LinkAttachment.objects.get(client=clinic).link
        assert saved.url == (original_address if already_recorded else address)


def test_commit_rechecks_when_a_previously_new_import_key_gains_an_existing_label(
    admin, clinic, second_import_org, lis
):
    identifier = "REG-" + "D" * 196
    first = external_id_csv(admin, import_row(clinic, lis, identifier, "First proposed label"))
    before = preview_file(EXTERNAL_IDS, **first)
    assert before.ok and not ExternalRecordLink.objects.exists()
    other = external_id_csv(admin, import_row(second_import_org, lis, identifier, "Saved label"))
    earlier = preview_file(EXTERNAL_IDS, **other)
    commit_file(EXTERNAL_IDS, **other, state_token=earlier.state_token, reason="")
    with pytest.raises(ValidationError, match="different from the preview"):
        commit_file(EXTERNAL_IDS, **first, state_token=before.state_token, reason="")
    assert not LinkAttachment.objects.filter(client=clinic).exists()
    new_preview = preview_file(EXTERNAL_IDS, **first)
    assert new_preview.ok and any(
        "First proposed label" in note for note in new_preview.rows[0].not_applied
    )
    commit_file(EXTERNAL_IDS, **first, state_token=new_preview.state_token, reason="")
    assert LinkAttachment.objects.get(client=clinic).link.display_label == "Saved label"


@pytest.fixture
def attach_long_order(owned, agent, race_system, plain_ticket, clinic):
    fields = dict(
        actor=agent,
        system=race_system,
        record_type="order",
        identifier_scheme="review",
        identifier="SYN-ORDER-" + "7" * 190,
    )

    def attach(carrier, label=""):
        if carrier == "quality":
            return services.link_record(
                reason="Include the record reviewed.",
                **fields,
                nc=owned,
                expected_revision=owned.revision,
                role="involved",
                display_label=label,
            )
        target = (
            {"request_id": plain_ticket.pk} if carrier == "ticket" else {"client_id": clinic.pk}
        )
        attachment, _ = link_services.add_link(**fields, **target, display_label=label)
        return attachment

    return attach


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("first_carrier", "second_carrier"),
    [("quality", "ticket"), ("ticket", "organization"), ("organization", "quality")],
)
def test_waiting_carrier_reuses_a_long_identifier_created_with_a_label(
    attach_long_order, first_carrier, second_carrier
):
    first, second = while_uncommitted(
        lambda: attach_long_order(first_carrier, "Confirmed order"),
        lambda: attach_long_order(second_carrier),
    )
    shared = ExternalRecordLink.objects.get()
    assert first.link_id == second.link_id == shared.pk
    assert shared.display_label == "Confirmed order"
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("carrier", ["quality", "ticket", "organization"])
def test_missing_label_is_refused_if_a_ticket_only_link_changes_type_while_waiting(
    attach_long_order, carrier
):
    existing = attach_long_order("ticket", "Original order label")

    def change_ticket_only_type():
        # The candidate's storage contract permits a ticket-only reference to change between
        # non-person types. Its web editor only corrects the label and address.
        return ExternalRecordLink.objects.filter(pk=existing.link_id).update(record_type="report")

    changed, answer = while_uncommitted(change_ticket_only_type, lambda: attach_long_order(carrier))
    assert changed == 1
    assert ExternalRecordLink.objects.get(pk=existing.link_id).record_type == "report"
    assert not ExternalRecordLink.objects.filter(record_type="order", display_label="").exists(), (
        "A new order with a 200-character identifier was saved with an empty label."
    )
    assert isinstance(answer, ValidationError)
    assert answer.message_dict == {"display_label": [link_services.LONG_IDENTIFIER]}
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1


ASK_FOR_LABEL = "Give a label of up to 120 characters: the identifier is longer than a label holds."


def draw_carrier_form(client, carrier, ticket, clinic, record, system, identifier):
    if carrier == "ticket":
        url = reverse("link_records:request-link-add", args=[ticket.pk])
        revision = {"expected_revision": client.get(url).context["ticket_revision"]}
    elif carrier == "organization":
        url = reverse("link_records:client-link-add", args=[clinic.pk])
        assert client.get(url).status_code == 200
        revision = {}
    else:
        url = reverse("nonconformance:record-link", args=[record.pk])
        revision = {
            "expected_revision": client.get(url).context["form"]["expected_revision"].value()
        }
    return url, {
        "reason": "Link the supporting records.",
        "system": system.pk,
        "record_type": "order",
        "identifier": identifier,
        "identifier_scheme": "primary catalog",
        "url": system.base_url + "Catalog/Test",
        "role": "involved" if carrier == "quality" else "related",
        **revision,
    }


@pytest.mark.parametrize("carrier", ["ticket", "organization", "quality"])
@pytest.mark.parametrize("size", [120, 121, 200])
def test_new_link_uses_a_fitting_identifier_or_accepts_a_label_on_the_second_try(
    client, agent, owned, plain_ticket, clinic, lis, carrier, size
):
    identifier = "ORD-" + "É" * (size - 5) + "A"
    client.force_login(agent)
    address, posted = draw_carrier_form(
        client, carrier, plain_ticket, clinic, owned, lis, identifier
    )
    before = (fresh(owned).revision, fresh(plain_ticket).revision, AuditEvent.objects.count())
    saved = client.post(address, {**posted, "display_label": "  "})
    if size <= 120:
        intended_label = identifier
    else:
        assert saved.status_code == 200
        form = saved.context["form"]
        assert form.errors == {"display_label": [ASK_FOR_LABEL]}
        for field in ["record_type", "identifier", "identifier_scheme", "url", "role"]:
            assert form[field].value() == posted[field]
        assert not ExternalRecordLink.objects.exists()
        assert not LinkAttachment.objects.exists() and not ExternalLink.objects.exists()
        assert (
            fresh(owned).revision,
            fresh(plain_ticket).revision,
            AuditEvent.objects.count(),
        ) == before
        intended_label = "Order-" + "é" * 114
        too_long = client.post(address, {**posted, "display_label": intended_label + "Z"})
        assert too_long.status_code == 200
        assert list(too_long.context["form"].errors) == ["display_label"]
        saved = client.post(address, {**posted, "display_label": intended_label})
    assert saved.status_code == 302, saved.context["form"].errors.as_text()
    shared = ExternalRecordLink.objects.get()
    assert (shared.identifier, shared.display_label, shared.identifier_scheme) == (
        identifier,
        intended_label,
        "primary catalog",
    )
    assert shared.url == posted["url"]
    assert (
        AuditEvent.objects.get(action="external_link.created").after["display_label"]
        == intended_label
    )
    assert fresh(owned).revision == before[0] + (carrier == "quality")
    assert fresh(plain_ticket).revision == before[1] + (carrier == "ticket")


@pytest.mark.parametrize("carrier", ["ticket", "organization", "quality"])
def test_blank_label_reuses_a_removed_carriers_exact_key_but_not_a_neighbouring_key(
    client, agent, owned, plain_ticket, clinic, lis, carrier
):
    from nonconformance import services as nc_services

    identifier = "ORD-" + "N" * 196
    common = {
        "identifier": identifier,
        "identifier_scheme": "primary catalog",
        "url": lis.base_url + "Archive",
        "display_label": "Archive order",
    }
    if carrier == "quality":
        attachment, _ = link_services.add_link(
            actor=agent, system=lis, record_type="order", request_id=plain_ticket.pk, **common
        )
        link_services.remove_link(
            actor=agent, attachment_id=attachment.pk, reason="Archived ticket"
        )
    else:
        attachment = link(agent, owned, system=lis, **common)
        nc_services.unlink_record(
            actor=agent,
            nc=owned,
            expected_revision=fresh(owned).revision,
            external_link=attachment,
            reason="Archived quality record",
        )
    shared = fresh(attachment.link)
    client.force_login(agent)
    address, exact = draw_carrier_form(
        client, carrier, plain_ticket, clinic, owned, lis, identifier
    )
    for different in [
        {"identifier_scheme": "another catalog"},
        {"record_type": "report"},
        {"identifier": identifier[:-1] + "A"},
    ]:
        refused = client.post(address, {**exact, **different})
        assert refused.status_code == 200
        assert refused.context["form"].errors == {"display_label": [ASK_FOR_LABEL]}
        assert ExternalRecordLink.objects.count() == 1
    accepted = client.post(address, exact)
    assert accepted.status_code == 302, accepted.context["form"].errors.as_text()
    if carrier == "quality":
        added = ExternalLink.objects.get(nonconformance=owned, removed_at__isnull=True)
    else:
        added = LinkAttachment.objects.get(removed_at__isnull=True)
    assert added.link_id == shared.pk
    assert fresh(attachment).removed_at is not None
    assert (added.link.display_label, added.link.url) == (common["display_label"], common["url"])
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1
