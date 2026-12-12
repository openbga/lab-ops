"""Manage the one external identity that can sign in as an existing staff account."""

import json
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.functions import Now
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from core.audit import record_event
from jobs.actor import is_system_account

from . import oidc, sessions
from .acting import close_access, hold_actor
from .directory import hold_organizations
from .models import StaffIdentity, User, valid_subject
from .roles import ROLES, has_role
from .session_list import can_end_sessions, lock_endings

REASON_LENGTH = 1000
LINKED = "account.staff_identity_linked"
REMOVED = "account.staff_identity_removed"
CHANGED = "The account or single sign-on settings changed. Open the page again and review them."


def eligible(user):
    """Staff work requires a laboratory role. Only administrators need console access."""
    return not user.credentials_locked and not is_system_account(user) and has_role(user, *ROLES)


def active(user):
    """The link an administrator can remove even when the account can no longer use it."""
    return StaffIdentity.objects.filter(user=user, revoked_at__isnull=True).first()


@sensitive_variables("subject")
def find(issuer, subject):
    if not valid_subject(subject):
        return None
    identity = (
        StaffIdentity.objects.select_related("user")
        .filter(issuer=issuer, subject=subject, revoked_at__isnull=True)
        .first()
    )
    return identity if identity and eligible(identity.user) else None


def current(user, identity_id, issuer):
    """Under the sign-in locks, require the very same link, even after a remove and relink."""
    identity = (
        StaffIdentity.objects.select_related("user")
        .filter(pk=identity_id, user=user, issuer=issuer, revoked_at__isnull=True)
        .first()
    )
    return bool(identity and eligible(identity.user))


def drawn_state(user, identity, provider):
    """Bind the page to the account reviewed, link history and provider policy."""
    state = [
        user.pk,
        user.username,
        user.first_name,
        user.last_name,
        user.email,
        user.is_active,
        user.is_staff,
        user.is_superuser,
        user.credentials_locked,
        user.client_id,
        sorted(user.groups.values_list("name", flat=True)),
        identity.pk if identity else None,
        user.staff_identities.order_by("-pk").values_list("pk", flat=True).first(),
        [provider.issuer, provider.client_id, provider.trust_second_factor] if provider else None,
    ]
    return salted_hmac("accounts.staff_identity", json.dumps(state), algorithm="sha256").hexdigest()


def _hold(actor, account_id, drawn):
    # As at sign-in, take session-ending locks first. Closing both access gates lets changes
    # holding a session finish before we take the account row and end provider sessions.
    ids = [getattr(actor, "pk", None), account_id]
    lock_endings(*ids)
    close_access(ids)
    owner = hold_actor(actor)
    if not can_end_sessions(owner) or owner.client_id or is_system_account(owner):
        raise PermissionDenied
    if owner.pk == account_id:
        raise PermissionDenied
    account = User.objects.select_for_update(no_key=True).get(pk=account_id)
    hold_organizations(owner, account.client_id)
    identity = active(account)
    provider = oidc.provider()
    if not constant_time_compare(drawn or "", drawn_state(account, identity, provider)):
        raise ValidationError(CHANGED)
    return owner, account, identity, provider


@sensitive_variables("reason", "subject")
def contains_subject(reason, subject):
    """Recognize the exact identifier even in quotes, without matching part of a word."""
    identifier = (subject or "").strip()
    if not identifier or identifier not in reason:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(identifier)}(?!\w)", reason))


@sensitive_variables("reason", "subject")
def _reason(reason, subject):
    reason = (reason or "").strip()
    if not reason or len(reason) > REASON_LENGTH:
        raise ValidationError(f"Give a reason of up to {REASON_LENGTH:,} characters.")
    if contains_subject(reason, subject):
        raise ValidationError("Leave the subject out of the reason.")
    return reason


@sensitive_variables("reason", "subject")
@transaction.atomic
def link(*, actor, account_id, subject, reason, drawn):
    owner, account, identity, provider = _hold(actor, account_id, drawn)
    if identity or not provider or not eligible(account):
        raise ValidationError("This account cannot be linked to staff single sign-on.")
    if not valid_subject(subject):
        raise ValidationError("Enter the exact subject using up to 255 printable ASCII characters.")
    reason = _reason(reason, subject)
    # Two administrators can link different accounts at once. ON CONFLICT avoids sending a
    # duplicate subject to database error logs. This account is locked and had no active link.
    StaffIdentity.objects.bulk_create(
        [StaffIdentity(user=account, issuer=provider.issuer, subject=subject, linked_by=owner)],
        ignore_conflicts=True,
    )
    identity = active(account)
    if identity is None:
        raise ValidationError("This identity is already linked. Check the account and subject.")
    record_event(
        actor=owner, action=LINKED, obj=account, after={"identity": identity.pk}, reason=reason
    )
    return identity


@sensitive_variables("reason")
@transaction.atomic
def unlink(*, actor, account_id, reason, drawn):
    owner, account, identity, _provider = _hold(actor, account_id, drawn)
    if identity is None:
        raise ValidationError(CHANGED)
    reason = _reason(reason, identity.subject)
    identity.revoked_by = owner
    identity.revoked_at = Now()
    identity.save(update_fields=["revoked_at", "revoked_by"])
    identity.refresh_from_db()
    ended = sessions.end_provider_sessions(account)
    record_event(
        actor=owner,
        action=REMOVED,
        obj=account,
        before={"identity": identity.pk},
        after={"count": ended},
        reason=reason,
    )
    return identity
