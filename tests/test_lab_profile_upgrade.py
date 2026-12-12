"""Move the original profile once, preserving both location edits and recorded history."""

import pytest
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor

from core import lab_profile
from core.models import Lab, LabCertificate, LabContact
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory
from tests.test_lab_profile import image_file

pytestmark = pytest.mark.django_db(transaction=True)

PREVIOUS = [("core", "0019_change_reasons"), ("locations", "0001_initial")]


@pytest.mark.parametrize("location_city", ["", "Current Town"])
def test_upgrade_preserves_the_original_profile_and_location_changes(location_city):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate(PREVIOUS).apps
        admin = old.get_model("accounts", "User").objects.create(username="starter-admin")
        logo = old.get_model("core", "LabLogo").objects.create(
            uploaded_by=admin, **lab_profile.inspect_logo(image_file())
        )
        details = dict(
            phone="555-0101",
            email="desk@example.invalid",
            website="https://example.invalid",
            logo_id=logo.pk,
        )
        profile = old.get_model("core", "Lab").objects.create(
            name="Example Organization",
            address_line1="10 Example Way",
            city="Original Town",
            record_retention_statement="Example policy",
            **details,
        )
        sites = old.get_model("locations", "PerformingLaboratory").objects
        sites.filter(pk=1).update(name="Current laboratory", city=location_city)
        other = sites.create(name="Second laboratory", code="SECOND")
        contact = old.get_model("core", "LabContact").objects.create(
            kind="security",
            name="Contact Office",
            revision=5,
        )
        certificate = old.get_model("core", "LabCertificate").objects.create(
            authority="Example Program", number="XX-123"
        )
        events = old.get_model("core", "AuditEvent").objects
        for action, model, pk in [
            ("lab.profile_changed", "core.lab", profile.pk),
            ("lab.contact_changed", "core.labcontact", contact.pk),
            ("lab.certificate_removed", "core.labcertificate", 999),
        ]:
            events.create(
                action=action,
                object_type=model,
                object_id=str(pk),
                actor=admin,
                before={"name": "Previous"},
            )
        recorded = list(
            events.order_by("-occurred_at").values("pk", "object_id", "before", "after")
        )
        MigrationExecutor(connection).migrate(latest)
        initial = PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)
        assert initial.name == "Current laboratory"
        assert initial.city == (location_city or profile.city)
        assert initial.address_line1 == ("" if location_city else profile.address_line1)
        for key, value in details.items():
            assert getattr(initial, key) == value
        legacy = Lab.objects.get()
        assert legacy.record_retention_statement == profile.record_retention_statement
        assert legacy.name == profile.name and legacy.city == profile.city
        assert legacy.logo_id == initial.logo_id
        second = PerformingLaboratory.objects.get(pk=other.pk)
        assert not any(getattr(second, key) for key in details)
        assert not second.contacts.exists() and not second.certificates.exists()
        assert LabCertificate.objects.get(laboratory=initial).pk == certificate.pk
        saved = LabContact.objects.get(laboratory=initial)
        assert (saved.pk, saved.name, saved.revision) == (
            contact.pk,
            contact.name,
            contact.revision,
        )
        assert list(lab_profile.history().values("pk", "object_id", "before", "after")) == recorded
        assert not lab_profile.history(laboratory_id=second.pk)
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_rollback_cannot_silently_drop_another_laboratory_profile():
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        site = PerformingLaboratory.objects.create(
            name="Second laboratory", code="SECOND", phone="555-0102"
        )
        with pytest.raises(IrreversibleError, match="contact details"):
            MigrationExecutor(connection).migrate(PREVIOUS)
        site.refresh_from_db()
        assert site.phone == "555-0102"
        site.phone = ""
        site.save(update_fields=["phone"])
        contact = site.contacts.create(kind="director", name="Second director")
        with pytest.raises(IrreversibleError, match="certificates or contacts"):
            MigrationExecutor(connection).migrate(PREVIOUS)
        contact.refresh_from_db()
        assert contact.laboratory_id == site.pk
    finally:
        MigrationExecutor(connection).migrate(latest)
