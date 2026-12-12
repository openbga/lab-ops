"""Shared classification labels survive retirement without enabling new assignments."""

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command

from locations import quality
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

pytestmark = pytest.mark.django_db


def test_retired_laboratory_stays_filterable_but_cannot_be_assigned_to_a_new_record():
    laboratory = PerformingLaboratory.objects.create(code="HILL", name="Hill laboratory")
    field = quality.laboratory_field()
    assert field.clean(str(laboratory.pk)) == laboratory and field.clean("") is None
    PerformingLaboratory.objects.filter(pk=laboratory.pk).update(is_active=False)
    with pytest.raises(ValidationError):
        field.clean(str(laboratory.pk))
    with pytest.raises(ValidationError):
        quality.resolve_laboratory(laboratory)
    quality.include_current(field, laboratory.pk)
    assert field.clean(str(laboratory.pk)) == laboratory
    assert quality.resolve_laboratory(quality.UNCHANGED, current_id=laboratory.pk) == laboratory
    assert quality.resolve_laboratory(None, current_id=laboratory.pk) is None
    assert quality.laboratory_filter().clean(str(laboratory.pk)) == str(laboratory.pk)
    assert quality.laboratory_filter().clean("organization") == quality.ORGANIZATION
    with pytest.raises(ValidationError):
        quality.laboratory_filter().clean("unknown")


def test_fresh_demonstration_includes_both_scopes_and_keeps_them_on_rerun(monkeypatch):
    from documents.models import Document
    from internal_audits.models import Audit, ProgrammeItem
    from nonconformance.models import Nonconformance

    monkeypatch.setenv("DEMO_PASSWORD", "example-for-local-tests-only")
    call_command("seed_demo", verbosity=0)
    records = (Document, Nonconformance, ProgrammeItem, Audit)
    before = {}
    for model in records:
        by_id = dict(model.objects.values_list("pk", "laboratory_id"))
        assert set(by_id.values()) == {None, INITIAL_LABORATORY_ID}, model
        before[model] = by_id
    call_command("seed_demo", verbosity=0)
    for model in records:
        assert dict(model.objects.values_list("pk", "laboratory_id")) == before[model]
