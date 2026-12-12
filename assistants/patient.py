"""One named disclosure on one ordinary staff ticket, in the caller's transaction."""

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist, PermissionDenied
from django.db.models import Q
from django.views.decorators.debug import sensitive_variables

from core.audit import record_event
from desk.emergency import hold_ticket
from desk.services import current_staff
from jobs.locks import share_lock
from links.models import ExternalRecordLink, LinkAttachment
from request_forms import kinds
from request_forms.models import FieldValue, TemplateField
from request_forms.selectors import may_see_patient_information

from .models import Disclosure
from .schema import Context, Result, Unavailable
from .ticket_tools import staff_tickets


def _answer(ticket, key):
    # Match only a field name, never its contents. The ticket lock orders
    # corrections. The field definition may change independently of the ticket.
    answers = FieldValue.objects.filter(
        Q(holds_patient_information=True) | Q(field__holds_patient_information=True),
        filled_form__request=ticket,
        superseded_at=None,
        key=key,
        field__key=key,
    )
    pk, field_id = answers.values_list("pk", "field_id").get()
    share_lock(FieldValue, [pk])
    share_lock(TemplateField, [field_id])
    return (
        answers.select_related("filled_form")
        .only("kind", "value", "key", "filled_form__request_id")
        .get(pk=pk)
    )


def _person_key(ticket, key):
    links = LinkAttachment.objects.filter(
        request=ticket, removed_at=None, is_person=True, link__is_person=True, link__system__key=key
    )
    pk, link_id = links.values_list("pk", "link_id").get()
    share_lock(LinkAttachment, [pk])
    share_lock(ExternalRecordLink, [link_id])
    return (
        links.select_related("link")
        .only("link__identifier", "link__encrypted_person_key")
        .get(pk=pk)
    )


@sensitive_variables()
def read_value(context: Context, arguments: dict) -> Result:
    """Authorization already holds the account, policy and approved connection.

    hold_ticket only locks and rechecks the supplied scope. Here that scope
    excludes restricted categories and never includes an emergency grant.
    """
    if not context.connection_id or Disclosure.PATIENT not in context.classes:
        raise Unavailable()
    if not may_see_patient_information(context.user):
        raise Unavailable()
    try:
        number = arguments["number"].upper()
        scope = staff_tickets(context.user).filter(number=number).only("number")
        ticket = hold_ticket(scope, scope.values_list("pk", flat=True).get())
        kind = arguments["kind"]
        if kind == "answer":
            target = _answer(ticket, arguments["key"])
        elif kind == "person_key":
            target = _person_key(ticket, arguments["key"])
        else:
            raise Unavailable()
        actor = current_staff(context.user)
        if (
            not may_see_patient_information(actor)
            or not staff_tickets(actor).filter(pk=ticket.pk, number=number).exists()
        ):
            raise Unavailable()
    except ObjectDoesNotExist, MultipleObjectsReturned, PermissionDenied:
        raise Unavailable() from None

    if kind == "answer":
        value = "\n".join(kinds.display(target.kind, target.value))
        action = "request_form.value_revealed"
        obj = target.filled_form
        after = {"request_id": ticket.pk, "field": target.key, "value_id": target.pk}
    else:
        value = target.link.person_key()
        action = "external_link.person_revealed"
        obj = target.link
        after = {"request": ticket.pk, "attachment": target.pk}
    if not value:
        raise Unavailable()
    record_event(
        actor=actor,
        action=action,
        obj=obj,
        after={**after, "assistant_connection_id": context.connection_id},
    )
    return Result(
        {"value": value, "url": context.url("desk:request-detail", ticket.pk)},
        record=ticket,
        ticket=ticket,
        target=target,
    )
