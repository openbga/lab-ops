"""The seed's create-only option and the ordinary examined-record form."""

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditEvent
from internal_audits import services
from internal_audits.models import Audit, ExaminedRecord
from internal_audits.tests.conftest import fresh, go
from internal_audits.tests.test_examined import record_args
from internal_audits.tests.test_examined_pages import open_form
from internal_audits.tests.test_pages import url
from links.models import ExternalRecordLink
from links.services import quality_reference

pytestmark = pytest.mark.django_db


def saved_state():
    return [
        list(model.objects.order_by("pk").values())
        for model in (ExternalRecordLink, ExaminedRecord, AuditEvent, Audit)
    ]


def test_create_only_refuses_an_existing_key_and_the_ordinary_form_still_reuses_it(
    running, lis, aud, sup, client
):
    args = record_args(lis)
    original, created = quality_reference(
        sup,
        system=lis,
        record_type=args["record_type"],
        identifier=args["identifier"],
        display_label="Local order label",
    )
    assert created
    before = saved_state()
    with pytest.raises(ValidationError) as refusal:
        go(
            services.link_examined_record,
            aud,
            running,
            **args,
            only_new=True,
            reason="Cite the external evidence.",
        )
    assert "identifier" in refusal.value.message_dict
    assert saved_state() == before

    drawn = open_form(client, aud, "examined-record", running.pk)
    response = client.post(url("examined-record", running.pk), {**drawn, **args, "system": lis.pk})
    assert response.status_code == 302
    row = ExaminedRecord.objects.get(audit=running)
    assert (row.link_id, row.added_by_id, row.note) == (original.pk, aud.pk, args["note"])
    assert (row.link.created_by_id, row.link.display_label) == (sup.pk, "Local order label")
    assert fresh(running).revision == running.revision + 1
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1
    assert AuditEvent.objects.filter(action="internal_audit.examined_added").count() == 1


def test_late_refusal_rolls_back_even_the_new_link_and_its_event(running, lis, aud, monkeypatch):
    args = record_args(lis)
    before = saved_state()
    event = services._event

    def refuse_after_event(actor, action, audit, **kwargs):
        event(actor, action, audit, **kwargs)
        assert action == "internal_audit.examined_added"
        assert ExaminedRecord.objects.get(audit=audit).link.identifier == args["identifier"]
        assert AuditEvent.objects.filter(action="external_link.created").count() == 1
        assert fresh(audit).revision == running.revision + 1
        raise ValidationError("Synthetic refusal at the end of the change.")

    with monkeypatch.context() as patch:
        patch.setattr(services, "_event", refuse_after_event)
        with pytest.raises(ValidationError, match="Synthetic refusal"):
            go(
                services.link_examined_record,
                aud,
                running,
                **args,
                only_new=True,
                reason="Cite the external evidence.",
            )
    assert saved_state() == before

    row = go(
        services.link_examined_record,
        aud,
        running,
        **args,
        only_new=True,
        reason="Cite the external evidence.",
    )
    assert (row.link.identifier, row.added_by_id) == (args["identifier"], aud.pk)
    assert fresh(running).revision == running.revision + 1
    assert AuditEvent.objects.filter(action="external_link.created").count() == 1
    assert AuditEvent.objects.filter(action="internal_audit.examined_added").count() == 1
