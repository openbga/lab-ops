"""Record or correct an outcome from an ordinary staff ticket."""

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.concurrency import one_reading, reading_account
from core.forms import REASON_HELP
from core.models import AccessKind
from desk import views as desk
from desk.forms import RevisionForm, ticket_revision

from .models import PickupStatus
from .outcomes import record_outcome, staff_pickup


class OutcomeForm(RevisionForm):
    status = forms.ChoiceField(label="Outcome")
    reason = forms.CharField(
        max_length=2000,
        help_text="Only staff can see the reason. " + REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, data, *, pickup, initial):
        super().__init__(data, initial=initial)
        self.pickup = pickup
        # Preserve the submitted choice if another reader just saved the same outcome.
        self.fields["status"].choices = [("", "Choose an outcome")] + [
            (value, label)
            for value, label in PickupStatus.choices
            if value != pickup.summary.status or self.data.get("status") == value
        ]

    def clean(self):
        data = super().clean()
        if hasattr(self.data, "getlist") and any(
            len(self.data.getlist(name)) > 1 for name in self.fields
        ):
            raise forms.ValidationError("Submit one value per field.")
        return data


@transaction.non_atomic_requests
@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def outcome(request, pk):
    def read():
        actor = reading_account(request)
        ticket = desk._request_or_404(actor, pk)
        pickup = staff_pickup(actor=actor, ticket=ticket, history=True)
        if not pickup:
            raise Http404
        return ticket, pickup

    def reread():
        with one_reading():
            current, form.pickup = read()
            return current

    def apply(data):
        record_outcome(actor=request.user, ticket=ticket, **data)
        return "Pickup recorded."

    def show():
        return desk._action_form(
            request,
            ticket,
            form,
            title="Record pickup",
            submit_label="Record pickup",
            apply=apply,
            reread=reread,
            template="pickups/outcome.html",
            access_kind=AccessKind.TICKET,
        )

    with one_reading():
        ticket, pickup = read()
        form = OutcomeForm(
            request.POST if request.method == "POST" else None,
            pickup=pickup,
            initial={"expected_revision": ticket_revision(request, ticket)},
        )
        if not form.is_valid():
            return show()
    return show()
