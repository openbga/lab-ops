"""Template setup and the ordinary staff ticket composer."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q

from accounts.directory import human_accounts, is_unrestricted_admin
from accounts.models import User
from core.concurrency import one_reading
from core.models import AuditEvent
from desk.models import EntryKind, Status
from desk.selectors import staff_requests

from .models import ReplyTemplate, render_text

can_manage = is_unrestricted_admin


def managed_templates(actor):
    if not can_manage(actor):
        raise PermissionDenied
    return ReplyTemplate.objects.select_related("team", "updated_by")


def history(actor, template_id):
    if not can_manage(actor):
        raise PermissionDenied
    return (
        AuditEvent.objects.filter(
            object_type=ReplyTemplate._meta.label_lower, object_id=str(template_id)
        )
        .select_related("actor")
        .order_by("-occurred_at", "-id")
    )


def for_ticket(*, actor, ticket_id, kind, expected_revision, template_id=None):
    """Read membership, ticket access, names and wording in the same snapshot."""
    with one_reading():
        reader = human_accounts(User.objects.filter(pk=getattr(actor, "pk", None))).first()
        if reader is None:
            raise PermissionDenied
        ticket = (
            staff_requests(reader)
            .select_related("client", "laboratory")
            .only("revision", "status", "number", "client__name", "laboratory__name")
            .get(pk=ticket_id)
        )
        if type(expected_revision) is not int or ticket.revision != expected_revision:
            raise ValidationError("The ticket changed. Reload it before choosing a template.")
        if kind not in (EntryKind.REPLY, EntryKind.NOTE):
            raise ValidationError("Choose a reply or internal note.")
        if ticket.status == Status.CLOSED and kind != EntryKind.NOTE:
            raise ValidationError("Only internal notes are available on closed tickets.")

        templates = ReplyTemplate.objects.filter(
            Q(team=None) | Q(team__is_active=True, team__memberships__user=reader),
            kind=kind,
            retired_at=None,
        ).select_related("team")
        if template_id is not None:
            templates = templates.filter(pk=template_id)
        choices = []
        for template in templates:
            text = render_text(
                template.text,
                ticket_number=ticket.number,
                client_name=ticket.client.name if ticket.client_id else None,
                laboratory_name=ticket.laboratory.name,
            )
            if text is not None:
                choices.append(
                    {
                        "id": template.pk,
                        "name": template.name,
                        "kind": template.kind,
                        "team": template.team.name if template.team_id else "",
                        "text": text,
                        "revision": template.revision,
                    }
                )
        return choices
