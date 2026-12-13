"""Staff updates to a ticket's order, with quantities bound to the items shown."""

from decimal import Decimal

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.concurrency import one_reading, reading_account
from core.forms import REASON_HELP

from . import views as desk
from .forms import RevisionForm, ticket_revision
from .fulfilment import QUANTITIES, change_fulfilment, staff_fulfilment
from .models import FulfilmentStatus

REVIEW_ORDER = "The order changed. Return to the ticket and review the current items."


class FulfilmentForm(RevisionForm):
    order_token = forms.CharField(
        widget=forms.HiddenInput, error_messages={"required": REVIEW_ORDER}
    )
    status = forms.ChoiceField(
        label="Fulfilment action",
        error_messages={"invalid_choice": "Choose an available fulfilment action."},
    )
    reason = forms.CharField(
        help_text="Only staff can see the reason. " + REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, data, *, state, initial):
        super().__init__(data, initial=initial)
        self.quantity_names = []
        if state and state.can_fill:
            for line in state.lines:
                self.quantity_names.append(line.input_name)
                detail = f"Requested {line.requested}."
                if line.supplied is not None:
                    detail += f" Supplied {line.supplied}. Remaining {line.remaining}."
                if line.excess:
                    detail += (
                        f" Earlier supplies exceed the corrected request by {line.excess}."
                        " Leave this item blank if the supplied total is accurate."
                    )
                self.fields[line.input_name] = forms.RegexField(
                    regex=r"\A[0-9]{1,4}\Z",
                    required=False,
                    label=line.label,
                    help_text=detail,
                    error_messages={"invalid": "Enter a whole number from 0 to 9999."},
                    widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": line.unit}),
                )
        if state and state.needs_review:
            self.fields["reviewed"] = forms.BooleanField(
                label="I checked earlier supplies against the corrected order."
            )
        self.order_fields(["status", *self.quantity_names, "reviewed", "reason"])
        self.set_state(state)

    def set_state(self, state):
        self.state = state
        # A stale submission can outlive the order itself. Keep the selected
        # status and reason visible for reference, with no further save action.
        self.outdated = state is None or self["order_token"].value() != state.token
        choices = (
            state.choices
            if not self.outdated
            else [
                *FulfilmentStatus.choices,
                *((option.value, option.label) for option in QUANTITIES),
            ]
        )
        self.fields["status"].choices = [("", "Choose an action"), *choices]
        if self.outdated:
            visible = {line.input_name for line in state.lines} if state else set()
            self.unsaved_quantities = [
                self[name] for name in self.quantity_names if name in visible and self[name].value()
            ]
            for field in self.unsaved_quantities:
                field.field.widget.attrs["readonly"] = True
            self.fields["status"].widget.attrs["disabled"] = True
            self.fields["reason"].widget.attrs["readonly"] = True
            self.fields["reason"].help_text = "You can copy this reason before leaving."

    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(
            len(self.data.getlist(name)) > 1 for name in self.fields
        ):
            raise forms.ValidationError("Submit one value per field.")
        if self.outdated:
            raise forms.ValidationError(REVIEW_ORDER)
        if any(key.startswith("quantity_") and key not in self.fields for key in self.data):
            raise forms.ValidationError("Enter quantities only for the current items.")
        data["quantities"] = {
            name: Decimal(amount)
            for name in self.quantity_names
            if (amount := data.pop(name, None))
        }
        return data


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def request_fulfilment(request, pk):
    def read():
        actor = reading_account(request)
        ticket = desk._request_or_404(actor, pk)
        state = staff_fulfilment(actor=actor, request=ticket)
        if not desk._posted_earlier(request, ticket):
            if state is None:
                raise Http404
            if not state.can_edit:
                raise PermissionDenied
        return ticket, state

    def reread():
        with one_reading():
            current, state = read()
            form.set_state(state)
            return current

    def apply(data):
        change_fulfilment(actor=request.user, request=ticket, **data)
        return "Fulfilment updated."

    def show():
        return desk._action_form(
            request,
            ticket,
            form,
            title="Update fulfilment",
            submit_label="Update fulfilment",
            apply=apply,
            reread=reread,
            template="desk/request_fulfilment.html",
        )

    with one_reading():
        ticket, state = read()
        # A setup change can alter the visible items without changing the ticket revision.
        form = FulfilmentForm(
            request.POST if request.method == "POST" else None,
            state=state,
            initial={
                "expected_revision": ticket_revision(request, ticket),
                "order_token": request.GET.get("order", state.token if state else ""),
            },
        )
        if not form.is_valid():
            return show()
    return show()
