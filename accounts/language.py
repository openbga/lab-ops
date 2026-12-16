"""The Language page: a signed-in account's own interface language (core.languages)."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import translation
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_http_methods

from core import languages, preferences
from core.audit import record_event
from core.forms import StyledForm
from core.models import UserPreference

from .acting import hold_actor
from .models import User


def _name(code, name):
    """A language named in its own language, marked as such for screen readers."""
    bidi = translation.get_language_info(code)["bidi"]
    return format_html('<span lang="{}" dir="{}">{}</span>', code, "rtl" if bidi else "ltr", name)


class LanguageForm(StyledForm, forms.Form):
    language = forms.ChoiceField(
        label=gettext_lazy("Interface language"),
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        help_text=gettext_lazy(
            "Menus, buttons and messages appear in this language. What people write, such as "
            "ticket text, stays as written. Text not yet translated appears in English."
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["language"].choices = [
            (code, _name(code, name)) for code, name in languages.choices()
        ]


def _stored(actor):
    value = (
        UserPreference.objects.filter(user=actor, key=preferences.LANGUAGE_KEY)
        .values_list("value", flat=True)
        .first()
    )
    return preferences.clean(preferences.LANGUAGE_KEY, value) or languages.DEFAULT


@transaction.atomic
def _save(request, code):
    actor = hold_actor(request.user)
    if actor is None:
        raise PermissionDenied
    if languages.shared(actor):
        # A shared demonstration account: this visitor's session only (core.languages).
        previous = request.session.get(languages.SESSION_KEY)
        previous = previous if languages.valid(previous) else languages.DEFAULT
        request.session[languages.SESSION_KEY] = code
    else:
        # Serialize the before/after pair even when two tabs add the first preference at once.
        User.objects.select_for_update(no_key=True).get(pk=actor.pk)
        previous = _stored(actor)
        preferences.save(
            request, preferences.LANGUAGE_KEY, None if code == languages.DEFAULT else code
        )
    if previous != code:
        record_event(
            actor=actor,
            obj=actor,
            action="account.language_changed",
            before={"language": previous},
            after={"language": code},
        )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def language(request):
    form = LanguageForm(
        request.POST if request.method == "POST" else None,
        initial={"language": languages.chosen(request)},
    )
    if request.method == "POST" and form.is_valid():
        code = form.cleaned_data["language"]
        try:
            _save(request, code)
        except ValueError as error:
            form.add_error(None, str(error))
        else:
            translation.activate(code)  # the confirmation in the language just chosen
            messages.success(request, _("Language saved."))
            return redirect("account-language")
    return render(request, "accounts/language.html", {"form": form, "page_title": _("Language")})
