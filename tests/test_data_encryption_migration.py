"""Upgrade a synthetic deployment with a key set before running migrate."""

import pytest
from allauth.mfa.totp.internal.auth import SECRET_SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from accounts.protection import AUTHENTICATOR_PURPOSE, PENDING_TOTP_PURPOSE
from core import protection
from core.encryption_maintenance import require_current_key
from links.models import ExternalRecordLink
from links.protection import person_lookup
from request_forms.models import FieldValue

PREVIOUS = [("links", "0005_ticket_terminology"), ("request_forms", "0003_ticket_terminology")]


def previous_answers(apps, actor):
    category = apps.get_model("taxonomy.RequestCategory").objects.create(
        key="example", name="Example"
    )
    team = apps.get_model("teams.Team").objects.create(slug="example", name="Example")
    ticket = apps.get_model("desk.ServiceRequest").objects.create(
        subject="Example",
        category=category,
        team=team,
        laboratory=team.laboratory,
        created_by=actor,
        channel="phone",
    )
    template = apps.get_model("request_forms.RequestTemplate").objects.create(
        key="example", name="Example", category=category
    )
    filled = apps.get_model("request_forms.FilledForm").objects.create(
        request=ticket, template=template, template_name=template.name, created_by=actor
    )
    definition = dict(
        key="reference",
        label="Reference",
        kind="short_text",
        audience="staff",
        holds_patient_information=True,
        position=0,
    )
    field = template.fields.create(**definition)
    capture = dict(filled_form=filled, field=field, entered_by=actor, **definition)
    values = apps.get_model("request_forms.FieldValue").objects
    first = values.create(**capture, value="EXAMPLE-01", superseded_at=timezone.now())
    correction = values.create(
        **capture, replaces=first, value="EXAMPLE-02", reason="Example note", reason_code="typing"
    )
    return first, correction


@pytest.fixture
def previous_schema(transactional_db, settings):
    # Commit the synthetic rows before ALTER TABLE, as in a real upgrade. Restore the
    # schema even on failure, then let pytest-django flush the rows and activation.
    settings.DATA_ENCRYPTION_KEYS = {}
    executor = MigrationExecutor(connection)
    [upgrade] = [
        node
        for node in executor.loader.graph.nodes
        if node[0] == "core" and node[1].endswith("_data_encryption")
    ]
    try:
        yield executor.migrate(PREVIOUS).apps, upgrade
    finally:
        settings.DATA_ENCRYPTION_KEYS = {}
        MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes())


def test_upgrade_with_key_converts_existing_rows_and_refuses_downgrade(previous_schema, settings):
    apps, upgrade = previous_schema
    users = apps.get_model("accounts.User").objects
    actor = users.create(username="example", email="example@example.invalid")
    other = users.create(username="other", email="other@example.invalid")
    factors = apps.get_model("mfa.Authenticator").objects
    totp = factors.create(user=actor, type="totp", data={"secret": "EXAMPLE-TOTP"})
    recovery = factors.create(
        user=actor, type="recovery_codes", data={"seed": "EXAMPLE-SEED", "used_mask": 1}
    )
    migrated = factors.create(
        user=other, type="recovery_codes", data={"migrated_codes": ["EXAMPLE-CODE"]}
    )
    pending = SessionStore()
    pending[SECRET_SESSION_KEY] = "EXAMPLE-PENDING"
    pending.create()

    system = apps.get_model("links.ExternalSystem").objects.create(key="example", name="Example")
    link = apps.get_model("links.ExternalRecordLink").objects.create(
        system=system,
        record_type="patient",
        identifier="EXAMPLE-PERSON",
        display_label="Example",
        is_person=True,
        created_by=actor,
    )
    first, correction = previous_answers(apps, actor)
    settings.DATA_ENCRYPTION_KEYS = {"upgrade": b"u" * 32}
    upgraded_apps = MigrationExecutor(connection).migrate([upgrade]).apps
    require_current_key()

    for factor, field in [(totp, "secret"), (recovery, "seed"), (migrated, "migrated_codes")]:
        original = factor.data[field]
        factor.refresh_from_db()
        stored = factor.data[field]
        if field == "migrated_codes":
            [original], [stored] = original, stored
        assert protection.reveal(stored, purpose=AUTHENTICATOR_PURPOSE) == original
    assert recovery.data["used_mask"] == 1
    stored = SessionStore(pending.session_key)[SECRET_SESSION_KEY]
    assert protection.reveal(stored, purpose=PENDING_TOTP_PURPOSE) == "EXAMPLE-PENDING"

    converted = ExternalRecordLink.objects.get(pk=link.pk, **person_lookup(link.identifier))
    assert converted.identifier != link.identifier and converted.person_key() == link.identifier

    # The historical JSON and text fields expose what is actually stored.
    for previous in (first, correction):
        current = FieldValue.objects.get(pk=previous.pk)
        assert (current.value, current.reason) == (previous.value, previous.reason)
        assert current.replaces_id == previous.replaces_id
        assert current.superseded_at == previous.superseded_at
        previous.refresh_from_db()
        assert protection.current_key(previous.value["ciphertext"])
    assert "Example note" not in correction.reason
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        FieldValue.objects.filter(pk=first.pk).update(value="overwrite")
    # Deletion follows reverse relations, so use the schema at the upgrade.
    upgraded_values = upgraded_apps.get_model("request_forms.FieldValue").objects
    with pytest.raises(DatabaseError, match="cannot be deleted"), transaction.atomic():
        upgraded_values.filter(pk=correction.pk).delete()
    with pytest.raises(RuntimeError, match="Cannot reverse field encryption"):
        MigrationExecutor(connection).migrate(PREVIOUS)
    require_current_key()
