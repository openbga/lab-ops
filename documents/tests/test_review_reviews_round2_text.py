"""Text limits apply to operators' logical lines across all controlled document forms."""

import pytest
from django.core.exceptions import ValidationError

from documents.forms import RetireForm, ReviewForm, ReviewPeriodForm, VersionForm, WithdrawForm


@pytest.mark.parametrize(
    ("form", "name"),
    [
        (VersionForm, "change_summary"),
        (WithdrawForm, "reason"),
        (RetireForm, "reason"),
        (ReviewPeriodForm, "reason"),
        (ReviewForm, "note"),
    ],
    ids=["upload", "withdraw", "retire", "period", "review"],
)
def test_mixed_line_endings_preserve_blank_lines_and_enforce_the_limit(form, name):
    field = form.base_fields[name]
    start = "One.\r\n\r\nTwo.\rThree.\n"
    normal = "One.\n\nTwo.\nThree.\n"
    tail = "ŷ" * (2000 - len(normal))
    assert field.clean(start + tail) == normal + tail
    with pytest.raises(ValidationError) as refused:
        field.clean(start + tail + ".")
    assert refused.value.error_list[0].code == "max_length"
    assert refused.value.error_list[0].params["show_value"] == 2001
