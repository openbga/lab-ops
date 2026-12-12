"""Open one ordinary desk ticket for an outstanding acknowledgement."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.acting import hold_actor, share_access
from clients.models import ClientSite
from core.audit import record_event
from core.concurrency import one_reading, reading_account
from core.forms import StyledForm
from desk.models import Channel, EntryKind
from desk.portal_scope import portal_sites
from desk.selectors import staff_requests
from desk.services import create_request
from taxonomy import terms
from taxonomy.services import offered_categories

from . import selectors
from .models import FollowUp, Notice, Recipient

UNAVAILABLE = "A new follow-up ticket is unavailable for this recipient. Review the notice."


def _pending():
    return selectors.eligible_recipients().filter(
        notice__requires_acknowledgement=True,
        acknowledgement__isnull=True,
        follow_up__isnull=True,
    )


def prepare_follow_ups(actor, recipients):
    """For one authorized page of recipients. A hidden ticket still prevents a second one."""
    selectors.require_manager(actor)
    ids = [row.pk for row in recipients]
    pending = set(_pending().filter(pk__in=ids).values_list("pk", flat=True))
    linked = dict(
        FollowUp.objects.filter(recipient_id__in=ids).values_list("recipient_id", "ticket_id")
    )
    visible = staff_requests(actor).only("number").in_bulk(linked.values())
    for row in recipients:
        row.can_follow_up = row.pk in pending
        row.visible_ticket = visible.get(linked.get(row.pk))


def _sites(recipient):
    return portal_sites(recipient.user).filter(
        client_id=recipient.client_id, pk__in=recipient.site_ids
    )


@transaction.atomic
def create_follow_up(*, actor, recipient_pk, category_id, drawn_terms, site_id=None):
    selectors.require_manager(actor)
    recipient = get_object_or_404(Recipient, pk=recipient_pk)
    share_access([actor.pk, recipient.user_id])
    actor = hold_actor(actor)
    selectors.require_manager(actor)
    # Serialize with acknowledgement, withdrawal and any other follow-up for this recipient.
    notice = Notice.objects.select_for_update().get(pk=recipient.notice_id)
    selectors.hold_recipient(recipient)
    if not _pending().filter(pk=recipient.pk).exists():
        raise ValidationError(UNAVAILABLE)
    site = None
    if recipient.site_ids or site_id is not None:
        site = _sites(recipient).filter(pk=site_id).first()
        if site is None:
            raise ValidationError({"site": "Choose a current site covered by the notice."})
    category = offered_categories(user=actor).filter(pk=category_id).first()
    if category is None:
        raise ValidationError({"category": "Choose an available ticket category."})
    ticket = create_request(
        actor=actor,
        client=recipient.client,
        site=site,
        category=category,
        drawn_terms=drawn_terms or "",
        channel=Channel.INTERNAL,
        subject="Client notice follow-up",
        first_entry_kind=EntryKind.NOTE,
        first_entry_body=(
            f"Follow up on {notice.number} for portal account {recipient.user_id}. "
            "No acknowledgement was recorded when this ticket was opened."
        ),
    )
    # Intake can wait for category and routing changes, even across a date boundary.
    selectors.require_manager(actor)
    if not selectors.is_eligible(recipient):
        raise ValidationError(UNAVAILABLE)
    link = FollowUp.objects.create(recipient=recipient, ticket=ticket, created_by=actor)
    record_event(
        actor=actor,
        action="client_notices.follow_up_created",
        obj=notice,
        after={"follow_up_id": link.pk, "ticket_id": ticket.pk, "recipient_id": recipient.pk},
    )
    return ticket


def _category_label(category):
    parts = [category.parent.name, category.name]
    if category.is_restricted:
        parts.append("Restricted")
    if category.is_complaint:
        parts.append("Complaint")
    parts.append(category.get_default_priority_display())
    if category.default_team:
        parts.append(category.default_team.name)
    return " · ".join(parts)


class FollowUpForm(StyledForm, forms.Form):
    site = forms.ModelChoiceField(queryset=ClientSite.objects.none(), empty_label="Choose a site")
    category = forms.TypedChoiceField(
        coerce=int,
        help_text="The category sets the ticket’s visibility, priority and routing.",
    )

    def __init__(self, *args, actor, recipient, **kwargs):
        super().__init__(*args, **kwargs)
        categories = list(offered_categories(user=actor).select_related("default_team"))
        self.fields["category"].choices = [
            ("", "Choose a category"),
            *((category.pk, _category_label(category)) for category in categories),
        ]
        self.has_categories = bool(categories)
        self.category_terms = forms.HiddenInput().render(terms.FIELD, terms.drawn(categories))
        if recipient.site_ids:
            sites = _sites(recipient).select_related("client")
            self.fields["site"].queryset = sites
            self.fields["site"].label_from_instance = selectors.site_target_label
            if sites.count() == 1:
                self.initial["site"] = sites.first()
        else:
            del self.fields["site"]


def _read_form(request, recipient_pk):
    actor = reading_account(request)
    selectors.require_manager(actor)
    recipient = get_object_or_404(
        Recipient.objects.select_related("notice", "user", "client"), pk=recipient_pk
    )
    url = reverse("client_notices:detail", args=[recipient.notice_id])
    if not _pending().filter(pk=recipient.pk).exists():
        messages.info(request, UNAVAILABLE)
        return recipient, url, None
    data = request.POST if request.method == "POST" else None
    return recipient, url, FollowUpForm(data, actor=actor, recipient=recipient)


@never_cache
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def follow_up(request, recipient_pk):
    with one_reading():
        recipient, url, form = _read_form(request, recipient_pk)
        if form is None:
            return redirect(url)
        if not form.is_valid():
            return _page(request, form, recipient, url)
    try:
        ticket = create_follow_up(
            actor=request.user,
            recipient_pk=recipient.pk,
            category_id=form.cleaned_data["category"],
            drawn_terms=request.POST.get(terms.FIELD),
            site_id=getattr(form.cleaned_data.get("site"), "pk", None),
        )
    except ValidationError as exc:
        with one_reading():
            recipient, url, form = _read_form(request, recipient_pk)
            if form is None:
                return redirect(url)
            form.is_valid()
            if hasattr(exc, "message_dict"):
                for field, errors in exc.message_dict.items():
                    form.add_error(field if field in form.fields else None, errors)
            else:
                form.add_error(None, exc)
            return _page(request, form, recipient, url)
    messages.success(request, "Follow-up ticket created.")
    with one_reading():
        actor = reading_account(request)
        selectors.require_manager(actor)
        if staff_requests(actor).filter(pk=ticket.pk).exists():
            return redirect("desk:request-detail", pk=ticket.pk)
    return redirect(url)


def _page(request, form, recipient, url):
    title = "New follow-up ticket"
    return render(
        request,
        "client_notices/follow_up.html",
        {
            "page_title": title,
            "not_available": not form.has_categories,
            "form": form,
            "recipient": recipient,
            "cancel_url": url,
            "crumbs": [
                ("Client notices", reverse("client_notices:list")),
                (recipient.notice.number, url),
                (title, None),
            ],
        },
    )
