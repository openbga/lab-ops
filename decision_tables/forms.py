"""Upload a complete table, then state the reason to publish the checked version."""

from django import forms

from core.forms import REASON_HELP, StyledForm
from request_forms.models import RequestTemplate

from .models import DecisionTable
from .services import MAX_BYTES, MAX_ROWS


class DestinationField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"Approval steps · {obj.name}"


class UploadForm(StyledForm, forms.Form):
    name = forms.CharField(label="Table name", max_length=120)
    template = DestinationField(
        label="Use for",
        queryset=RequestTemplate.objects.filter(
            is_active=True, category__is_active=True, category__parent__is_active=True
        ).order_by("name"),
        required=False,
        empty_label=DecisionTable.Purpose.ROUTING.label,
        help_text="Choose routing or approvals for one form. This choice is permanent.",
    )
    file = forms.FileField(
        label="CSV file (UTF-8)",
        help_text=f"Comma separated, with a header row. Up to {MAX_BYTES // 1024**2} MiB "
        f"and {MAX_ROWS:,} data rows.",
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,text/csv"}),
    )
    reason = forms.CharField(required=False, max_length=2000, widget=forms.HiddenInput)

    def __init__(self, *args, table=None, **kwargs):
        super().__init__(*args, **kwargs)
        if table is not None:
            del self.fields["name"]
            del self.fields["template"]

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > MAX_BYTES:
            raise forms.ValidationError(f"Choose a CSV file of at most {MAX_BYTES // 1024**2} MiB.")
        return upload.read(MAX_BYTES + 1)


class ConfirmForm(StyledForm, forms.Form):
    step = forms.CharField(widget=forms.HiddenInput, initial="confirm")
    token = forms.CharField(widget=forms.HiddenInput, max_length=32)
    name = forms.CharField(widget=forms.HiddenInput, required=False, max_length=120)
    reason = forms.CharField(
        label="Reason for import",
        max_length=2000,
        help_text=REASON_HELP,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
