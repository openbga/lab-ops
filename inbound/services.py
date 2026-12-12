"""Administrator decisions and the current ticket scope of a connected system."""

import hashlib
import re
import secrets
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection as database
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import INT4, hold_actor
from accounts.models import User
from accounts.roles import has_role
from clients.models import Client, ClientSite
from core.audit import record_event
from desk.models import ServiceRequest
from jobs.actor import free_identity
from links.models import ExternalSystem, SystemKind
from region_access.scope import unrestricted_regions
from request_forms.models import CLIENT_SEES, NO_VALUE_KINDS, Audience, FieldKind, TemplateField
from taxonomy.models import RequestCategory

from .models import MAX_LIFETIME, Connection, Scope, Token, Window

SYSTEM_GATE = 19575
SYSTEM_KINDS = (SystemKind.OPENBGA, SystemKind.OTHER)


def lock_system(system_id, *, shared=False):
    """API calls hold this gate shared through commit. Administrative changes take
    it exclusively, including changes made through links.services.update_system.
    A separate gate lets domain writers keep their ticket → system lock order.
    """
    if not database.in_atomic_block:
        raise RuntimeError("The system gate needs a transaction.")
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    with database.cursor() as cursor:
        cursor.execute(f"SELECT {function}(%s, %s)", [SYSTEM_GATE, system_id % INT4])


def can_manage(user):
    """A connection can cross region boundaries, so a local administrator cannot grant it."""
    return (
        has_role(user, "admin")
        and User.objects.filter(unrestricted_regions(user), pk=user.pk).exists()
    )


def _admin(actor):
    current = hold_actor(actor)
    if current is None or not can_manage(current):
        raise PermissionDenied
    return current


def _reason(reason):
    reason = (reason or "").strip()
    if not reason or len(reason) > 500:
        raise ValidationError({"reason": "Give a reason of up to 500 characters."})
    return reason


def eligible(system):
    return system.is_active and system.kind in SYSTEM_KINDS


def _require_system(system):
    if not eligible(system):
        raise ValidationError("Choose an active OpenBGA product or other external system.")


def machine_account(account):
    """Like the scheduled jobs account, an inactive identity for attribution only."""
    return (
        account.is_machine
        and not account.is_active
        and not account.is_superuser
        and not account.is_staff
        and account.client_id is None
        and not account.has_usable_password()
        and not account.groups.exists()
        and not account.user_permissions.exists()
        and not account.team_memberships.exists()
        and not hasattr(account, "portal_access")
    )


@transaction.atomic
def connect(*, actor, system_id):
    actor = _admin(actor)
    lock_system(system_id)
    system = ExternalSystem.objects.get(pk=system_id)
    _require_system(system)
    if Connection.objects.filter(system=system).exists():
        raise ValidationError("This system is already connected.")
    username, email = free_identity("inbound")
    account = User(
        username=username,
        email=email,
        first_name=system.name,
        last_name="(API)",
        is_machine=True,
        is_active=False,
    )
    account.set_unusable_password()
    account.save()
    connection = Connection.objects.create(system=system, account=account)
    record_event(
        actor=actor,
        action="inbound.connected",
        obj=connection,
        after={"system_id": system.pk, "account_id": account.pk},
    )
    return connection


def _locked(connection_id):
    system_id = Connection.objects.values_list("system_id", flat=True).get(pk=connection_id)
    lock_system(system_id)
    return Connection.objects.select_related("account", "system").get(pk=connection_id)


@sensitive_variables("secret")
def digest(secret):
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


@transaction.atomic
@sensitive_variables("secret")
def issue_token(*, actor, connection_id, scopes, expires_at):
    actor = _admin(actor)
    connection = _locked(connection_id)
    _require_system(connection.system)
    if not machine_account(connection.account):
        raise ValidationError("The system account can no longer act for this connection.")
    if not scopes or not all(scope in Scope.values for scope in scopes):
        raise ValidationError({"scopes": "Choose one or more listed scopes."})
    now = timezone.now()
    if (
        not isinstance(expires_at, datetime)
        or timezone.is_naive(expires_at)
        or not now < expires_at <= now + MAX_LIFETIME
    ):
        raise ValidationError({"expires_at": "Choose a future expiry within 366 days."})
    if connection.tokens.filter(revoked_at__isnull=True, expires_at__gt=now).count() >= 2:
        raise ValidationError("Revoke one of the two live tokens before issuing another.")
    secret = secrets.token_urlsafe(32)
    token = Token.objects.create(
        connection=connection,
        issued_by=actor,
        issued_at=now,
        expires_at=expires_at,
        scopes=sorted(set(scopes)),
        digest=digest(secret),
    )
    Window.objects.create(token=token)
    record_event(
        actor=actor,
        action="inbound.issued",
        obj=token,
        after={
            "system_id": connection.system_id,
            "scopes": token.scopes,
            "expires_at": expires_at.isoformat(),
        },
    )
    return token, f"{token.pk}.{secret}"


@transaction.atomic
def revoke_token(*, actor, token_id, reason):
    actor = _admin(actor)
    reason = _reason(reason)
    connection = _locked(Token.objects.values_list("connection_id", flat=True).get(pk=token_id))
    token = connection.tokens.get(pk=token_id)
    if token.revoked_at is not None:
        raise ValidationError("This token has already been revoked.")
    token.revoked_by = actor
    token.revoked_at = timezone.now()
    token.reason = reason
    token.save(update_fields=["revoked_by", "revoked_at", "reason"])
    record_event(
        actor=actor,
        action="inbound.revoked",
        obj=token,
        reason=reason,
        after={"system_id": connection.system_id, "revoked_at": token.revoked_at.isoformat()},
    )
    return token


def order_fields():
    """Eligibility to configure. The reader also checks the captured audience and patient flag."""
    return (
        TemplateField.objects.filter(
            Q(audience__in=CLIENT_SEES)
            | Q(
                template__key="pickup",
                key="courier",
                kind=FieldKind.SHORT_TEXT,
                audience=Audience.STAFF,
            ),
            is_active=True,
            template__is_active=True,
            holds_patient_information=False,
        )
        .exclude(kind__in=NO_VALUE_KINDS)
        .exclude(
            Q(
                template__key__in=["pickup", "urgent-pickup"],
                key__in=["site-contact", "access-notes"],
            )
            | Q(template__key="supply-order", key="delivery-notes")
        )
    )


def tickets(connection, *, orders=False):
    """Every dimension is required. Empty grants and tickets without a site match nothing."""
    scope = ServiceRequest.objects.filter(
        client__in=connection.clients.filter(is_active=True),
        site__in=connection.sites.filter(is_active=True),
        site__client_id=F("client_id"),
        category__in=connection.categories.filter(
            parent__isnull=False,
            is_active=True,
            is_restricted=False,
        ),
    )
    if orders:
        scope = scope.filter(category__in=connection.order_categories.all())
    return scope


GRANTS = ("clients", "sites", "categories", "order_categories", "order_fields")


def _policy(connection):
    return {
        "system_id": connection.system_id,
        "allow_person_links": connection.allow_person_links,
        "snapshot_days": connection.snapshot_days,
        "snapshot_keys": connection.snapshot_keys,
        **{
            name: list(getattr(connection, name).order_by("pk").values_list("pk", flat=True))
            for name in GRANTS
        },
    }


def _ids(name, values, queryset):
    ids = {getattr(value, "pk", value) for value in values}
    if ids != set(queryset.filter(pk__in=ids).values_list("pk", flat=True)):
        raise ValidationError({name: "Choose only active, eligible records in this scope."})
    return ids


def _grants(clients, sites, categories, order_categories, fields):
    client_ids = _ids("clients", clients, Client.objects.filter(is_active=True))
    site_ids = _ids(
        "sites", sites, ClientSite.objects.filter(client_id__in=client_ids, is_active=True)
    )
    eligible_categories = RequestCategory.objects.filter(
        is_active=True,
        parent__isnull=False,
        is_restricted=False,
    )
    category_ids = _ids("categories", categories, eligible_categories)
    orders = _ids(
        "order_categories",
        order_categories,
        eligible_categories.filter(
            pk__in=category_ids,
        ),
    )
    allowed = _ids("order_fields", fields, order_fields().filter(template__category_id__in=orders))
    return dict(
        clients=client_ids,
        sites=site_ids,
        categories=category_ids,
        order_categories=orders,
        order_fields=allowed,
    )


@transaction.atomic
def set_policy(
    *,
    actor,
    connection_id,
    expected_revision,
    reason,
    clients=(),
    sites=(),
    categories=(),
    order_categories=(),
    order_fields=(),
    allow_person_links=False,
    snapshot_keys=(),
    snapshot_days=7,
):
    actor = _admin(actor)
    reason = _reason(reason)
    connection = _locked(connection_id)
    if connection.revision != expected_revision:
        raise ValidationError("This connection changed. Reload and review its settings.")
    if type(allow_person_links) is not bool:
        raise ValidationError("Choose whether to accept person links.")
    if type(snapshot_days) is not int or not 1 <= snapshot_days <= 30:
        raise ValidationError({"snapshot_days": "Choose between 1 and 30 days."})
    if (
        isinstance(snapshot_keys, str)
        or len(snapshot_keys) > 20
        or not all(
            isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", key)
            for key in snapshot_keys
        )
        or len(set(snapshot_keys)) != len(snapshot_keys)
    ):
        raise ValidationError(
            {
                "snapshot_keys": "Choose up to 20 distinct keys. Each can have up to 40 letters, "
                "digits, hyphens or underscores."
            }
        )
    grants = _grants(clients, sites, categories, order_categories, order_fields)
    before = _policy(connection)
    connection.snapshot_keys = sorted(snapshot_keys)
    connection.snapshot_days = snapshot_days
    connection.allow_person_links = allow_person_links
    for name, ids in grants.items():
        getattr(connection, name).set(ids)
    after = _policy(connection)
    if after == before:
        raise ValidationError("Change at least one setting before saving.")
    connection.revision += 1
    connection.save(
        update_fields=["allow_person_links", "snapshot_keys", "snapshot_days", "revision"]
    )
    record_event(
        actor=actor,
        action="inbound.policy",
        obj=connection,
        before=before,
        after=after,
        reason=reason,
    )
    return connection
