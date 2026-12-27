"""The request form service stores typed answers in a stable, displayable form."""

import datetime as dt
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from request_forms.kinds import form_field, normalize
from request_forms.models import CatalogItem, FieldKind, TemplateField


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        (FieldKind.SHORT_TEXT, "  Label  ", "Label"),
        (FieldKind.LONG_TEXT, "  ", None),
        (FieldKind.NUMBER, Decimal("10.1200"), "10.12"),
        (FieldKind.DATE, "2028-02-29", "2028-02-29"),
        (FieldKind.DATETIME, dt.datetime(2026, 1, 1, 4, 30, tzinfo=dt.UTC), "2025-12-31 23:30"),
        (FieldKind.TIME, dt.time(7, 5, 31), "07:05"),
        (FieldKind.CHOICE, "Blue", "Blue"),
        (FieldKind.MULTIPLE_CHOICE, ["Red", "Blue", "Red"], ["Blue", "Red"]),
        (FieldKind.YES_NO, False, False),
        (FieldKind.YES_NO, "no", False),
        (FieldKind.YES_NO, "yes", True),
        (FieldKind.CONFIRMATION, True, True),
        (FieldKind.CONFIRMATION, False, None),
    ],
)
def test_normalized_answers(kind, value, expected):
    field = TemplateField(kind=kind, whole_number=False, choices=["Blue", "Red"])
    with timezone.override("America/New_York"):
        assert normalize(field, value) == expected


@pytest.mark.parametrize(
    ("whole", "limit", "outside"),
    [
        (True, "99999999999999", "100000000000000"),
        (False, "9999999999.9999", "10000000000"),
        (False, "0.0001", "0.00001"),
        (False, "1.2345", "1234567890.12345"),
    ],
)
def test_number_precision_matches_the_form(whole, limit, outside):
    field = TemplateField(kind=FieldKind.NUMBER, whole_number=whole)
    control = form_field(field)
    assert normalize(field, control.clean(limit)) == limit
    with pytest.raises(ValidationError):
        control.clean(outside)
    with pytest.raises(ValidationError) as error:
        normalize(field, outside)
    assert outside not in str(error.value)


@pytest.mark.parametrize("kind", FieldKind)
def test_empty_answers_are_distinct_from_headings(kind):
    field = TemplateField(kind=kind)
    for value in (None, ""):
        if kind == FieldKind.HEADING:
            with pytest.raises(ValidationError):
                normalize(field, value)
        else:
            assert normalize(field, value) is None


@pytest.mark.parametrize("kind", [FieldKind.YES_NO, FieldKind.CONFIRMATION])
@pytest.mark.parametrize("value", [0, 1])
def test_numbers_do_not_answer_boolean_questions(kind, value):
    with pytest.raises(ValidationError):
        normalize(TemplateField(kind=kind), value)


@pytest.mark.parametrize(
    "kind", [FieldKind.NUMBER, FieldKind.DATE, FieldKind.DATETIME, FieldKind.TIME]
)
def test_invalid_values_stay_out_of_error_messages(kind):
    with pytest.raises(ValidationError) as error:
        normalize(TemplateField(kind=kind), "private example")
    assert "private example" not in str(error.value)


@pytest.mark.parametrize("answer", [8, True, {"Blue": 1}, "Blue"])
def test_multiple_choice_requires_a_collection_of_choices(answer):
    field = TemplateField(kind=FieldKind.MULTIPLE_CHOICE, choices=["Blue"])
    with pytest.raises(ValidationError, match="Choose from the options"):
        normalize(field, answer)


@pytest.mark.parametrize("key", [True, 1.5, Decimal("1.7"), "unknown", "01", "1.0"])
def test_catalog_ids_cannot_be_coerced_to_a_different_item(key):
    field = TemplateField(kind=FieldKind.ITEMS)
    items = {1: CatalogItem(pk=1, name="Bottle")}
    with pytest.raises(ValidationError, match="Choose items from the list"):
        normalize(field, {key: 2}, items=items)


def test_catalog_answers_keep_the_catalog_order_and_one_quantity_per_item():
    field = TemplateField(kind=FieldKind.ITEMS)
    items = {
        1: CatalogItem(pk=1, name="Bottle", position=2),
        2: CatalogItem(pk=2, name="Bag", position=1),
    }
    rows = normalize(field, {"1": 1, 2: 3}, items=items)
    assert [(row["item"], row["quantity"]) for row in rows] == [(2, 3), (1, 1)]
    with pytest.raises(ValidationError, match="Give one quantity per item"):
        normalize(field, {1: 1, "1": 2}, items=items)
