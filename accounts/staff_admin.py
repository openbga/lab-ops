"""The superuser's review of a staff sign-in link, from the account's admin page."""

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.debug import sensitive_variables

from . import oidc, staff_identities
from .confirmation import ConfirmIdentity
from .models import User


def status(user, *, own):
    linked = staff_identities.active(user) is not None
    if not linked:
        if not staff_identities.eligible(user):
            return "—"
        if not oidc.provider():
            return "No provider configured."
    state = "Linked" if linked else "No link"
    if own:
        return f"{state}. Only another superuser can change your link."
    url = reverse("admin:accounts_user_staff_identity", args=[user.pk])
    return format_html('{} · <a href="{}">Staff single sign-on</a>', state, url)


class StaffIdentityForm(ConfirmIdentity, forms.Form):
    subject = forms.CharField(
        strip=False,
        max_length=255,
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocapitalize": "none", "spellcheck": "false"}
        ),
        help_text="Copy the exact subject (sub) for this application from the provider. "
        "Keep the same case and spaces. Do not substitute an email address.",
    )
    reason = forms.CharField(
        max_length=staff_identities.REASON_LENGTH,
        widget=forms.Textarea(attrs={"rows": 3, "cols": 60}),
        help_text="Explain this change for the audit history. Leave out the subject, "
        "sign-in details and patient information.",
    )
    drawn = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, removing, **kwargs):
        super().__init__(*args, **kwargs)
        if removing:
            del self.fields["subject"]
        self.fields["reason" if removing else "subject"].widget.attrs["autofocus"] = True

    def change_fields(self):
        return [self[name] for name in ("subject", "reason") if name in self.fields]


@sensitive_variables()
def edit(request, model_admin, user):
    identity = staff_identities.active(user)
    provider = oidc.provider()
    eligible = staff_identities.eligible(user)
    drawn = staff_identities.drawn_state(user, identity, provider)
    back = reverse("admin:accounts_user_change", args=[user.pk])
    posted = request.method == "POST"
    if posted and request.POST.get("drawn") != drawn:
        # Never turn a stale link request into a removal, or the reverse.
        model_admin.message_user(request, staff_identities.CHANGED, level=messages.ERROR)
        return HttpResponseRedirect(back)
    if not identity and not (eligible and provider):
        raise PermissionDenied
    form = StaffIdentityForm(
        request.POST if posted else None, removing=bool(identity), initial={"drawn": drawn}
    )
    if posted and form.is_valid():
        try:
            with transaction.atomic():
                details = {
                    "actor": request.user,
                    "account_id": user.pk,
                    "reason": form.cleaned_data["reason"],
                    "drawn": form.cleaned_data["drawn"],
                }
                if identity:
                    staff_identities.unlink(**details)
                    message = "Removed the staff single sign-on link."
                else:
                    staff_identities.link(subject=form.cleaned_data["subject"], **details)
                    message = "Linked the account for staff single sign-on."
                model_admin.log_change(request, user, message)
        except ValidationError as error:
            form.add_error(None, error)
        except User.DoesNotExist:
            raise Http404("No such account.") from None
        else:
            model_admin.message_user(request, message)
            return HttpResponseRedirect(back)
    if posted:
        # Like a confirmation code, a submitted subject is never drawn again.
        form.data = form.data.copy()
        subject = identity.subject if identity else form.data.get("subject", "")
        form.data.pop("subject", None)
        form.cleaned_data.pop("subject", None)
        if staff_identities.contains_subject(form.data.get("reason", ""), subject):
            form.data.pop("reason", None)
            form.cleaned_data.pop("reason", None)
    issuer = identity.issuer if identity else provider.issuer
    request.current_app = model_admin.admin_site.name
    context = {
        **model_admin.admin_site.each_context(request),
        "title": "Staff single sign-on",
        "subtitle": None,
        "opts": model_admin.opts,
        "original": user,
        "form": form,
        "linked": bool(identity),
        "issuer": issuer,
        "available": eligible and provider is not None and provider.issuer == issuer,
        "trusted": provider is not None and provider.trust_second_factor,
        "back": back,
    }
    return TemplateResponse(request, "admin/accounts/user/staff_identity.html", context)
