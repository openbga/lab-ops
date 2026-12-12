"""Sign the displayed system revision once, including one refusal for an inaccessible POST."""

from functools import wraps

from django import forms
from django.core.exceptions import PermissionDenied
from django.http import Http404

from core import history, signing
from core.signing_forms import SigningForm

from .common import STALE


class SoftwareSigningForm(SigningForm):
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=1)
    shown_digest = forms.CharField(widget=forms.HiddenInput, min_length=64, max_length=64)

    def refresh_record(self, system_pk, initial):
        """Redisplay the current record after refusing a POST, keeping its form errors."""
        self.signing_history = history.read_history(
            self.request.user, "eval", system_pk, kinds=(self.signing_kind,)
        )
        self.data = self.data.copy()
        for name, value in initial.items():
            self.data[name] = value
        self.data["history_boundary"] = self.signing_history.boundary

    def check_record(self, *, blocked, revision, digest, changed):
        if not blocked and self.is_valid():
            if self.cleaned_data["expected_revision"] != revision:
                self.add_error(None, STALE)
            elif self.cleaned_data["shown_digest"] != digest:
                self.add_error(None, changed)
            else:
                return self.check_signing()
        self.refused()
        return False

    @classmethod
    def signing_view(cls, view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            try:
                return view(request, *args, **kwargs)
            except PermissionDenied, Http404:
                if request.method == "POST":
                    signing.refused(request, cls.signing_kind)
                raise

        return wrapped
