"""One fresh confirmation per signature.

Check the factors in a short, separate transaction before the module opens its mutation.
The account's counter and both refusal histories commit together. A successful check only
issues a request-local proof. The module still holds its actor and record in its own order,
checks permissions and the facts shown, then consumes the proof under those locks.
"""

from dataclasses import dataclass
from datetime import timedelta
from functools import wraps
from uuid import UUID

from allauth.core import context
from allauth.mfa.models import Authenticator
from django.contrib.auth.hashers import check_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.http import Http404
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation, sessions, signin_history
from accounts.acting import hold_actor
from accounts.models import AccountSession, SignInEvent, User

from . import signing_policy
from .audit import record_event
from .models import SigningAttempts
from .request_logging import current_request_id

REFUSED = "signing.refused"
STALE = "The signing policy changed. Reload the page and check the record before signing."
AGAIN = "Your account or session changed. Reload the page and enter your signing details again."
BLOCKED = "Too many failed signing attempts. Wait for the signing pause to end and try again."
NO_PASSWORD = "Set a password on Change password before signing."
NO_APP = "Set up an authenticator app before signing."


@dataclass(frozen=True, repr=False)
class _Proof:
    request: object
    kind: str
    user_id: int
    username: str
    session_id: UUID
    policy_revision: int
    password_hash: str
    app_id: int | None
    history_boundary: str = ""


@transaction.atomic
def refused(request, kind, reason="The signing form was not accepted."):
    """One refusal per request. Reasons are fixed by the application, never validation output."""
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False) or getattr(request, "_signing_refused", False):
        return
    signin_history.record(user, SignInEvent.Kind.SIGNING_REFUSED, request)
    record_event(actor=user, action=REFUSED, obj=user, after={"kind": kind}, reason=reason)
    request._signing_refused = True


def signing_attempt(service):
    """Wrap the service's atomic block so its rollback does not erase a refusal."""

    @wraps(service)
    def attempt(*args, **kwargs):
        proof = kwargs.get("proof")
        try:
            return service(*args, **kwargs)
        except ValidationError, PermissionDenied, Http404, sessions.SessionEnded:
            if isinstance(proof, _Proof):
                proof.request._signing_proof = None
                refused(proof.request, proof.kind, "The record could not be signed.")
            elif context.request is not None:
                refused(context.request, "", "Signing details were missing.")
            raise

    return attempt


def _session_id(request):
    try:
        return UUID(str(request.session.get(sessions.SESSION_KEY)))
    except AttributeError, ValueError:
        return None


def _session(request, user):
    return AccountSession.objects.filter(
        pk=_session_id(request), user_id=user.pk, ended_at=None
    ).first()


def _app(user, *, hold=False):
    apps = Authenticator.objects.filter(user_id=user.pk, type=Authenticator.Type.TOTP)
    if hold:
        apps = apps.select_for_update()
    return apps.first()


@sensitive_variables()
@transaction.atomic
def check_factors(request, *, kind, revision, username, password, code, history_boundary=""):
    """Return a proof or a form error. Only incorrect factors count against the limit."""

    def reject(message, name=None):
        refused(request, kind, message)
        return None, (name, message)

    if kind not in signing_policy.KIND_LABELS:
        raise ValueError(f"Unknown signing kind {kind!r}.")
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return reject(AGAIN)
    user = hold_actor(user)
    if user is None or not user.is_active or user.client_id is not None:
        return reject(AGAIN)
    session = _session(request, user)
    if session is None:
        return reject(AGAIN)
    policy = signing_policy.hold_policy()
    if revision != policy.revision:
        return reject(STALE)
    attempts, _ = SigningAttempts.objects.select_for_update().get_or_create(user=user)
    now = timezone.now()
    if attempts.refused_until:
        if attempts.refused_until > now:
            return reject(BLOCKED)
        attempts.failures = 0
        attempts.refused_until = None
        attempts.save()
    factors = confirmation.read(user)
    if not factors.password:
        return reject(NO_PASSWORD, confirmation.PASSWORD_FIELD)
    app = _app(user) if policy.require_totp else None
    if policy.require_totp and not app:
        return reject(NO_APP, confirmation.CODE_FIELD)
    if username != user.username:
        name, message = confirmation.USERNAME_FIELD, "Enter your current username."
    elif not check_password(password, factors.password_hash):
        name, message = confirmation.PASSWORD_FIELD, "Incorrect password."
    elif app and not app.wrap().validate_code(code):
        name, message = confirmation.CODE_FIELD, "Enter a new code from your authenticator app."
    else:
        if attempts.failures:
            attempts.failures = 0
            attempts.save()
        proof = _Proof(
            request,
            kind,
            user.pk,
            user.username,
            session.pk,
            revision,
            factors.password_hash,
            app.pk if app else None,
            history_boundary,
        )
        request._signing_proof = proof
        return proof, None

    attempts.failures += 1
    if attempts.failures >= policy.failure_limit:
        attempts.refused_until = timezone.now() + timedelta(minutes=policy.refusal_minutes)
        message = BLOCKED
    attempts.save()
    return reject(message, name)


def require_offline():
    if context.request is not None or current_request_id():
        raise ValidationError("Enter your signing details to sign this record.")


@sensitive_variables()
def _consume(proof, signer, kind, policy):
    if not isinstance(proof, _Proof):
        raise ValidationError(AGAIN)
    request = proof.request
    if getattr(request, "_signing_proof", None) is not proof:
        raise ValidationError(AGAIN)
    request._signing_proof = None
    if (
        context.request is not request
        or proof.kind != kind
        or proof.user_id != signer.pk
        or proof.user_id != request.user.pk
        or proof.session_id != _session_id(request)
        or not sessions.hold_acting_session(signer)
    ):
        raise ValidationError(AGAIN)
    if policy.revision != proof.policy_revision:
        raise ValidationError(STALE)
    # hold_actor took the account's access gate and session lock. Hold the credential
    # columns too, including against a password change that preserves this session.
    with connection.cursor() as cursor:
        table = connection.ops.quote_name(User._meta.db_table)
        cursor.execute(
            f"SELECT username, password, is_active, client_id, first_name, last_name "
            f"FROM {table} WHERE id = %s FOR SHARE",
            [signer.pk],
        )
        if cursor.fetchone() != (
            proof.username,
            proof.password_hash,
            True,
            None,
            signer.first_name,
            signer.last_name,
        ):
            raise ValidationError(AGAIN)
    session = _session(request, signer)
    if session is None or signer.username != proof.username:
        raise ValidationError(AGAIN)
    attempts = SigningAttempts.objects.select_for_update().get(user_id=signer.pk)
    if attempts.refused_until and attempts.refused_until > timezone.now():
        raise ValidationError(BLOCKED)
    factors = ["username", "password"]
    if policy.require_totp:
        app = _app(signer, hold=True)
        if not app or proof.app_id != app.pk:
            raise ValidationError(AGAIN)
        factors.append("totp")
    return {"origin": "web", "factors": factors, "session_factor": session.factor}


def evidence(*, signer, kind, record_revision, contributors, proof):
    if kind not in signing_policy.KIND_LABELS:
        raise ValueError(f"Unknown signing kind {kind!r}.")
    if type(record_revision) is not int or record_revision < 0 or contributors is None:
        raise ValueError("A signature needs the record revision and its contributors.")
    policy = signing_policy.hold_policy()
    if proof is None:
        require_offline()
        supplied = {"origin": "internal", "factors": [], "session_factor": ""}
    else:
        supplied = _consume(proof, signer, kind, policy)
    if kind in policy.independent_kinds and signer.pk in contributors:
        raise ValidationError("Someone who did not work on this record must sign it.")
    return {
        "version": 2,
        "kind": kind,
        "record_revision": record_revision,
        "policy_revision": policy.revision,
        **supplied,
    }
