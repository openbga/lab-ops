from datetime import date

from django import forms


def month_key(month):
    return f"{month.year:04d}-{month.month:02d}"


class ReportMonthForm(forms.Form):
    month = forms.RegexField(
        regex=r"\A[0-9]{4}-[0-9]{2}\Z",
        label="Month",
        help_text="Use YYYY-MM.",
        strip=False,
        error_messages={"invalid": "Enter a month in YYYY-MM format."},
        widget=forms.TextInput(
            attrs={"placeholder": "YYYY-MM", "autocomplete": "off", "spellcheck": "false"}
        ),
    )

    def __init__(self, *args, today, **kwargs):
        self.current = today.replace(day=1)
        super().__init__(*args, initial={"month": month_key(self.current)}, **kwargs)

    def clean_month(self):
        if hasattr(self.data, "getlist") and len(self.data.getlist("month")) != 1:
            raise forms.ValidationError("Enter one month.")
        try:
            value = date.fromisoformat(f"{self.cleaned_data['month']}-01")
        except ValueError:
            raise forms.ValidationError("Enter a valid calendar month.") from None
        if value > self.current:
            raise forms.ValidationError("Choose the current month or an earlier month.")
        return value
