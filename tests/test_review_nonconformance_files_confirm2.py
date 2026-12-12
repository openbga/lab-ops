"""Check the revised guidance against the forms the operator receives."""

from xml.etree.ElementTree import Element, tostring

from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import get_template

from core.page_docs import document_for_route
from desk.tests.test_kept_typing import browser_for
from nonconformance import services
from nonconformance.models import RecordFile
from nonconformance.tests import conftest as fixtures
from nonconformance.tests import test_files as files
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls, keep_page
from nonconformance.tests.test_review_round1 import nc_url

owned = files.owned
make_user = fixtures.make_user
agent = fixtures.agent
lead = fixtures.lead
module_on = fixtures.module_on
quick_password_hasher = fixtures.quick_password_hasher


def test_closed_record_help_describes_what_an_already_open_add_form_says(owned, agent, lead):
    reader = browser_for(agent)
    url = nc_url("files-add", owned.pk)
    drawn = PostedControls(reader.get(url)).values
    closed = files.close_record(owned, agent, lead)
    refused = reader.post(
        url,
        {
            **drawn,
            "reason": "Preserve the supporting evidence.",
            "description": "Shift log",
            "files": SimpleUploadedFile("shift.txt", b"4 C"),
        },
    )
    assert (
        refused.status_code == 200 and PostedControls(refused).values["description"] == "Shift log"
    )
    assert services.STALE in refused.context["form"].non_field_errors()
    assert files.fresh(closed).revision == closed.revision
    assert not RecordFile.objects.filter(nonconformance=closed).exists()
    guide = document_for_route("nonconformance:detail")
    rules = next(section for section in guide["sections"] if section["title"] == "Rules")
    closed_help = next(
        item["description"] for item in rules["items"] if item["label"] == "Closed record"
    )
    if "are refused and say it is closed" in closed_help and "stale" not in closed_help.lower():
        assert "closed" in files.main(refused).lower(), refused.context["form"].non_field_errors()


def test_detail_template_accounts_for_a_kept_form_opened_from_the_record(owned, agent, lead):
    reader = browser_for(agent)
    url = nc_url("files-add", owned.pk)
    original = keep_page(reader, agent, reader.get(url), {"description": "Instrument check"})
    files.add(lead, owned)
    record = reader.get(nc_url("detail", owned.pk))
    assert f'href="{url}"' in files.main(record)
    returned = PostedControls(reader.get(url)).values
    assert returned["description"] == "Instrument check"
    assert (
        int(returned["expected_revision"])
        == int(original["expected_revision"])
        < record.context["nc"].revision
    )
    source = get_template("nonconformance/nonconformance_detail.html").template.source
    comment = source.partition("{% comment %}")[2].partition("{% endcomment %}")[0]
    if "each form opened from this page takes the record's revision when the form opens" in comment:
        assert any(term in comment for term in ("kept", "restored", "fresh form")), returned[
            "expected_revision"
        ]


def test_intake_reference_accounts_for_text_starting_with_an_instrument_element(owned, agent):
    reader = browser_for(agent)
    url = nc_url("files-add", owned.pk)
    drawn = reader.get(url)
    sample = Element("temperature", unit="C")
    sample.text = "4"
    result = reader.post(
        url,
        {
            **PostedControls(drawn).values,
            "reason": "Preserve the supporting evidence.",
            "description": "Temperature export",
            "files": SimpleUploadedFile("shift.txt", tostring(sample)),
        },
    )
    if result.status_code == 302:
        assert result.url == nc_url("detail", owned.pk)
        assert RecordFile.objects.get(nonconformance=owned).content_type == "text/plain"
        assert "must not start like a web page or markup" not in drawn.text, (
            "The temperature export starts with an XML element and was saved as text/plain."
        )
    else:
        assert result.status_code == 200 and result.context["form"].has_error("files")
