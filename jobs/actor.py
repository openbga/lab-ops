"""The scheduled jobs account and the safeguards it shares with Automation rules (routing.actor).

Timeline entries and audit events always name an account. A change a scheduled job makes (a
resolved ticket closed after the laboratory's period, a breached service target noticed) names
this one, "Scheduled jobs", so nobody's name is put to a change they did not make.

It is created the first time a job needs it: inactive, with no usable password, no role, no
team and an address in the reserved .invalid domain (RFC 6761), so nobody can sign in as it, be
given work or receive mail as it. Sign-in refuses it even if someone activates it and sets a
password in the admin console (accounts.adapter). Its id is kept in JobSettings.system_account
and never looked up by name, so a person's account with a similar name is never taken for it.
Its name and address are a base name with a random suffix drawn when it is created: a person's
account, saved already or being saved at that moment, meets neither in any letter case unless it
is given that very suffix, which nobody can know before it is drawn. So the old base name being
registered never delays the first run, and the two do not differ only in case. Creating it is
audited.
"""

import secrets

from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import Q

from core.audit import record_event

from .locks import is_lock_unavailable
from .models import JobSettings

USERNAME = "scheduled-jobs"
EMAIL_DOMAIN = "lab-ops.invalid"


# The advisory lock under which the settings row is created (PostgreSQL's two-key form; the first
# key is this lock's own): taken by every creation, so a job asked not to wait can tell that one is
# under way without waiting for its insert.
SETTINGS_CREATION = (19557, 0)


class SettingsBusy(Exception):
    """The job settings row is being saved or created by another transaction right now."""


def hold_settings_creation(*, nowait=False):
    """Serialize the first settings write with any transaction that may erase the row."""
    if not connection.in_atomic_block:
        raise RuntimeError("Lock scheduled job settings creation inside a transaction.")
    with connection.cursor() as cursor:
        if nowait:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", list(SETTINGS_CREATION))
            if not cursor.fetchone()[0]:
                raise SettingsBusy()
        else:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(SETTINGS_CREATION))


def locked_settings(nowait=False):
    """The settings row, created with its defaults if absent, locked for this transaction. With
    `nowait`, a row someone is saving or creating raises SettingsBusy at once instead of waiting
    (the transaction must then be rolled back)."""
    if not connection.in_atomic_block:
        raise RuntimeError("Lock the scheduled job settings inside a transaction.")
    if not JobSettings.objects.filter(pk=1).exists():
        hold_settings_creation(nowait=nowait)
        JobSettings.objects.get_or_create(pk=1)
    try:
        return JobSettings.objects.select_for_update(nowait=nowait).get(pk=1)
    except OperationalError as exc:
        if nowait and is_lock_unavailable(exc):
            raise SettingsBusy() from exc
        raise


def free_identity(base):
    """A name and address for an automated account that no saved account holds, in any letter case.
    The check cannot see an account not committed yet (an insert with its name would wait for it,
    and a case variant would be saved beside it); the random suffix, from the operating system's
    secure source, is what keeps one being saved at this moment from holding it."""
    from accounts.models import User

    for _attempt in range(5):
        username = f"{base}-{secrets.token_hex(4)}"
        email = f"{username}@{EMAIL_DOMAIN}"
        taken = Q(username__iexact=username) | Q(email__iexact=email)
        if not User.objects.filter(taken).exists():
            return username, email
    raise RuntimeError("No free name for the automated account.")


def _identity():
    return free_identity(USERNAME)


def system_account(nowait=False):
    """The scheduled jobs' account, created on first use. With `nowait`, None at once when it
    must be created while someone is saving or creating the job settings, instead of waiting."""
    return get_system_account(
        field="system_account",
        name="Scheduled jobs",
        identity=_identity,
        action="jobs.system_account_created",
        reason="Created for the scheduled jobs; nobody signs in as it.",
        nowait=nowait,
    )


def get_system_account(*, field, name, identity, action, reason, nowait):
    """Each automated actor has a permanent, protected reference in JobSettings. Take the
    settings lock only for creation. A busy first use rolls back just its own savepoint."""
    from accounts.models import User

    stored = JobSettings.objects.filter(pk=1).values_list(field, flat=True).first()
    if stored is not None:
        return User.objects.get(pk=stored)
    try:
        with transaction.atomic():
            settings_row = locked_settings(nowait=nowait)
            if getattr(settings_row, f"{field}_id") is not None:
                return getattr(settings_row, field)
            user = _new_account(name, identity)
            setattr(settings_row, field, user)
            settings_row.save(update_fields=[field])
            record_event(
                actor=user,
                action=action,
                obj=user,
                after={"username": user.username, "is_active": False},
                reason=reason,
            )
            return user
    except SettingsBusy:
        if not nowait:
            raise
        return None


def _new_account(name, identity):
    from accounts.models import User

    first_name, last_name = name.split(" ", 1)
    for attempt in range(5):
        # If someone saved the name or address since the check, choose again.
        username, email = identity()
        user = User(
            username=username,
            email=email,
            first_name=first_name,
            last_name=last_name,
            is_active=False,
        )
        user.set_unusable_password()
        try:
            with transaction.atomic():
                user.save()
            return user
        except IntegrityError:
            if attempt == 4:
                raise


def system_account_id():
    """The id of the scheduled jobs' account, or None before a job has needed it."""
    return JobSettings.objects.filter(pk=1).values_list("system_account_id", flat=True).first()


def system_accounts():
    """Automated account ids and their labels, for the access report and staff exclusions."""
    ids = (
        JobSettings.objects.filter(pk=1).values_list("system_account_id", "rule_account_id").first()
    )
    from accounts.models import User

    systems = dict(User.objects.filter(is_machine=True).values_list("pk", "first_name"))
    if ids is None:
        return systems
    return systems | {
        pk: label
        for pk, label in zip(ids, ("Scheduled jobs", "Automation rules"), strict=True)
        if pk is not None
    }


def system_account_ids():
    return set(system_accounts())


def is_system_account(user):
    """No automated account can sign in or be given a person's work."""
    if user is None or getattr(user, "pk", None) is None:
        return False
    if getattr(user, "is_machine", False):
        return True
    return JobSettings.objects.filter(
        Q(system_account_id=user.pk) | Q(rule_account_id=user.pk)
    ).exists()
