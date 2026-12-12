"""Round-one regression checks for an upgrade, the existing approval journey and a fresh seed."""

from io import StringIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core import demo, signoffs
from core.models import AuditEvent, Lab, SignOff
from documents import selectors, services
from documents.models import Document, Review, Version

from .conftest import PASSWORD, signed_submission
from .test_reviews import fresh, in_effect, new_document, review, set_period, submit, upload

PREVIOUS = [("documents", "0001_initial")]
ADDED = ("documents", "0002_review_periods")
READING = ("documents", "0003_version_needs_reading")


@pytest.mark.django_db(transaction=True)
def test_pre_upgrade_approved_version_file_and_signature_survive_both_directions(
    module_on, lead, director, team, pdf
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate(PREVIOUS).apps
        OldDocument = old.get_model("documents", "Document")
        OldVersion = old.get_model("documents", "Version")
        document = OldDocument.objects.create(
            number="SOP-EX-301",
            title="Example filing procedure",
            doc_type="procedure",
            owner_team_id=team.pk,
            created_by_id=lead.pk,
            revision=5,
        )
        version = OldVersion.objects.create(
            document=document,
            label="1.0",
            change_summary="First example issue.",
            original_name=pdf.name,
            size=pdf.size,
            extension=pdf.extension,
            content_type=pdf.content_type,
            sha256=pdf.sha256,
            created_by_id=lead.pk,
            submitted_by_id=lead.pk,
            submitted_at=timezone.now(),
            state="in_review",
        )
        old.get_model("documents", "VersionFile").objects.create(version=version, data=pdf.data)
        # Adapted (master list): what an approver signed before documents 0003, when the facts
        # did not yet say whether people need to read the version.
        facts = services.signed_facts(
            SimpleNamespace(**vars(document), pk=document.pk, laboratory_id=None),
            SimpleNamespace(**vars(version), pk=version.pk, needs_reading=None),
        )
        del facts["document"]["laboratory_id"]
        del facts["version"]["needs_reading"]
        with transaction.atomic():
            approval = signoffs.sign(
                signer=director,
                record_type="documents.version",
                record_id=version.pk,
                meaning="approved",
                facts=facts,
            )
            OldVersion.objects.filter(pk=version.pk).update(
                state="approved",
                approval_id=approval.pk,
                effective_from=timezone.localdate(),
                scheduled_at=timezone.now(),
                scheduled_by_id=lead.pk,
            )

        old_document = OldDocument.objects.values().get(pk=document.pk)
        old_version = OldVersion.objects.values().get(pk=version.pk)
        old_signature = SignOff.objects.values().get(pk=approval.pk)

        MigrationExecutor(connection).migrate(latest)
        assert Document.objects.values().get(pk=document.pk) == {
            **old_document,
            "laboratory_id": None,
            "review_months": None,
        }
        # Adapted (master list): documents 0003 records no reading answer for an earlier version.
        assert Version.objects.values().get(pk=version.pk) == {
            **old_version,
            "needs_reading": None,
            "rejection_id": None,
        }
        assert services.decision_intact(Version.objects.get(pk=version.pk), fresh(approval))
        assert bytes(Version.objects.get(pk=version.pk).file.data) == pdf.data
        assert SignOff.objects.values().get(pk=approval.pk) == old_signature
        assert signoffs.intact(fresh(approval))
        assert not Review.objects.exists()
        today = timezone.localdate()
        listed = selectors.with_review(selectors.with_current(Document.objects.all(), today), today)
        row = listed.get(pk=document.pk)
        assert (row.current_id, row.next_review, row.last_review_on) == (version.pk, None, None)
        set_period(lead, row, 1)
        set_period(lead, row, None)

        old = MigrationExecutor(connection).migrate(PREVIOUS).apps
        back = old.get_model("documents", "Document").objects.values().get(pk=document.pk)
        assert back == {**old_document, "revision": old_document["revision"] + 2}
        assert (
            old.get_model("documents", "Version").objects.values().get(pk=version.pk) == old_version
        )
        assert SignOff.objects.values().get(pk=approval.pk) == old_signature
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("retained", ["period", "review"])
def test_refused_downgrade_leaves_migration_and_subsequent_review_usable(
    module_on, lead, director, team, pdf, retained
):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    document = new_document(lead, team)
    version = in_effect(lead, director, document, pdf)
    if retained == "period":
        set_period(lead, document, 60)
    else:
        review(director, document, version, note="Initial example.")
    try:
        # Adapted (master list): the version records whether people need to read it, so
        # documents 0003 refuses first; test_period_alone_still_refuses_reversing_0002 keeps the
        # refusal of 0002 itself.
        with pytest.raises(DatabaseError, match="0003 cannot be reversed"):
            MigrationExecutor(connection).migrate(PREVIOUS)
        applied = MigrationExecutor(connection).recorder.applied_migrations()
        assert ADDED in applied and READING in applied
        # Reverse steps before 0003 have committed. Restore the current schema for the service.
        MigrationExecutor(connection).migrate(latest)
        stored = review(director, document, version, note="Subsequent example.")
        assert signoffs.intact(stored.sign_off)
        assert fresh(document).review_months == (60 if retained == "period" else None)
        notes = (
            Review.objects.filter(document=document).order_by("pk").values_list("note", flat=True)
        )
        expected = ["Subsequent example."]
        if retained == "review":
            expected.insert(0, "Initial example.")
        assert list(notes) == expected
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_period_alone_still_refuses_reversing_0002(module_on, lead, team):
    """A document with a review period and no version: documents 0003 reverses (no answer is
    recorded) and 0002 refuses, leaving both migrations applied after the refused run."""
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    document = new_document(lead, team)
    set_period(lead, document, 12)
    try:
        with pytest.raises(DatabaseError, match="0002 cannot be reversed"):
            MigrationExecutor(connection).migrate(PREVIOUS)
        assert Document.objects.values_list("review_months", flat=True).get(pk=document.pk) == 12
    finally:
        MigrationExecutor(connection).migrate(latest)
    applied = MigrationExecutor(connection).recorder.applied_migrations()
    assert ADDED in applied and READING in applied


@pytest.mark.django_db
@pytest.mark.confirmation
@pytest.mark.parametrize("password_state", ["set", "unusable"])
def test_shared_signing_form_preserves_approval_wording_and_signature(
    module_on, client, lead, director, team, pdf, password_state
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    if password_state == "unusable":
        director.set_unusable_password()
        director.save(update_fields=["password"])
    client.force_login(director)
    url = reverse("documents:version-approve", args=(document.pk, version.pk))
    drawn = client.get(url)
    assert drawn.status_code == 200
    form = drawn.context["form"]
    assert form.password.help_text == (
        "Signing asks for your password each time. An approval cannot be changed or taken back."
    )
    payload = signed_submission(drawn, reason="Checked the draft version and its file.")
    blank = client.post(url, {**payload, "confirm_password": ""})
    assert blank.context["form"].errors["confirm_password"] == [
        "Enter your password to sign this approval."
    ]
    refused = client.post(url, {**payload, "confirm_password": "incorrect-example-value"})
    expected = (
        "Your account has no password to sign with, so this approval cannot be signed. "
        "Set a password on Change password first."
        if password_state == "unusable"
        else "Incorrect password."
    )
    assert refused.context["form"].errors["confirm_password"] == [expected]
    assert fresh(version).state == "in_review"
    assert not SignOff.objects.filter(
        record_type="documents.version", record_id=version.pk
    ).exists()
    if password_state == "set":
        accepted = client.post(url, {**payload, "confirm_password": PASSWORD}, follow=True)
        assert accepted.redirect_chain == [(reverse("documents:detail", args=(document.pk,)), 302)]
        assert b"Version approved. Set the day it takes effect next." in accepted.content
        approval = fresh(version).approval
        assert approval.meaning == "approved" and approval.signed_by_id == director.pk
        assert signoffs.intact(approval)
        facts = signoffs.signed(approval)["record"]
        assert facts == services.signed_facts(document, version)
        assert set(facts) == {"document", "version"}
    assert not Review.objects.filter(document=document).exists()


@pytest.mark.django_db
def test_empty_seed_pairs_each_signed_review_with_its_audited_period(monkeypatch):
    assert not demo.nonempty_tables()
    monkeypatch.setenv("DEMO_PASSWORD", str(uuid4()))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", str(uuid4()))
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    call_command("seed_demo", verbosity=0, stdout=StringIO(), stderr=StringIO())
    assert demo.is_sealed(Lab.objects.get(pk=1))
    assert Document.objects.count() == 6
    assert Document.objects.get(number="CLI-DESK-001").review_months is None
    periods = AuditEvent.objects.filter(action="document.review_period_set")
    reviews = AuditEvent.objects.filter(action="document.reviewed")
    assert periods.count() == 3 and reviews.count() == 2
    expected = {"SOP-CHEM-012": 24, "POL-PRIV-001": 12}
    assert set(Review.objects.values_list("document__number", flat=True)) == expected.keys()
    for row in Review.objects.select_related("sign_off", "document", "version"):
        event = reviews.get(object_id=str(row.document_id))
        period = periods.get(object_id=str(row.document_id))
        assert period.reason.strip() and period.actor.username == "demo_supervisor"
        assert period.after == {"review_months": expected[row.document.number]}
        assert event.actor.username == row.sign_off.signer_username == "demo_technical"
        assert event.after["review"] == row.pk
        assert event.after["sign_off"] == row.sign_off_id
        assert event.after["checksum"] == row.sign_off.checksum
        assert event.after["reviewed_on"] == row.reviewed_on.isoformat()
        assert signoffs.intact(row.sign_off)
        assert row.sign_off.record_id == row.version_id
        assert signoffs.signed(row.sign_off)["record"]["review"] == {
            "note": row.note,
            "outcome": "revision_needed",
            "review_months": expected[row.document.number],
        }
        assert row.version.label == "1" and row.note.strip()
