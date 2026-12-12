"""Read and reconcile item snapshots on an already scoped ticket."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.db.models import F

from request_forms.models import CLIENT_SEES, FieldKind, FieldValue

from .fulfilment_models import FulfilmentLine
from .models import FulfilmentStatus

if TYPE_CHECKING:
    from .supply_stock import OrderStock

Action = FulfilmentLine.Action


@dataclass(frozen=True)
class OrderLine:
    answer_id: int
    field_id: int
    item_id: int
    label: str
    unit: str
    requested: Decimal
    supplied: Decimal | None
    stock: OrderStock | None = None

    @property
    def key(self):
        # A correction replaces an entire list. A renamed item is still that item,
        # but a case cannot be added to a count of individual boxes.
        return self.field_id, self.item_id, self.unit

    @property
    def input_name(self):
        return f"quantity_{self.answer_id}_{self.item_id}"

    @property
    def remaining(self):
        if self.supplied is not None:
            return max(Decimal(0), self.requested - self.supplied)

    @property
    def excess(self):
        if self.supplied is not None:
            return max(Decimal(0), self.supplied - self.requested)


def eligible_answers(ticket):
    """Apply both visibility rules before reading even a historical answer."""
    return FieldValue.objects.filter(
        filled_form__request=ticket,
        field__template_id=F("filled_form__template_id"),
        kind=FieldKind.ITEMS,
        field__kind=FieldKind.ITEMS,
        audience__in=CLIENT_SEES,
        field__audience__in=CLIENT_SEES,
        holds_patient_information=False,
        field__holds_patient_information=False,
    )


def _items(rows):
    for answer in rows.only("pk", "field_id", "label", "value"):
        for item in answer.value:
            code = f" ({item['code']})" if item["code"] else ""
            yield OrderLine(
                answer_id=answer.pk,
                field_id=answer.field_id,
                item_id=item["item"],
                label=f"{answer.label} · {item['name']}{code}",
                unit=item["unit"],
                requested=Decimal(item["quantity"]),
                supplied=None,
            )


def _recorded_items(ticket, records):
    """Load each permitted answer once, even when many decisions refer to it."""
    visible = eligible_answers(ticket).filter(value__isnull=False)
    records = records.filter(answer__in=visible)
    rows = visible.filter(pk__in={row.answer_id for row in records})
    items = {(line.answer_id, line.item_id): line for line in _items(rows)}
    for row in records:
        if line := items.get((row.answer_id, row.item_id)):
            yield row, replace(line, supplied=row.supplied)


def balances(ticket, answers, latest, needs_review):
    current = list(_items(eligible_answers(ticket).filter(pk__in=answers)))
    if latest and not latest.quantified:
        # A whole-order label cannot establish the previous quantity of any line.
        return current, []

    previous = {}
    if latest and needs_review:
        # Include older records too. A line removed and later reinstated still has
        # its original supply, unless staff corrected it before removal.
        records = FulfilmentLine.objects.filter(change__ticket=ticket).order_by(
            "change__ticket_revision"
        )
        for _, line in _recorded_items(ticket, records):
            previous[line.key] = line
    elif latest:
        totals = {
            (answer, item): supplied
            for answer, item, supplied in latest.lines.filter(answer_id__in=answers).values_list(
                "answer_id", "item_id", "supplied"
            )
        }
        return [
            replace(line, supplied=totals[line.answer_id, line.item_id]) for line in current
        ], []

    lines = []
    for line in current:
        prior = previous.pop(line.key, None)
        lines.append(replace(line, supplied=prior.supplied if prior else Decimal(0)))
    return lines, [line for line in previous.values() if line.supplied]


def describe_changes(ticket, events):
    records = (
        FulfilmentLine.objects.filter(change__ticket=ticket, change_id__in=events)
        .exclude(action=Action.STATUS)
        .order_by("pk")
    )
    for row, line in _recorded_items(ticket, records):
        if row.previous == row.supplied and row.action != Action.REVIEW:
            continue
        unit = f" {line.unit}" if line.unit else ""
        previous = f"{row.previous}{unit}" if row.previous is not None else "Not recorded"
        label = f"{row.get_action_display()} · {line.label}"
        events[row.change_id].changes.append((label, previous, f"{row.supplied}{unit}"))


def apply_quantities(lines, action, quantities):
    """Supply adds increments, correction replaces totals. Reject the full submission
    if a single quantity is invalid, including overdelivery after an order reduction."""
    if not isinstance(quantities, dict) or quantities.keys() - {line.input_name for line in lines}:
        raise ValidationError("Enter quantities only for the current items.")
    if action in (Action.STATUS, Action.REVIEW) and quantities:
        raise ValidationError("Leave quantities blank for this action.")
    if action == Action.STATUS:
        return [line.supplied for line in lines], None
    totals, errors = [], {}
    changed = False
    for line in lines:
        name = line.input_name
        supplied = line.supplied
        if name in quantities:
            amount = quantities[name]
            # A reduced order can have a genuine earlier excess. Leave it intact
            # or correct it downwards, but never increase that excess.
            limit = line.supplied if action == Action.CORRECT and line.excess else line.requested
            if (
                type(amount) not in (int, Decimal)
                or not Decimal(amount).is_finite()
                or not (0 <= amount <= limit and amount == int(amount))
            ):
                errors[name] = f"Enter a whole number from 0 to {limit}."
                continue
            if action == Action.SUPPLY and amount > line.remaining:
                errors[name] = f"Only {line.remaining} remaining. Enter no more than that."
                continue
            supplied = Decimal(amount) if action == Action.CORRECT else supplied + amount
        if supplied is None:
            errors[name] = "Enter the confirmed total, including zero if none were supplied."
            continue
        totals.append(supplied)
        changed |= supplied != line.supplied
    if errors:
        raise ValidationError(errors)
    if not changed and action != Action.REVIEW:
        raise ValidationError("Enter a quantity to supply or a changed total.")
    if not any(totals):
        status = FulfilmentStatus.REQUESTED
    elif all(total >= line.requested for line, total in zip(lines, totals, strict=True)):
        status = FulfilmentStatus.FILLED
    else:
        status = FulfilmentStatus.PARTLY_FILLED
    return totals, status
