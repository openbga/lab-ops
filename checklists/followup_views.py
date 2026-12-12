"""Explicit openings from a single failed result. Return to the run even after routing."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404
from django.urls import path

from core.modules import module_view
from locations.quality import active_laboratory
from taxonomy import terms

from . import followups
from .followup_forms import NonconformanceForm, TicketForm
from .models import Outcome
from .views import _edit, _run, form_methods


@login_required
@form_methods
def follow_up(request, pk, result_id, *, ticket):
    def draw(actor, data):
        run = _run(actor, pk)
        result = get_object_or_404(run.results, pk=result_id, outcome=Outcome.FAILED)
        available = followups.available(run).filter(pk=result_id).exists()
        initial = {"expected_revision": run.revision}
        if ticket:
            form = TicketForm(data, initial=initial)
        else:
            initial["laboratory"] = active_laboratory(run.template)
            form = NonconformanceForm(data, initial=initial)
        no_categories = ticket and not form.has_categories
        return {
            "title": "Open ticket" if ticket else "Raise nonconformance",
            "template": "checklists/followups/form.html",
            "form": form,
            "record": run,
            "item": run.template.items[result.position - 1],
            "ticket": ticket,
            "no_categories": no_categories,
            "blocked": "" if available else followups.UNAVAILABLE,
            "no_submit": not available or no_categories,
        }

    def save(actor, run, **data):
        if ticket:
            return followups.open_ticket(
                actor=actor,
                run=run,
                result_id=result_id,
                category_id=data.pop("category"),
                drawn_terms=request.POST.get(terms.FIELD),
                **data,
            )
        return followups.open_nonconformance(actor=actor, run=run, result_id=result_id, **data)

    return _edit(request, draw, save, "Ticket opened." if ticket else "Nonconformance raised.")


page = module_view("checklists")
result = "<int:pk>/results/<int:result_id>/"
followup_urls = [
    path(result + "ticket/", page(follow_up), {"ticket": True}, name="ticket"),
    path(
        result + "nonconformance/",
        page(module_view("nonconformance")(follow_up)),
        {"ticket": False},
        name="nonconformance",
    ),
]
