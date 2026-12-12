"""The laboratory controls eligible categories. The deployment supplies the mail route."""

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import connection, transaction
from django.db.models import Q

from accounts.acting import hold_actor
from accounts.models import User
from accounts.roles import has_capability, has_role
from core import demo
from core.audit import record_event
from core.models import Lab
from jobs.actor import free_identity
from jobs.locks import share_lock
from region_access.scope import unrestricted_regions
from taxonomy.models import RequestCategory

from .models import Mailbox

_MAILBOX_GATE = (19578, 1)


def available():
    """Only a configured, non-demonstration deployment can exchange contact mail."""
    from .provider import valid_public_key

    address = settings.TICKET_MAIL_ADDRESS
    if not address or not settings.SENDGRID_PARSE_PUBLIC_KEY:
        return False
    try:
        validate_email(address)
    except ValidationError:
        return False
    local, _, domain = address.rpartition("@")
    if (
        not address.isascii()
        or len(address) > 254
        or len(domain) > 190
        or "+" in local
        or not valid_public_key(settings.SENDGRID_PARSE_PUBLIC_KEY)
    ):
        return False
    lab = Lab.objects.filter(pk=1).first()
    return not (lab and demo.is_sealed(lab))


def mailbox():
    return Mailbox.objects.select_related("category", "actor").filter(pk=1).first() or Mailbox()


def _machine(user):
    return (
        user is not None
        and user.is_machine
        and not user.is_active
        and not user.is_superuser
        and not user.is_staff
        and user.client_id is None
        and not user.has_usable_password()
    )


def active():
    if not available():
        return None
    current = mailbox()
    return current if current.enabled and _machine(current.actor) else None


def _gate(*, writing=False):
    if not connection.in_atomic_block:
        raise RuntimeError("Hold the ticket email policy in a transaction.")
    name = "pg_advisory_xact_lock" if writing else "pg_advisory_xact_lock_shared"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {name}(%s, %s)", _MAILBOX_GATE)


def _hold_machine(current):
    share_lock(User, [current.actor_id])
    current.actor.refresh_from_db()
    return _machine(current.actor)


def hold():
    _gate()
    current = active()
    if current is None:
        return None
    return current if _hold_machine(current) else None


def can_manage(user):
    return (
        has_role(user, "admin")
        and User.objects.filter(unrestricted_regions(user), pk=user.pk).exists()
    )


def can_review(user):
    return (
        has_role(user, "supervisor")
        and has_capability(user, "view_patient_information")
        and User.objects.filter(unrestricted_regions(user), pk=user.pk).exists()
    )


def eligible_categories(*, intake=False):
    categories = RequestCategory.objects.filter(
        is_active=True, is_restricted=False, parent__is_active=True, parent__is_restricted=False
    ).exclude(Q(preset="privacy") | Q(parent__preset="privacy"))
    if intake:
        categories = categories.filter(client_may_raise=True).exclude(
            request_templates__isnull=False
        )
    return categories


def _create_actor():
    username, email = free_identity("ticket-mail")
    account = User(
        username=username,
        email=email,
        first_name="Ticket email",
        is_machine=True,
        is_active=False,
    )
    account.set_unusable_password()
    account.save()
    return account


def _snapshot(current):
    return {
        "enabled": current.enabled,
        "revision": current.revision,
        "category_id": current.category_id,
        "text_categories": (
            list(current.text_categories.order_by("pk").values_list("pk", flat=True))
            if current.revision
            else []
        ),
    }


@transaction.atomic
def save(*, actor, enabled, category, text_categories, expected_revision, reason):
    actor = hold_actor(actor)
    if actor is None or not can_manage(actor):
        raise PermissionDenied
    _gate(writing=True)
    current = mailbox()
    if type(expected_revision) is not int or current.revision != expected_revision:
        raise ValidationError(
            "Ticket email changed. Reload and compare your changes before saving.", code="stale"
        )
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValidationError({"reason": "Give a reason of up to 2,000 characters."})
    if not isinstance(enabled, bool) or (enabled and not available()):
        raise ValidationError(
            {"enabled": "Configure the email route before enabling ticket email."}
        )
    if enabled and category is None:
        raise ValidationError({"category": "Choose a category for new tickets."})
    ids = {item.pk for item in text_categories}
    selected = ids | ({category.pk} if category is not None else set())
    # Use a stable order for the settings decision. Dispatch and intake also check the
    # current categories, so a subsequent restriction takes effect immediately.
    parents = list(
        RequestCategory.objects.filter(pk__in=selected)
        .select_for_update()
        .order_by("pk")
        .values_list("parent_id", flat=True)
    )
    share_lock(RequestCategory, parents)
    before = _snapshot(current)
    # A category may have been restricted while the administrator was turning mail off.
    # Drop only obsolete saved choices. New selections must still be eligible.
    disabling = current.enabled and not enabled
    if (
        category is not None
        and not eligible_categories(intake=True).filter(pk=category.pk).exists()
    ):
        if not disabling or category.pk != current.category_id:
            raise ValidationError({"category": "Choose a current client category without a form."})
        category = None
    eligible = set(eligible_categories().filter(pk__in=ids).values_list("pk", flat=True))
    if ids != eligible and not (disabling and (ids - eligible).issubset(before["text_categories"])):
        raise ValidationError({"text_categories": "Choose only current unrestricted categories."})
    if enabled:
        if current.actor_id is None:
            current.actor = _create_actor()
        elif not _hold_machine(current):
            raise ValidationError("Check the automated account before enabling ticket email.")
    current.enabled = enabled
    current.category = category
    current.revision += 1
    current.save()
    current.text_categories.set(eligible)
    record_event(
        actor=actor,
        action="ticket_mail.configured",
        obj=current,
        before=before,
        after=_snapshot(current),
        reason=reason.strip(),
    )
    return current
