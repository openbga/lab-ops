"""The batch-size guidance as the operator sees it in the Add files picker."""

import pytest
from helpers import field, sign_in
from playwright.sync_api import expect
from test_documentation import help_article
from test_nonconformance_files import owned_record

from nonconformance.models import RecordFile

pytestmark = pytest.mark.django_db(transaction=True)


def test_picker_batch_error_matches_the_add_files_help(page, demo):
    nc = owned_record()
    sign_in(page, "demo_technical", demo.password)
    page.goto(f"/quality/nonconformances/{nc.pk}/files/new/")
    picker = page.locator("input[type=file]")
    count = int(picker.get_attribute("data-max-files"))
    uploads = [
        {"name": f"reading-{i}.txt", "mimeType": "text/plain", "buffer": b"4 C"}
        for i in range(count)
    ]
    uploads.append({"name": "empty-reading.txt", "mimeType": "text/plain", "buffer": b""})
    field(page, "Description").fill("Shift readings")
    picker.set_input_files(uploads)
    page.locator("[name=reason]").fill("Record the supporting evidence.")
    page.get_by_role("button", name="Add files", exact=True).click()
    error = page.locator("[data-vr-files-problem]")
    expect(error).to_contain_text(f"Attach at most {count} files")
    assert not RecordFile.objects.filter(
        nonconformance=nc, original_name="empty-reading.txt"
    ).exists()
    message = error.inner_text()
    page.get_by_role("dialog").locator("[data-vr-documentation-toggle]").click()
    guide = help_article(page)
    expect(guide).to_have_attribute("data-vr-documentation-id", "nonconformance-files-add")
    if "empty-reading.txt" in message:
        assert "refused all at once without naming one" not in guide.text_content(), message
