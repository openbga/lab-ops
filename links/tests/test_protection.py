"""Person link protection uses synthetic deployment keys and opaque source identifiers."""

import pytest
from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from core import protection
from core.models import AuditEvent
from links.access import request_link_rows
from links.models import ExternalRecordLink
from links.protection import reencrypt
from links.services import (
    add_link,
    remove_link,
    request_ids_for_identifier,
    reveal_person_key,
    search_person_key,
    update_link,
)

from .conftest import PATIENT_KEY

FIRST = {"first": b"A" * 32}
NEXT = {"next": b"B" * 32}


def stored(link):
    return ExternalRecordLink.objects.values_list("identifier", "encrypted_person_key").get(
        pk=link.pk
    )


def test_search_reuse_and_reveal_only_in_scope(
    settings, agent, holder, quality_member, lis, restricted, make_request, monkeypatch
):
    settings.DATA_ENCRYPTION_KEYS = FIRST
    ticket = make_request()
    hidden = make_request(category_=restricted)
    details = dict(system=lis, record_type="patient", identifier=PATIENT_KEY)
    with CaptureQueriesContext(connection) as queries:
        attachment, created = add_link(actor=holder, request_id=ticket.pk, **details)
        assert created
        same, created = add_link(actor=quality_member, request_id=hidden.pk, **details)
        assert not created and same.link_id == attachment.link_id
        assert search_person_key(actor=holder, key=PATIENT_KEY) == [ticket.pk]
        assert search_person_key(actor=holder, key=PATIENT_KEY.lower()) == []
    assert all(PATIENT_KEY not in row["sql"] for row in queries)
    digest, encrypted = stored(attachment.link)
    assert digest == protection.digest(PATIENT_KEY, purpose="person-key")
    assert protection.current_key(encrypted) and PATIENT_KEY not in encrypted
    assert request_ids_for_identifier(holder, PATIENT_KEY) == []
    assert request_ids_for_identifier(holder, digest) == []
    revealed = reveal_person_key(actor=holder, attachment_id=attachment.pk)
    assert revealed.identifier == PATIENT_KEY
    revealed.save()
    assert stored(revealed) == (digest, encrypted)
    assert PATIENT_KEY not in str(list(AuditEvent.objects.values("before", "after")))
    with monkeypatch.context() as context:
        context.setattr(protection, "reveal", lambda *a, **kw: pytest.fail("unexpected reveal"))
        rows, _ = request_link_rows(ticket, may_see_person=False)
        assert rows[0].placeholder and not rows[0].identifier
        with pytest.raises(PermissionDenied):
            reveal_person_key(actor=agent, attachment_id=attachment.pk)
        assert search_person_key(actor=holder, key=PATIENT_KEY) == [ticket.pk]
    remove_link(actor=holder, attachment_id=attachment.pk, reason_code="wrong_person")
    assert search_person_key(actor=holder, key=PATIENT_KEY) == []


def test_label_correction_checks_actual_key(settings, holder, lis, service_request):
    settings.DATA_ENCRYPTION_KEYS = FIRST
    attachment, _ = add_link(
        actor=holder,
        request_id=service_request.pk,
        system=lis,
        record_type="donor",
        identifier=PATIENT_KEY,
    )
    before = stored(attachment.link)
    edit = dict(actor=holder, link_id=attachment.link_id, expected_revision=1, reason_code="other")
    with pytest.raises(ValidationError, match="whole key"):
        update_link(display_label=PATIENT_KEY, **edit)
    updated = update_link(display_label="Donor alias Heron", **edit)
    assert updated.revision == 2 and stored(updated) == before


def test_model_and_bulk_writes_keep_limits_and_natural_key(settings, holder, lis):
    settings.DATA_ENCRYPTION_KEYS = FIRST
    key = "🧪" * 200
    person = dict(
        system=lis,
        record_type="participant",
        is_person=True,
        display_label="Alias",
        created_by=holder,
    )
    link = ExternalRecordLink.objects.create(identifier=key, **person)
    assert key not in str(stored(link)) and link.person_key() == key
    with pytest.raises(IntegrityError), transaction.atomic():
        ExternalRecordLink.objects.create(identifier=key, **person)
    with pytest.raises(ValidationError):
        ExternalRecordLink.objects.create(identifier=key + "1", **person)
    other = ExternalRecordLink(identifier=key, identifier_scheme="second", **person)
    ExternalRecordLink.objects.bulk_create([other])
    assert stored(other)[0] == stored(link)[0]
    assert stored(other)[1] != stored(link)[1]
    assert other.person_key() == key
    with pytest.raises(ValueError):
        ExternalRecordLink.objects.filter(pk=link.pk).update(identifier=PATIENT_KEY)


def test_existing_and_removed_links_rotate_without_changing_history(
    settings, holder, lis, make_request, person
):
    remove_link(actor=holder, attachment_id=person.pk, reason_code="wrong_person")
    key = "labops:v1:synthetic:opaque"
    current, _ = add_link(
        actor=holder,
        request_id=make_request().pk,
        system=lis,
        record_type="patient",
        identifier=key,
    )
    ordinary, _ = add_link(
        actor=holder,
        request_id=current.request_id,
        system=lis,
        record_type="order",
        identifier="TEST-Order",
    )
    originals = AuditEvent.objects.exclude(
        action__in=["external_link.person_searched", "external_link.person_revealed"]
    ).order_by("pk")
    events = list(originals.values())
    settings.DATA_ENCRYPTION_KEYS = FIRST
    assert reencrypt(apps, connection) == 2
    before = stored(current.link)
    assert search_person_key(actor=holder, key=key) == [current.request_id]
    settings.DATA_ENCRYPTION_KEYS = NEXT | FIRST
    assert reencrypt(apps, connection) == 2
    assert reencrypt(apps, connection) == 0
    settings.DATA_ENCRYPTION_KEYS = NEXT
    after = stored(current.link)
    assert after[0] != before[0] and after[1] != before[1]
    assert protection.current_key(after[1])
    assert reveal_person_key(actor=holder, attachment_id=current.pk).identifier == key
    assert search_person_key(actor=holder, key=key) == [current.request_id]
    person.link.refresh_from_db()
    assert person.link.person_key() == PATIENT_KEY
    assert stored(ordinary.link) == ("TEST-Order", "")
    assert request_ids_for_identifier(holder, "test-order") == [current.request_id]
    assert list(originals.values()) == events


def test_missing_key_refuses_reveal_and_digest_search(settings, holder, lis, service_request):
    settings.DATA_ENCRYPTION_KEYS = FIRST
    attachment, _ = add_link(
        actor=holder,
        system=lis,
        record_type="patient",
        request_id=service_request.pk,
        identifier=PATIENT_KEY,
    )
    digest, _ = stored(attachment.link)
    settings.DATA_ENCRYPTION_KEYS = {}
    assert search_person_key(actor=holder, key=digest) == []
    with pytest.raises(protection.ProtectionError):
        reveal_person_key(actor=holder, attachment_id=attachment.pk)
    assert not AuditEvent.objects.filter(action="external_link.person_revealed").exists()
