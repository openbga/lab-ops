"""What protects sign-in, sessions and patient information in this deployment, and who sets it
(docs/safeguards.md).

`in_force()` reads the running configuration and the database at the time of the request and
returns facts, not a judgement: nothing here scores, rates or tells a laboratory it complies.

Each fact describes this release's configuration (config/settings.py) and follows the deployment
settings that configuration reads from the environment (debug mode, HSTS, the content security
policy, the email backend). The configuration settings each fact depends on are listed with
their values in this release (RELEASE). Where a deployment has changed one of them, the fact says
so, names the setting and describes nothing further: describing every possible Django and allauth
configuration is not this page's job, and a guess would mislead.

Each fact names where it is set: this release's code, the application's configuration, a
deployment setting (an environment variable), each person, or a page of the application. Later
safeguards items add the settings a laboratory changes; each such change takes the setting's row
lock, checks the revision the form showed, rereads the acting account, needs a reason and records
one audit event, like the contacts in core.lab_profile.
"""

import contextvars
from dataclasses import dataclass, field

from allauth import app_settings as allauth_settings
from allauth.account import app_settings as account_settings
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.models import Authenticator
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Exists, OuterRef, Q

from accounts.roles import CAPABILITIES, ROLES

from . import protection
from .security_headers import DEFAULT_CONTENT_SECURITY_POLICY

SECURITY_ROLES = ("admin",)
PATIENT_CAPABILITY = "view_patient_information"
REVIEW_CAPABILITY = "review_audit_records"
EMERGENCY_CAPABILITY = "use_emergency_access"

# source key: how the page names where a fact is set
SOURCES = {
    "release": "This release",
    "configuration": "Application configuration",
    "deployment": "Deployment setting",
    "person": "Each person",
    "accounts": "Accounts & roles",
    "assistants": "Assistant access",
    "forms": "Ticket forms",
    "unavailable": "Not available yet",
    "session-limits": "Session limits, above",
    "second-factor": "Second sign-in factor, above",
    "reveal-confirmation": "Revealing patient information, above",
    "audit-review": "Audit review, Reviews tab",
}
CHANGED = "Changed in the application configuration"
SETTINGS_MODULE = "config.settings"
# SHA-256 of the two files this release's configuration is written in. A deployment that edits
# either changes code the facts below rely on, so every fact that depends on the configuration
# says so and names the file. Whoever changes either file in this repository checks each fact
# against it and updates the value (tests/test_security_settings.py prints it).
RELEASE_FILES = ("config/settings.py", "config/logging.py")
RELEASE_SETTINGS_SHA256 = "53089cf1affa1ed063f22a3563683bdb1746eb4c5a868f711f23025a3f29ae44"
RELEASE_LOGGING_SHA256 = "cf575fdd7b2785faba14f273d95d3496f25d15527603ca8aaf2bdd3850ea79dd"
MODULE = "settings module"
FILES = (MODULE, *RELEASE_FILES)


def settings_module_name():
    """The settings module Django loaded, from the loaded settings themselves. While a test
    overrides settings, the override's SETTINGS_MODULE is None and the loaded module is the one
    beneath it; the environment variable can change after start-up and is not read."""
    settings.INSTALLED_APPS  # noqa: B018 - make sure the settings are loaded
    layer = getattr(settings, "_wrapped", None)
    while layer is not None and not getattr(layer, "SETTINGS_MODULE", None):
        layer = getattr(layer, "default_settings", None)
    return getattr(layer, "SETTINGS_MODULE", "") or ""


_LOADED = {"config.settings": "SETTINGS_SHA256", "config.logging": "LOGGING_SHA256"}


def module_digest(module_name):
    """SHA-256 of a configuration module's source as config/settings.py recorded it while the
    configuration loaded (config.digest): the source as read then, with nothing imported or read
    here. It identifies the source file, not the bytecode Python may have run from its cache. ""
    when the source could not be read; None when the loaded settings record nothing, which this
    release's config/settings.py always does."""
    return getattr(settings, _LOADED[module_name], None)


def settings_file_digest():
    """SHA-256 of config/settings.py as loaded (kept for the release pin test)."""
    return module_digest(SETTINGS_MODULE)


_VALIDATORS = "django.contrib.auth.password_validation."
# setting name: (how to read it now, its value in this release's configuration)
RELEASE = {
    # The settings module and the two files of the configuration: any other change to it.
    MODULE: (settings_module_name, SETTINGS_MODULE),
    "config/settings.py": (lambda: module_digest("config.settings"), RELEASE_SETTINGS_SHA256),
    "config/logging.py": (lambda: module_digest("config.logging"), RELEASE_LOGGING_SHA256),
    "MIDDLEWARE": (
        lambda: list(settings.MIDDLEWARE),
        [
            "accounts.sessions.NoStoreMiddleware",
            "core.security_headers.SecurityHeadersMiddleware",
            "core.request_logging.RequestLogMiddleware",
            "inbound.middleware.ApiBoundaryMiddleware",
            "core.request_limits.RequestBodyLimitMiddleware",
            "core.access.AccessRecordMiddleware",
            "core.modules.ModuleAddressMiddleware",
            "assistants.middleware.ProtocolBoundaryMiddleware",
            "django.middleware.security.SecurityMiddleware",
            "whitenoise.middleware.WhiteNoiseMiddleware",
            "django.contrib.sessions.middleware.SessionMiddleware",
            "django.middleware.common.CommonMiddleware",
            "django.middleware.csrf.CsrfViewMiddleware",
            "django.contrib.auth.middleware.AuthenticationMiddleware",
            "core.preferences.GridPreferenceMiddleware",
            "core.languages.LanguageMiddleware",
            "allauth.account.middleware.AccountMiddleware",
            "django.contrib.messages.middleware.MessageMiddleware",
            "accounts.middleware.LockedCredentialsMiddleware",
            "accounts.sessions.SessionLimitMiddleware",
            "accounts.enrolment.EnrolmentMiddleware",
            "accounts.compromised.PasswordChangeMiddleware",
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
            "core.form_dialog.FormDialogMiddleware",
            "core.access.AccessBindMiddleware",
        ],
    ),
    "ACCOUNT_ADAPTER": (lambda: settings.ACCOUNT_ADAPTER, "accounts.adapter.ClosedSignupAdapter"),
    "ACCOUNT_LOGIN_METHODS": (lambda: set(account_settings.LOGIN_METHODS), {"username", "email"}),
    # Follows EMAIL_BACKEND at startup in this release.
    "ACCOUNT_LOGIN_BY_CODE_ENABLED": (
        lambda: (
            account_settings.LOGIN_BY_CODE_ENABLED
            == (settings.STARTUP_EMAIL_BACKEND != f"{_MAIL}dummy.EmailBackend")
        ),
        True,
    ),
    "ACCOUNT_LOGIN_BY_CODE_TRUST_ENABLED": (
        lambda: account_settings.LOGIN_BY_CODE_TRUST_ENABLED,
        False,
    ),
    "MFA_RECOVERY_CODE_COUNT": (lambda: mfa_settings.RECOVERY_CODE_COUNT, 10),
    "MFA_ADAPTER": (lambda: mfa_settings.ADAPTER, "accounts.protection.EncryptedMFAAdapter"),
    "AUTHENTICATION_BACKENDS": (
        lambda: list(settings.AUTHENTICATION_BACKENDS),
        [
            "django.contrib.auth.backends.ModelBackend",
            "allauth.account.auth_backends.AuthenticationBackend",
        ],
    ),
    "AUTH_PASSWORD_VALIDATORS": (
        lambda: [dict(entry) for entry in settings.AUTH_PASSWORD_VALIDATORS],
        [
            {"NAME": "accounts.passwords.LengthByFactorValidator"},
            {"NAME": "accounts.passwords.AccountSimilarityValidator"},
            {"NAME": f"{_VALIDATORS}CommonPasswordValidator"},
            {"NAME": "accounts.passwords.ExpectedPasswordValidator"},
            {"NAME": "accounts.passwords.MarkedPasswordValidator"},
        ],
    ),
    # The password forms that state the rule for their account (accounts.forms).
    "ACCOUNT_FORMS": (
        lambda: dict(account_settings.FORMS),
        {
            "change_password": "accounts.forms.ChangePasswordForm",
            "set_password": "accounts.forms.SetPasswordForm",
            "reset_password_from_key": "accounts.forms.ResetPasswordKeyForm",
            "reauthenticate": "accounts.forms.PasswordReauthenticateForm",
        },
    ),
    # How stored passwords are read and written: Django's own list in this release. A mark of a
    # password as compromised keeps its stored hash, which only a listed hasher can read again.
    "PASSWORD_HASHERS": (
        lambda: list(settings.PASSWORD_HASHERS),
        [
            "django.contrib.auth.hashers.PBKDF2PasswordHasher",
            "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
            "django.contrib.auth.hashers.Argon2PasswordHasher",
            "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
            "django.contrib.auth.hashers.ScryptPasswordHasher",
        ],
    ),
    "MFA_SUPPORTED_TYPES": (
        lambda: sorted(mfa_settings.SUPPORTED_TYPES),
        ["recovery_codes", "totp", "webauthn"],
    ),
    # allauth also folds SUPPORTED_TYPES into its passkey switches. Report the setting
    # the operator changed once, even when it disables both paths.
    "MFA_PASSKEY_LOGIN_ENABLED": (
        lambda: getattr(settings, "MFA_PASSKEY_LOGIN_ENABLED", False),
        True,
    ),
    "MFA_PASSKEY_SIGNUP_ENABLED": (
        lambda: getattr(settings, "MFA_PASSKEY_SIGNUP_ENABLED", False),
        False,
    ),
    "MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN": (
        lambda: mfa_settings.WEBAUTHN_ALLOW_INSECURE_ORIGIN,
        False,
    ),
    "MFA_WEBAUTHN_USER_VERIFICATION": (
        lambda: mfa_settings.WEBAUTHN_USER_VERIFICATION,
        "preferred",
    ),
    # The second step's forms: they record a code refused by the failed sign-in limit in the
    # account's sign-in history (accounts.forms.RecordedLockout).
    "MFA_FORMS": (
        lambda: dict(mfa_settings.FORMS),
        {
            "authenticate": "accounts.forms.MFAAuthenticateForm",
            "reauthenticate": "accounts.forms.MFAReauthenticateForm",
            "login_webauthn": "accounts.forms.MFALoginWebAuthnForm",
            "authenticate_webauthn": "accounts.forms.MFAAuthenticateWebAuthnForm",
            "reauthenticate_webauthn": "accounts.forms.MFAReauthenticateWebAuthnForm",
        },
    ),
    "MFA_TRUST_ENABLED": (lambda: mfa_settings.TRUST_ENABLED, False),
    "MFA_ALLOW_UNVERIFIED_EMAIL": (lambda: mfa_settings.ALLOW_UNVERIFIED_EMAIL, True),
    "MFA_REAUTHENTICATION_REQUIRED": (lambda: mfa_settings.REAUTHENTICATION_REQUIRED, True),
    "ACCOUNT_REAUTHENTICATION_TIMEOUT": (lambda: account_settings.REAUTHENTICATION_TIMEOUT, 300),
    "ACCOUNT_RATE_LIMITS": (
        lambda: account_settings.RATE_LIMITS.get("login_failed"),
        "10/m/ip,5/300s/key",
    ),
    "ALLAUTH_RATE_LIMIT_IPV6_PREFIX": (lambda: allauth_settings.RATE_LIMIT_IPV6_PREFIX, 64),
    "CACHES": (
        lambda: settings.CACHES,
        {
            "default": {
                "BACKEND": "core.cache.SharedCache",
                "LOCATION": "lab_ops_cache",
                "KEY_FUNCTION": "core.cache.keyed_digest",
            }
        },
    ),
    "ACCOUNT_LOGIN_BY_CODE_TIMEOUT": (lambda: account_settings.LOGIN_BY_CODE_TIMEOUT, 300),
    "SESSION_ENGINE": (lambda: settings.SESSION_ENGINE, "django.contrib.sessions.backends.db"),
    "SESSION_COOKIE_AGE": (lambda: settings.SESSION_COOKIE_AGE, 86400),
    # allauth's own session age for a remembered password sign-in (deprecated; defaults to
    # Django's): equal to SESSION_COOKIE_AGE in this release.
    "ACCOUNT_SESSION_COOKIE_AGE": (
        lambda: account_settings.SESSION_COOKIE_AGE == settings.SESSION_COOKIE_AGE,
        True,
    ),
    "SESSION_SAVE_EVERY_REQUEST": (lambda: settings.SESSION_SAVE_EVERY_REQUEST, False),
    "SESSION_EXPIRE_AT_BROWSER_CLOSE": (lambda: settings.SESSION_EXPIRE_AT_BROWSER_CLOSE, False),
    "ACCOUNT_SESSION_REMEMBER": (lambda: account_settings.SESSION_REMEMBER, None),
    "ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE": (
        lambda: account_settings.LOGOUT_ON_PASSWORD_CHANGE,
        False,
    ),
    "SESSION_COOKIE_HTTPONLY": (lambda: settings.SESSION_COOKIE_HTTPONLY, True),
    # Both follow debug mode at startup in this release: on exactly when debug mode is off.
    "SESSION_COOKIE_SECURE": (
        lambda: settings.SESSION_COOKIE_SECURE == (not settings.STARTUP_DEBUG),
        True,
    ),
    "SECURE_SSL_REDIRECT": (
        lambda: settings.SECURE_SSL_REDIRECT == (not settings.STARTUP_DEBUG),
        True,
    ),
    "SECURE_REDIRECT_EXEMPT": (lambda: list(settings.SECURE_REDIRECT_EXEMPT), []),
    # Debug mode sets HSTS to 0 in this release; HSTS is sent only with the redirect on.
    "SECURE_HSTS_SECONDS": (
        lambda: settings.SECURE_SSL_REDIRECT or not settings.SECURE_HSTS_SECONDS,
        True,
    ),
}


def changed_settings(*names):
    """Which of `names` differ from this release's configuration (RELEASE), in that order."""
    differ = []
    for name in names:
        read, release = RELEASE[name]
        try:
            current = read()
        except Exception:  # a setting so changed it cannot be read is changed
            differ.append(name)
            continue
        if current != release:
            differ.append(name)
    return differ


@dataclass(frozen=True)
class Fact:
    key: str
    label: str
    value: str
    source: str
    note: str = ""
    # The deployment setting (environment variable) behind a "deployment" fact.
    setting: str = ""

    @property
    def source_label(self):
        return SOURCES[self.source]


@dataclass(frozen=True)
class Group:
    key: str
    title: str
    facts: list = field(default_factory=list)


# The settings module and the configuration files, read once for every fact of one in_force().
_files_reading = contextvars.ContextVar("security_settings_files", default=None)
_FILE_MODULES = (("config/settings.py", "config.settings"), ("config/logging.py", "config.logging"))


def _read_files():
    """{MODULE: loaded settings module name, file name: its digest ("" when unreadable)}."""
    return {
        MODULE: settings_module_name(),
        **{name: module_digest(module) for name, module in _FILE_MODULES},
    }


def _files_differ(reading):
    return [name for name in FILES if reading[name] != RELEASE[name][1]]


def _file_reasons(reading, differ):
    """Why the settings module or a configuration file differs, from the same reading."""
    reasons = []
    if MODULE in differ:
        reasons.append(
            f"this deployment loads its settings from {reading[MODULE]}"
            if reading[MODULE]
            else "this deployment's settings were configured without a settings module"
        )
    if MODULE in differ:
        # Another settings module: what it recorded describes that module, not these files.
        return reasons
    for name, _module in _FILE_MODULES:
        if name not in differ:
            continue
        if reading[name] == "":
            reasons.append(f"this deployment's {name} could not be read")
        elif reading[name] is not None:
            reasons.append(f"this deployment's {name} differs from it")
        elif name == "config/logging.py":
            # No record of the logging file: the settings did not take one, not a changed file.
            reasons.append("this deployment's config/settings.py does not record config/logging.py")
        elif name == "config/settings.py":
            reasons.append(f"this deployment's {name} differs from it")
    return reasons


def _fact(key, label, depends_on, build):
    """The fact `build()` returns, or the changed-configuration fact when a setting it depends
    on differs from this release's."""
    reading = _files_reading.get() or _read_files()
    differ = _files_differ(reading) + changed_settings(*depends_on)
    if not differ:
        return build()
    files = _file_reasons(reading, differ)
    names = [name for name in differ if name not in FILES]
    note = "This page describes this release's configuration"
    note += (", and " + " and ".join(files) + ".") if files else "."
    if names:
        where = (
            "config/settings.py"
            if reading[MODULE] == SETTINGS_MODULE
            else (reading[MODULE] or "the deployment's settings")
        )
        note += f" Check {_either(names)} in {where}."
    return Fact(key, label, CHANGED, "configuration", note)


_UNITS = (("week", 604800), ("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1))


def duration_text(seconds):
    """`1209600` -> "2 weeks", `300` -> "5 minutes": the largest unit that divides evenly."""
    seconds = int(seconds)
    for name, size in _UNITS:
        if seconds >= size and seconds % size == 0:
            count = seconds // size
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} seconds"


def _count(number, singular, plural=None):
    return f"{number} {singular if number == 1 else (plural or singular + 's')}"


def _either(names):
    """["a", "b", "c"] -> "a, b or c"."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def _second_factor_counts():
    """(staff with a second factor, active staff, portal with one, active portal), counted in one
    statement so the four numbers describe one reading of the accounts."""
    from .second_factor import second_factor_types

    # The types this deployment offers, less recovery codes (core.second_factor): a credential of
    # a type it no longer offers is not counted.
    enrolled = Exists(
        Authenticator.objects.filter(user=OuterRef("pk"), type__in=second_factor_types())
    )
    counts = (
        get_user_model()
        .objects.filter(is_active=True)
        .annotate(enrolled=enrolled)
        .aggregate(
            staff_with=Count("pk", filter=Q(client_id__isnull=True, enrolled=True)),
            staff=Count("pk", filter=Q(client_id__isnull=True)),
            portal_with=Count("pk", filter=Q(client_id__isnull=False, enrolled=True)),
            portal=Count("pk", filter=Q(client_id__isnull=False)),
        )
    )
    return counts["staff_with"], counts["staff"], counts["portal_with"], counts["portal"]


def patient_capability_holders():
    """Active staff accounts that can view patient information: a laboratory role and the
    explicit grant, directly or through a group (request_forms.selectors.
    may_see_patient_information). A grant to an account without a role is not counted: it
    opens nothing."""
    return _capability_holders(PATIENT_CAPABILITY)


def review_capability_holders():
    """Active staff accounts that can review access and audit records: a laboratory role and the
    explicit grant, directly or through a group (audit_review.permissions). A grant to an account
    without a role is not counted: it opens nothing."""
    return _capability_holders(REVIEW_CAPABILITY)


def emergency_minutes():
    """How long a use of emergency access lasts (desk.emergency.MINUTES, fixed in this release)."""
    from desk.emergency import MINUTES

    return MINUTES


def emergency_capability_holders():
    """Active staff accounts that can use emergency access: a laboratory role and the explicit
    grant, directly or through a group (desk.emergency.is_eligible). A grant to an account without
    a role is not counted: it opens nothing."""
    return _capability_holders(EMERGENCY_CAPABILITY)


def _capability_holders(codename):
    """Given directly (while the grant has not ended: accounts.roles.direct_grants) or through a
    group."""
    from accounts.roles import direct_grants

    grant = {"codename": codename, "content_type__app_label": "accounts"}
    direct = direct_grants(**{f"permission__{key}": value for key, value in grant.items()})
    return (
        get_user_model()
        .objects.filter(is_active=True, client_id__isnull=True, groups__name__in=ROLES)
        .filter(
            Q(pk__in=direct.values("user_id"))
            | Q(**{f"groups__permissions__{key}": value for key, value in grant.items()})
        )
        .distinct()
        .count()
    )


def _patient_fields():
    from request_forms.models import TemplateField

    return TemplateField.objects.filter(is_active=True, holds_patient_information=True).count()


_MAIL = "django.core.mail.backends."


def _delivery():
    """Where an emailed code goes, from the exact backend configured (EMAIL_BACKEND)."""
    backend = settings.EMAIL_BACKEND
    if backend == f"{_MAIL}smtp.EmailBackend":
        return ""
    if backend == f"{_MAIL}console.EmailBackend":
        return "This deployment writes email to its console instead of sending it."
    if backend == f"{_MAIL}locmem.EmailBackend":
        return "This deployment keeps email in memory instead of sending it."
    if backend == f"{_MAIL}filebased.EmailBackend":
        if getattr(settings, "EMAIL_FILE_PATH", None):
            return "This deployment writes email to files instead of sending it."
        return "This deployment cannot send email: EMAIL_FILE_PATH is not set."
    return "Whether the code reaches the address depends on this deployment's email backend."


def _staff_sign_in():
    from accounts.oidc import provider

    configured = provider()
    if configured is None:
        started = any(
            (
                settings.STAFF_OIDC_ISSUER,
                settings.STAFF_OIDC_CLIENT_ID,
                settings.STAFF_OIDC_CLIENT_SECRET,
                settings.STAFF_OIDC_TRUST_SECOND_FACTOR,
            )
        )
        value = "Incomplete setup" if started else "Off"
        note = (
            "Local sign-in remains available. The deployment sets up the OpenID Connect provider."
        )
    else:
        value = "Configured"
        second = (
            "The laboratory accepts this provider's sign-in as a second factor."
            if configured.trust_second_factor
            else "The local second-factor rule also applies to these sign-ins."
        )
        note = (
            f"Only linked staff accounts can use the provider. {second} "
            "Local sign-in and identity confirmation for changes remain separate. "
            "These settings do not show whether the provider is reachable."
        )
    return Fact("staff-sso", "Staff single sign-on", value, "deployment", note, "STAFF_OIDC_ISSUER")


def _sign_in_code():
    if not account_settings.LOGIN_BY_CODE_ENABLED:
        return Fact(
            "sign-in-code",
            "Sign-in with an emailed code",
            "Off",
            "deployment",
            "Available only while the deployment sends email.",
            "EMAIL_BACKEND",
        )
    note = (
        "A code emailed to the account's address takes the place of the password and is valid "
        f"for {duration_text(account_settings.LOGIN_BY_CODE_TIMEOUT)}. The second factor is "
        "still asked for where the account has one."
    )
    kept = _delivery()
    return Fact(
        "sign-in-code",
        "Sign-in with an emailed code",
        "On",
        "deployment",
        f"{note} {kept}".strip(),
        "EMAIL_BACKEND",
    )


def _second_factor_rule():
    """The second-factor rule as it stands (a database reading, core.second_factor)."""
    from .second_factor import rule

    return rule()


def _second_factor(staff_with, staff, portal_with, portal):
    """The second-factor rule as it stands (core.second_factor) and how many accounts have one."""
    from .second_factor import requires_any, summary, values

    current = _second_factor_rule()
    counted = (
        f"Active staff accounts with one: {staff_with} of {staff}. "
        f"Active client portal accounts with one: {portal_with} of {portal}."
    )
    methods = (
        "People can add an authenticator app, a passkey or a security key. "
        "They can save recovery codes as a fallback. A passkey set up for passwordless sign-in "
        "requires the device to verify the person. Shared demonstration accounts cannot add a "
        "second factor. "
    )
    if not requires_any(current):
        return Fact(
            "second-factor",
            "Second sign-in factor",
            "Optional",
            "second-factor",
            "The admin role can require a second factor above. " + methods + counted,
        )
    return Fact(
        "second-factor",
        "Second sign-in factor",
        "Required of " + _lower_first(summary(values(current))),
        "second-factor",
        "An account the rule covers that has no second factor sets one up at its next sign-in "
        "and opens nothing else first. A session the rule did not cover at sign-in continues "
        "uninterrupted. A covered session returns to setup whenever its account has no second "
        "factor while the rule covers it. Trusted staff single sign-on satisfies the rule for "
        "that sign-in. " + methods + counted,
    )


def _passwords():
    """The password rule (accounts.passwords), with whom the second-factor rule covers now: the
    accounts whose new passwords need 8 characters rather than 15."""
    from accounts.passwords import SINGLE_FACTOR_MINIMUM as LONG
    from accounts.passwords import WITH_SECOND_FACTOR_MINIMUM as SHORT
    from accounts.passwords import common_password_count

    from .second_factor import requires_any, summary, values

    current = _second_factor_rule()
    if requires_any(current):
        covered = (
            f"The rule now covers: {_lower_first(summary(values(current)))}. Their new passwords "
            f"need {SHORT} characters; everyone else's need {LONG}."
        )
    else:
        covered = f"The rule covers nobody now, so every new password needs {LONG} characters."
    return Fact(
        "passwords",
        "Passwords",
        f"At least {LONG} characters, or {SHORT} where a second sign-in factor is required; common "
        "and expected passwords refused",
        "configuration",
        "Checked whenever a password is chosen: on the account pages, through an emailed reset "
        "link, in the admin console, at setup, by the changepassword command and for the "
        "demonstration's published passwords; Django's createsuperuser checks it only when it "
        "asks for the password, and lets its operator go past it. "
        f"{SHORT} characters are enough for an account the second sign-in factor rule covers when "
        f"the password is checked, and an account not yet created needs {LONG}. {covered} "
        f"Refused: a password on a list of {common_password_count():,} common passwords taken "
        "from breached ones; one whose letters, where it has at least four, are those of a "
        "common password with only digits, symbols, spaces or letter case changed; one whose "
        "letters are the laboratory's name, this application's name or the account's username, "
        "email name, first or last name with only those changed; one character or a text of "
        f"fewer than {LONG} characters repeated; a run such as 123456789 or qwertyuiop; and one "
        "too similar to the account's username, names or email address as they stand; and one "
        "marked as compromised for the account. No rule "
        "asks for kinds of characters, letters of any language, digits, symbols and spaces can "
        "be used, and passwords never expire. A password chosen earlier keeps working, also "
        "after the rule stops covering its account, and meets the rule in force when it is next "
        "changed. Each password form states the rule for its account.",
    )


def _lower_first(text):
    return text[:1].lower() + text[1:]


def _sign_in(facts):
    staff_with, staff, portal_with, portal = _second_factor_counts()
    facts += [
        _fact(
            "accounts",
            "New accounts",
            ["ACCOUNT_ADAPTER", "MFA_PASSKEY_SIGNUP_ENABLED"],
            lambda: Fact(
                "accounts",
                "New accounts",
                "Created by the laboratory",
                "release",
                "Nobody can sign up.",
            ),
        ),
        _fact(
            "passwords",
            "Passwords",
            ["AUTH_PASSWORD_VALIDATORS", "ACCOUNT_ADAPTER", "ACCOUNT_FORMS", "PASSWORD_HASHERS"],
            _passwords,
        ),
        _fact(
            "second-factor",
            "Second sign-in factor",
            [
                "MFA_SUPPORTED_TYPES",
                "MFA_RECOVERY_CODE_COUNT",
                "MFA_ALLOW_UNVERIFIED_EMAIL",
                "MFA_PASSKEY_LOGIN_ENABLED",
                "MFA_PASSKEY_SIGNUP_ENABLED",
                "MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN",
                "MFA_WEBAUTHN_USER_VERIFICATION",
                "MIDDLEWARE",
            ],
            lambda: _second_factor(staff_with, staff, portal_with, portal),
        ),
        _fact(
            "second-factor-changes",
            "Changing the second factor",
            [
                "MFA_REAUTHENTICATION_REQUIRED",
                "ACCOUNT_REAUTHENTICATION_TIMEOUT",
                "MFA_SUPPORTED_TYPES",
            ],
            lambda: Fact(
                "second-factor-changes",
                "Changing the second factor",
                "Needs a recent re-authentication",
                "configuration",
                "People confirm who they are before adding or removing an authenticator app or "
                "key, renaming a key, or seeing or renewing recovery codes. Confirmation in the "
                "last 5 minutes counts. An account with neither a usable password nor a second "
                "factor has no method to confirm with and is not asked.",
            ),
        ),
        _fact(
            "confirm-before-changes",
            "Changing access and security settings",
            # accounts.confirmation: the window, the password check and the code check.
            [
                "ACCOUNT_REAUTHENTICATION_TIMEOUT",
                "ACCOUNT_ADAPTER",
                "AUTHENTICATION_BACKENDS",
                "MFA_FORMS",
                "MFA_SUPPORTED_TYPES",
            ],
            lambda: Fact(
                "confirm-before-changes",
                "Changing access and security settings",
                "Asks again for the password and second factor the person has",
                "release",
                "Saving a change to an account or a role in account administration (adding one, "
                "its page, an account's password page, marking a password as compromised, "
                "removing an authenticator), or to the session limits, the second-factor rule, "
                "the confirmation before revealing patient information or the signing policy on "
                "this page, asks for "
                "the person's password where they have one and a second factor where they have "
                "one. They can use their passkey, security key, authenticator app or a recovery "
                "code. Confirmation in that browser in the last "
                f"{duration_text(account_settings.REAUTHENTICATION_TIMEOUT)} counts while the "
                "factors remain current. An account with neither cannot make these changes. "
                "Ending an account's sessions does not ask.",
            ),
        ),
        _fact(
            "failed-sign-ins",
            "Failed sign-ins",
            [
                "ACCOUNT_RATE_LIMITS",
                "ALLAUTH_RATE_LIMIT_IPV6_PREFIX",
                "CACHES",
                "ACCOUNT_LOGIN_METHODS",
            ],
            lambda: Fact(
                "failed-sign-ins",
                "Failed sign-ins",
                "Refused for a time after 5 failures within 5 minutes for one username or email "
                "address, or 10 failures within a minute from one network address",
                "configuration",
                "A username and the account's email address are counted separately. An IPv6 /64 "
                "network counts as one address. The counts are kept in the database, so every "
                "server process of the deployment counts the same attempts, under a keyed digest "
                "of the name or address rather than the name or address itself; a count is "
                "removed once it expires, never to make room. A completed sign-in with a second "
                "factor, and a password reset through an emailed link, clear the failures counted "
                "for the network address they came from; the reset also clears those counted for "
                "the account's email addresses.",
            ),
        ),
        _fact(
            "staff-sso",
            "Staff single sign-on",
            ["ACCOUNT_ADAPTER", "MFA_SUPPORTED_TYPES", "MIDDLEWARE"],
            _staff_sign_in,
        ),
        _fact(
            "sign-in-code",
            "Sign-in with an emailed code",
            [
                "ACCOUNT_LOGIN_BY_CODE_ENABLED",
                "ACCOUNT_LOGIN_BY_CODE_TIMEOUT",
                "MFA_TRUST_ENABLED",
                "ACCOUNT_LOGIN_BY_CODE_TRUST_ENABLED",
            ],
            _sign_in_code,
        ),
        _fact(
            "sign-in-records",
            "Record of sign-ins",
            [
                "SESSION_ENGINE",
                "ACCOUNT_ADAPTER",
                "ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE",
                "MIDDLEWARE",
                # The stored times of recent failures are the cache's.
                "CACHES",
            ],
            lambda: Fact(
                "sign-in-records",
                "Record of sign-ins",
                "Sign-in log, and the last sign-in time",
                "release",
                "The application passes completed sign-ins, refused passwords, wrong codes "
                "entered for an existing account, sign-outs made with Sign out and sessions "
                "ended by the session limits, a deactivation, a new password, the person from "
                "another of their sessions or a superuser to its sign-in log (lab_ops.signin), "
                "with the username when the account is known. Some "
                "refusals are not passed: a code entered after its emailed sign-in attempt "
                "expired, a code for an address with no account, and a request stopped by the "
                "request limit before any check. Where that log goes and how long it is kept is "
                "set by the logging configuration and the host. The database keeps each "
                "account's last sign-in time and, for each session, when it started, the "
                "browser and address it reported at sign-in, when it was last active and when "
                "and why it ended. Each person sees their own open sessions on Where you are "
                "signed in, and their past sign-ins, sign-outs and failed attempts on Sign-in "
                "history (Sign-in history).",
            ),
        ),
        _fact(
            "sign-in-history",
            "Sign-in history",
            ["ACCOUNT_ADAPTER", "ACCOUNT_FORMS", "AUTHENTICATION_BACKENDS", "MFA_FORMS"],
            lambda: Fact(
                "sign-in-history",
                "Sign-in history",
                "Kept in the database; each person reads their own",
                "release",
                "Every sign-in, with what it proved, and every sign-out, with why the session "
                "ended. History includes a refused password, key, authenticator or recovery code "
                "or emailed code at sign-in or when a page asks for it again (also the current "
                "password on Change password). It records attempts refused by the failed "
                "sign-in limit at most once a minute for each account, step and address. It also "
                "records a refusal when the account is deactivated or someone gives a compromised "
                "password alone. Each entry has the time and the browser and address the request "
                "reported, never a password, code, key or the username or email address typed. "
                "A failed or limited attempt is kept only when it identifies exactly one account. "
                "The database refuses to change or delete an entry. A review period does not "
                "remove entries. Each person reads their own entries of the last 90 days on "
                "Sign-in history. Staff who can review access and audit records read every "
                "account's in Audit review.",
            ),
        ),
    ]


def _session_limits():
    """The staff and the client portal session limits, as they stand now (a database reading)."""
    from .session_limits import limits

    return limits()


def _limits_text(field_name):
    """`30 minutes for staff and client portal accounts`, or each audience's value when they
    differ: the limits as they stand now (core.session_limits)."""
    staff, portal = _session_limits()
    unit = 60 if field_name == "inactivity_minutes" else 3600
    staff_value = duration_text(getattr(staff, field_name) * unit)
    portal_value = duration_text(getattr(portal, field_name) * unit)
    if staff_value == portal_value:
        return f"{staff_value} for staff and client portal accounts"
    return f"{staff_value} for staff, {portal_value} for client portal accounts"


def _session_address():
    """Where the address a session records comes from, by the deployment's proxy settings as
    allauth reads them (the ones the sign-in limits use, accounts.sessions.reported_by)."""
    header = allauth_settings.TRUSTED_CLIENT_IP_HEADER
    proxies = allauth_settings.TRUSTED_PROXY_COUNT
    if header:
        return f"the address is read from the {header} header (ALLAUTH_TRUSTED_CLIENT_IP_HEADER)."
    if proxies > 0:
        return (
            f"the address is read from X-Forwarded-For behind "
            f"{_count(proxies, 'trusted proxy', 'trusted proxies')} (ALLAUTH_TRUSTED_PROXY_COUNT), "
            "or is the connecting one when a request carries no X-Forwarded-For."
        )
    return (
        "the address is the connecting one, so behind a proxy every session shows the proxy's "
        "address until ALLAUTH_TRUSTED_PROXY_COUNT or ALLAUTH_TRUSTED_CLIENT_IP_HEADER is set."
    )


def _sessions(facts):
    facts += [
        _fact(
            "inactivity",
            "Sign-out after a period without activity",
            # Saving the session on every request would make its cookie's age a second, shorter
            # inactivity limit where it is below this one.
            ["MIDDLEWARE", "SESSION_SAVE_EVERY_REQUEST"],
            lambda: Fact(
                "inactivity",
                "Sign-out after a period without activity",
                _limits_text("inactivity_minutes"),
                "session-limits",
                "Opening a page, saving, searching or Stay signed in counts as activity; reading "
                "or typing on a page does not. Pages warn 2 minutes before and offer Stay signed "
                "in; the admin console does not warn. Signing in again returns to the page. Set "
                "from 5 to 60 minutes.",
            ),
        ),
        _fact(
            "session-length",
            "Longest session",
            [
                "MIDDLEWARE",
                "SESSION_COOKIE_AGE",
                "ACCOUNT_SESSION_COOKIE_AGE",
                "SESSION_SAVE_EVERY_REQUEST",
            ],
            lambda: Fact(
                "session-length",
                "Longest session",
                _limits_text("maximum_hours"),
                "session-limits",
                "Counted from sign-in, whatever the activity. Pages warn 5 minutes before, so "
                "that work can be saved; nothing extends it. Set from 1 to 24 hours. The "
                "browser's session cookie expires 24 hours after the session was last saved: at "
                "sign-in, at some account steps such as confirming or changing the password or "
                "setting up a second factor, and when messages too long for their cookie are "
                "kept in it. Opening pages and changing a display preference do not otherwise "
                "save it. The cookie does not extend the session.",
            ),
        ),
        _fact(
            "browser-close",
            "Closing the browser",
            [
                "ACCOUNT_SESSION_REMEMBER",
                "SESSION_EXPIRE_AT_BROWSER_CLOSE",
                "ACCOUNT_LOGIN_BY_CODE_ENABLED",
            ],
            lambda: Fact(
                "browser-close",
                "Closing the browser",
                "Ends a password sign-in, unless Remember me was ticked"
                + (
                    "; does not end a sign-in with an emailed code"
                    if account_settings.LOGIN_BY_CODE_ENABLED
                    else ""
                ),
                "person",
                "Some browsers keep a session when they reopen the last one.",
            ),
        ),
        _fact(
            "deactivation",
            "Deactivating an account",
            ["AUTHENTICATION_BACKENDS", "MIDDLEWARE"],
            lambda: Fact(
                "deactivation",
                "Deactivating an account",
                "Ends its sessions at once",
                "release",
                "Each of its browsers is signed out at its next request. The sessions stay "
                "ended if the account is made active again.",
            ),
        ),
        _fact(
            "new-password",
            "A new password",
            ["ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE", "MIDDLEWARE"],
            lambda: Fact(
                "new-password",
                "A new password",
                "Ends the account's other sessions at once",
                "configuration",
                "Whoever changes their own password, on the account pages or in the admin "
                "console, stays signed in where they changed it. A password a superuser sets for "
                "another account, or a reset by email, ends every session of that account.",
            ),
        ),
        _fact(
            "own-sessions",
            "Where you are signed in",
            # The address is the account adapter's (accounts.sessions.reported_by).
            ["MIDDLEWARE", "ACCOUNT_ADAPTER"],
            lambda: Fact(
                "own-sessions",
                "Where you are signed in",
                "Each person sees their own open sessions and signs out the others",
                "person",
                "Opened from the account menu by staff and client portal accounts. Each session "
                "shows the browser and the address it reported at sign-in; "
                + _session_address()
                + " A shared demonstration account sees only its own session.",
            ),
        ),
        _fact(
            "end-sessions",
            "Ending a person's sessions",
            ["MIDDLEWARE"],
            lambda: Fact(
                "end-sessions",
                "Ending a person's sessions",
                "A superuser, from the account's page in the admin console, with a reason",
                "accounts",
                "Every open session of the account ends, except the one in use when superusers "
                "end their own account's sessions, and its browsers go to the sign-in page at "
                "their next request. The account can sign in again unless it is also "
                "deactivated. Each ending is kept in the audit history.",
            ),
        ),
        _fact(
            "compromised-password",
            "A password marked as compromised",
            ["MIDDLEWARE", "AUTH_PASSWORD_VALIDATORS", "PASSWORD_HASHERS"],
            lambda: Fact(
                "compromised-password",
                "A password marked as compromised",
                "A superuser, from the account's page in the admin console, with a reason",
                "accounts",
                "Every session of the account ends, and the password no longer signs it in on "
                "its own. After signing in with a second factor, a passkey, staff single sign-on "
                "or an emailed code, the person must set up a second factor if required before "
                "choosing a new password. A reset through an emailed link or by a superuser "
                "also lifts the mark. The marked password cannot be chosen again. "
                "Superusers cannot mark their own password, a shared "
                "demonstration account's or one of an account without a password. Where the "
                "deployment sends email, the person is sent a notice of the mark. Each mark is "
                "kept in the audit history.",
            ),
        ),
        _fact(
            "page-storage",
            "Pages kept by the browser",
            ["MIDDLEWARE"],
            lambda: Fact(
                "page-storage",
                "Pages kept by the browser",
                "None",
                "release",
                "Every answer to a signed-in session is marked not to be stored (no-store), so "
                "the browser keeps no copy of a page to show after sign-out. Static files, such "
                "as styles and scripts, and the laboratory's logo are kept.",
            ),
        ),
        _fact(
            "kept-typing",
            "Typing at a sign-out",
            # The keep cookie follows the session cookie's Secure setting (accounts.kept).
            ["MIDDLEWARE", "SESSION_COOKIE_SECURE"],
            lambda: Fact(
                "kept-typing",
                "Typing at a sign-out",
                "Kept for 24 hours when a session limit signs the person out",
                "release",
                "What was typed in a ticket's reply, note or logged contact, a new ticket logged "
                "by staff, a portal reply, a new portal ticket or a nonconformance form is kept "
                "in the database, for that account in that browser "
                "only, never in the browser's storage, and given back once in the same form when "
                "the person signs in again. A nonconformance form keeps the version of the record "
                "it was typed against, and its save is refused when the record changed since. "
                "Files and fields that hold patient information are not kept. Sign out discards "
                "it; the scheduled job removes it 24 hours after the sign-out.",
            ),
        ),
        _fact(
            "session-cookie",
            "Session cookie",
            ["SESSION_COOKIE_HTTPONLY", "SESSION_COOKIE_SECURE"],
            lambda: Fact(
                "session-cookie",
                "Session cookie",
                "Sent over HTTPS only and hidden from page scripts"
                if settings.SESSION_COOKIE_SECURE
                else "Also sent over plain HTTP and hidden from page scripts",
                "deployment",
                ""
                if settings.SESSION_COOKIE_SECURE
                else "In this release's configuration that happens only in debug mode, for local "
                "development.",
                "DEBUG",
            ),
        ),
    ]


def _reveal_confirmation_rule():
    """The confirmation before revealing as it stands (a database reading,
    core.reveal_confirmation)."""
    from .reveal_confirmation import rule

    return rule()


def _reveal_confirmation():
    """Whether staff confirm it is them before the first reveal in a session."""
    from .reveal_confirmation import summary

    on = _reveal_confirmation_rule().first_reveal
    return Fact(
        "patient-reveal-confirmation",
        "Confirmation before a reveal",
        summary(on),
        "reveal-confirmation",
        "Before the first reveal in each session, staff use their password and, if enrolled, "
        "an authenticator code, recovery code, passkey or security key. An account without a "
        "password confirms with a code or a key. A confirmation given in the last "
        f"{duration_text(_reauthentication_window())} for another change counts."
        if on
        else "A reveal asks for nothing more than the permission. The admin role can ask staff to "
        "confirm it is them before the first reveal in each session.",
    )


def _review_interval():
    """How often activity reviews are due, in days, or None (a database reading,
    audit_review.reviews)."""
    from audit_review.reviews import schedule

    return schedule().interval_days


def _review_schedule():
    days = _review_interval()
    return Fact(
        "review-interval",
        "Activity review interval",
        f"Every {_count(days, 'day')}" if days else "Not set",
        "audit-review",
        "Holders of Can review access and audit records record each review of the activity "
        "records on Audit review's Reviews tab, signed with their password, and set this interval "
        "there with a reason. The next review is due this many days after the last one was "
        "signed. None is set until a reviewer sets one.",
    )


def _reauthentication_window():
    from accounts.confirmation import window

    return window()


def _field_encryption():
    configured = protection.enabled()
    return Fact(
        "field-encryption",
        "Field encryption at rest",
        "Key configured" if configured else "No key configured",
        "deployment",
        (
            "Covers stored ticket form answers and their correction notes, person-level link "
            "keys, authenticator secrets, pending authenticator setup secrets and recovery-code "
            "data."
            if configured
            else "Contact your deployment operator to enable field encryption."
        ),
    )


def _patient(facts):
    holders = patient_capability_holders()
    marked = _patient_fields()
    facts += [
        _fact("field-encryption", "Field encryption at rest", ["MFA_ADAPTER"], _field_encryption),
        Fact(
            "patient-capability",
            CAPABILITIES[PATIENT_CAPABILITY],
            _count(holders, "active staff account"),
            "accounts",
            "A superuser grants it to a person or to a role group. A role has it only when its "
            "group was given it. Counted: active staff accounts with a laboratory role that "
            "hold it.",
        ),
        Fact(
            "patient-fields",
            "Patient fields on ticket forms",
            _count(marked, "active field"),
            "forms",
            "An administrator marks a field as holding patient information. Staff who can view "
            "patient information, or have emergency access in force on the ticket, reveal its "
            "values one at a time, and each reveal is recorded.",
        ),
        _reveal_confirmation(),
        Fact(
            "emergency-capability",
            CAPABILITIES[EMERGENCY_CAPABILITY],
            _count(emergency_capability_holders(), "active staff account"),
            "accounts",
            "A superuser grants it to a person or to a role group; no role has it otherwise. "
            "Emergency access is off while nobody holds it. After giving a reason, a holder can "
            f"for {emergency_minutes()} minutes open one restricted ticket they cannot otherwise "
            "open, to read it without changing it, and, without the permission to view patient "
            "information, reveal the patient information on one ticket; supervisors and "
            "reviewers are told, and each use waits under Access review until someone else "
            "reviews it. Counted: active staff accounts with a laboratory role that hold it.",
        ),
        Fact(
            "review-capability",
            CAPABILITIES[REVIEW_CAPABILITY],
            _count(review_capability_holders(), "active staff account"),
            "accounts",
            "A superuser grants it to a person or to a role group; no role has it otherwise. Its "
            "holders read the change history, the access records and every account's sign-in "
            "history in Audit review, and export them; each page shown and each export is "
            "recorded. Counted: active staff accounts with a laboratory role that hold it.",
        ),
        _review_schedule(),
        Fact(
            "person-links",
            "Person-level links",
            "Masked",
            "release",
            "The key is revealed one link at a time, to staff who can view patient "
            "information or have emergency access in force on the ticket, and each reveal is "
            "recorded without the key.",
        ),
        Fact(
            "patient-portal",
            "Client portal",
            "Shown without a reveal",
            "release",
            "A client sees the patient-marked answers of fields clients see on the tickets it "
            "can read. Showing them is not recorded.",
        ),
        Fact(
            "patient-kept-out",
            "Kept out of",
            "Email, lists, logs, audit details and general search",
            "release",
            "Staff who can view patient information can find a person-level link by its exact "
            "key; each such search is recorded without the key.",
        ),
    ]


def _https():
    if settings.SECURE_SSL_REDIRECT:
        hsts = settings.SECURE_HSTS_SECONDS
        if hsts > 0:
            told = (
                f"Browsers are told to use only HTTPS for {duration_text(hsts)} "
                "(SECURE_HSTS_SECONDS)."
            )
        elif hsts == 0:
            told = "Browsers are not told to keep using HTTPS (SECURE_HSTS_SECONDS is 0)."
        else:
            told = (
                "The value sent to tell browsers to keep using HTTPS is invalid, so browsers "
                "ignore it (SECURE_HSTS_SECONDS is negative)."
            )
        note = "Plain HTTP requests are redirected. " + told
        return Fact("https", "HTTPS", "Required", "deployment", note, "DEBUG")
    return Fact(
        "https",
        "HTTPS",
        "Not required",
        "deployment",
        "Plain HTTP requests are not redirected. In this release's configuration that happens "
        "only in debug mode, for local development.",
        "DEBUG",
    )


def _assistants():
    """Attribute the switch itself, even after another administrator edits the limits."""
    from assistants.base import current_policy, origin
    from assistants.policy import POLICY_ACTION
    from core.models import AuditEvent

    policy = current_policy()
    event = (
        AuditEvent.objects.filter(
            action=POLICY_ACTION,
            object_type="assistants.policy",
            object_id="1",
            before__is_enabled=not policy.is_enabled,
            after__is_enabled=policy.is_enabled,
        )
        .select_related("actor")
        .order_by("-occurred_at", "-pk")
        .first()
    )
    if event:
        note = f"Last switched by {event.actor}."
    elif policy.is_enabled:
        note = "The laboratory has enabled assistant access."
    else:
        note = "No administrator has turned on assistant access."
    if policy.is_enabled and not origin():
        note += " The address is unavailable until PUBLIC_URL is an HTTPS origin."
    return Fact(
        "assistant-access",
        "Assistant access",
        "On" if policy.is_enabled else "Off",
        "assistants",
        note,
    )


def _attachment_scanning():
    from attachments.clamd import configured_path

    if not settings.ATTACHMENT_SCANNER_SOCKET:
        value = "Off"
        note = (
            "New uploads show Not scanned. Existing holds and quarantine decisions stay in "
            "force. A deployment operator can connect a local scanner."
        )
    elif configured_path():
        value = "Configured"
        note = (
            "Files stay unavailable until the local scanner clears them. A failed check "
            "quarantines the file. See Scan attachments in Scheduled jobs for the last run."
        )
    else:
        value = "Check configuration"
        note = (
            "Files stay held. A deployment operator must supply the absolute path to the "
            "local scanner socket."
        )
    return Fact(
        "attachment-scanning",
        "Attachment scanning",
        value,
        "deployment",
        note,
        "ATTACHMENT_SCANNER_SOCKET",
    )


def _connection(facts):
    facts.append(
        _fact(
            "https",
            "HTTPS",
            [
                "SECURE_SSL_REDIRECT",
                "SECURE_REDIRECT_EXEMPT",
                "SECURE_HSTS_SECONDS",
                "MIDDLEWARE",
            ],
            _https,
        )
    )
    facts.append(
        _fact("content-security-policy", "Content security policy", ["MIDDLEWARE"], _policy)
    )
    facts.append(_fact("attachment-scanning", "Attachment scanning", [], _attachment_scanning))


def _policy():
    # As SecurityHeadersMiddleware sends it: whitespace runs are one space, blank is no header.
    policy = " ".join((settings.CONTENT_SECURITY_POLICY or "").split())
    if not policy:
        value, note = "None", "The deployment set an empty policy, so pages may load anything."
    elif policy == " ".join(DEFAULT_CONTENT_SECURITY_POLICY.split()):
        value = "The application's default"
        note = (
            "Pages load scripts, styles and fonts only from the application, and images from "
            "the application or embedded in the page (data:)."
        )
    else:
        value = "Replaced by the deployment"
        note = "The deployment's policy decides what pages may load."
    return Fact(
        "content-security-policy",
        "Content security policy",
        value,
        "deployment",
        note,
        "CONTENT_SECURITY_POLICY",
    )


def in_force():
    """Groups of facts, in page order: sign-in, sessions, patient information, connection. The
    settings module and configuration files are read once for all of them."""
    token = _files_reading.set(_read_files())
    try:
        return _groups()
    finally:
        _files_reading.reset(token)


def _groups():
    groups = []
    for key, title, fill in (
        ("sign-in", "Sign-in", _sign_in),
        ("sessions", "Sessions", _sessions),
        ("patient-information", "Patient information", _patient),
        ("connection", "Connection", _connection),
    ):
        facts = []
        fill(facts)
        if key == "connection":
            facts.append(_fact("assistant-access", "Assistant access", ["MIDDLEWARE"], _assistants))
        groups.append(Group(key, title, facts))
    return groups
