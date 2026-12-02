"""Third confirmation of the shared-link creation decision and CSV column guidance."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from dataimport.importing import EXTERNAL_IDS, commit_file, preview_file
from links import services
from links.models import ExternalRecordLink, LinkAttachment
from nonconformance.tests.conftest import admin as admin
from nonconformance.tests.conftest import agent as agent
from nonconformance.tests.conftest import clinic as clinic
from nonconformance.tests.conftest import group as group
from nonconformance.tests.conftest import make_user as make_user
from nonconformance.tests.conftest import plain_category as plain_category
from nonconformance.tests.conftest import plain_ticket as plain_ticket
from nonconformance.tests.conftest import quick_password_hasher as quick_password_hasher
from tests.test_review_quality_links import race_system as race_system
from tests.test_review_quality_links_confirm2 import external_id_csv, import_row
from tests.test_review_quality_links_confirm2 import second_import_org as second_import_org

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("length", [8, 120])
def test_upload_label_help_explains_blank_cells_for_previously_recorded_short_identifiers(
    client, admin, clinic, second_import_org, race_system, length
):
    identifier = "ORD-" + "X" * (length - 4)
    recorded, _ = services.add_link(
        actor=admin,
        client_id=second_import_org.pk,
        system=race_system,
        record_type="order",
        identifier_scheme="receipt",
        identifier=identifier,
        display_label="Dispatch order",
    )
    client.force_login(admin)
    response = client.get(reverse("dataimport:upload", args=["external-ids"]))
    assert response.status_code == 200
    field = next(c for c in response.context["columns"] if c["name"] == "display_label")
    options = external_id_csv(admin, import_row(clinic, race_system, identifier))
    preview = preview_file(EXTERNAL_IDS, **options)
    assert preview.ok
    commit_file(EXTERNAL_IDS, **options, reason="", state_token=preview.state_token)
    saved = LinkAttachment.objects.get(client=clinic)
    assert saved.link_id == recorded.link_id and saved.link.display_label == "Dispatch order"
    wording = field["help"].lower()
    if "blank uses the identifier" in wording and "new" not in wording.split("blank uses", 1)[0]:
        assert any(
            word in wording for word in ("existing", "already", "recorded", "only for new")
        ), field["help"]


@pytest.mark.django_db(transaction=True)
def test_lookup_docstring_matches_the_scope_of_the_lock_on_a_missing_key(
    agent, plain_ticket, clinic, race_system
):
    identifier = "ORDER-" + "7" * 194
    prior, _ = services.add_link(
        actor=agent,
        request_id=plain_ticket.pk,
        system=race_system,
        record_type="report",
        identifier=identifier,
        display_label="Receipt from dispatch",
    )
    outcomes = []

    def move_ticket_only_reference():
        # Independently permitted change from one non-person type to another.
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1s'")
                assert (
                    ExternalRecordLink.objects.filter(pk=prior.link_id).update(record_type="order")
                    == 1
                )
        except DatabaseError as exc:
            if getattr(exc.__cause__, "sqlstate", "") != "55P03":
                raise
            return "waited for the lock"
        finally:
            connections.close_all()
        return "committed before the label decision"

    with ThreadPoolExecutor(max_workers=1) as workers:

        def after_lookup(execute, sql, params, many, metadata):
            result = execute(sql, params, many, metadata)
            if (
                'FROM "links_externalrecordlink"' in sql
                and "FOR UPDATE" in sql
                and identifier in (params or ())
            ):
                outcomes.append(workers.submit(move_ticket_only_reference).result(timeout=10))
            return result

        with connection.execute_wrapper(after_lookup), pytest.raises(ValidationError) as refusal:
            services.add_link(
                actor=agent,
                client_id=clinic.pk,
                system=race_system,
                record_type="order",
                identifier=identifier,
            )
    assert refusal.value.message_dict == {"display_label": [services.LONG_IDENTIFIER]}
    assert not LinkAttachment.objects.filter(client=clinic).exists()
    assert not ExternalRecordLink.objects.filter(display_label="").exists()
    assert len(outcomes) == 1
    if outcomes == ["committed before the label decision"]:
        assert ExternalRecordLink.objects.get(pk=prior.link_id).record_type == "order"
        description = " ".join(services._find_or_create_link.__doc__.split())
        assert "found not to exist under its lock" not in description, (
            "A ticket-only reference moved into the missing key before the service returned. "
            "The lookup locked no row for that key."
        )


@pytest.mark.parametrize("existing", [False, True], ids=["new", "already-recorded"])
def test_long_identifier_decision_uses_one_locked_lookup(
    agent, plain_ticket, clinic, race_system, existing
):
    fields = {
        "actor": agent,
        "system": race_system,
        "record_type": "order",
        "identifier": "ORDER-" + "9" * 194,
    }
    if existing:
        first, _ = services.add_link(
            **fields, request_id=plain_ticket.pk, display_label="Prior dispatch order"
        )
    with CaptureQueriesContext(connection) as queries:
        if existing:
            result, created = services.add_link(**fields, client_id=clinic.pk)
            assert not created and result.link_id == first.link_id
        else:
            with pytest.raises(ValidationError) as refusal:
                services.add_link(**fields, client_id=clinic.pk)
            assert refusal.value.message_dict == {"display_label": [services.LONG_IDENTIFIER]}
    key_reads = [
        q["sql"]
        for q in queries
        if 'FROM "links_externalrecordlink"' in q["sql"] and fields["identifier"] in q["sql"]
    ]
    assert len(key_reads) == 1 and "FOR UPDATE" in key_reads[0], key_reads
