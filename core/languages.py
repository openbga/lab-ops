"""The interface language of a request: the signed-in account's choice, otherwise English.

A person chooses a language on the Language page (accounts.language). It is kept with their
other display settings (core.preferences, LANGUAGE_KEY), so it follows them to every browser and
workstation. A shared demonstration account (User.credentials_locked) keeps it in the session
instead: its visitors share the account, and one visitor's choice should not change the pages of
another. Browsers' language headers are not read: a person who has chosen nothing sees English, as
before.

Only the words change. Dates and numbers keep the English formats (config/formats), and what
people enter (ticket text, names, form answers) is shown as entered. Text not yet translated
appears in English.
"""

from django.conf import settings
from django.template.loader import render_to_string
from django.utils import translation

from core import preferences

DEFAULT = "en"
SESSION_KEY = "vr_language"


def codes():
    return tuple(code for code, _name in settings.LANGUAGES)


def choices():
    """(code, name) for each interface language, each named in its own language."""
    return [(code, translation.get_language_info(code)["name_local"]) for code in codes()]


def valid(value):
    return isinstance(value, str) and value in codes()


def shared(user):
    """Whether the account's choice is kept in the session (a shared demonstration account)."""
    return bool(getattr(user, "credentials_locked", False))


def chosen(request):
    """The language the request's account chose, or DEFAULT."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return DEFAULT
    if shared(user):
        value = request.session.get(SESSION_KEY)
    else:
        value = preferences.for_request(request).get(preferences.LANGUAGE_KEY)
    return value if valid(value) else DEFAULT


def render_record(template_name, context, request=None):
    """A record or export, rendered in the deployment's language whoever produces it: a printed
    or archived record reads the same, month names included, for every reader."""
    with translation.override(settings.LANGUAGE_CODE):
        return render_to_string(template_name, context, request=request)


class LanguageMiddleware:
    """Activate the account's language for the rest of the request (after authentication), and
    name it in Content-Language. The previous language is restored afterwards, so nothing else the
    process does inherits it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        language = chosen(request)
        with translation.override(language):
            request.LANGUAGE_CODE = language
            response = self.get_response(request)
        response.headers.setdefault("Content-Language", language)
        return response
