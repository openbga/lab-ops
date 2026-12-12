"""Mixed-release upload history, the documented post-upload check and CSV field boundaries."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.conf import settings
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils.html import strip_tags

from core.models import AuditEvent
from documents import views
from documents.models import Version

from .test_master_list_round1_resolution import csv_rows
from .test_reading import PREVIOUS, post_version
from .test_review_master_list_round1_upgrade import base_app as base_app
from .test_review_master_list_round1_upgrade import old_request as old_request
from .test_reviews import fresh, new_document
from .test_reviews_round1_resolution import browser


def on_way_facts(html):
    panel = html[html.index('id="on-way-heading"') :].split("</section>", 1)[0]
    pairs = re.findall(r"<dt>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", panel, re.S)
    return {strip_tags(name): " ".join(strip_tags(value).split()) for name, value in pairs}


@pytest.mark.django_db(transaction=True)
def test_history_distinguishes_uploads_reusing_one_label_across_releases(
    module_on, lead, director, tech, team, pdf, old_request
):
    document = new_document(lead, team)
    args = [document.pk]
    data = {"label": "A", "change_summary": "Synthetic filing update."}

    def upload_and_withdraw():
        assert old_request(lead, "version-add", args, data)["status"] == 302
        pk = (
            Version.objects.filter(document=document, state="draft")
            .values_list("pk", flat=True)
            .get()
        )
        result = old_request(
            lead, "version-withdraw", [document.pk, pk], {"reason": "Replaced draft."}
        )
        assert result["status"] == 302
        return pk

    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(PREVIOUS)
        pre_upgrade = upload_and_withdraw()
    finally:
        MigrationExecutor(connection).migrate(latest)
    during_upgrade = upload_and_withdraw()
    session = browser(lead)
    assert (
        post_version(session, fresh(document), pdf, **data, needs_reading="no").status_code == 302
    )
    assert list(
        Version.objects.filter(document=document)
        .order_by("pk")
        .values_list("needs_reading", flat=True)
    ) == [None, True, False]
    current = Version.objects.get(document=document, state="draft")
    events = AuditEvent.objects.filter(
        object_type="documents.document",
        object_id=str(document.pk),
        action="document.version_added",
    ).order_by("occurred_at", "pk")
    original = list(events.values())
    assert [e["after"]["version"] for e in original] == [pre_upgrade, during_upgrade, current.pk]
    assert [e["after"].get("needs_reading", "absent") for e in original] == [
        "absent",
        "absent",
        False,
    ]
    detail_url = reverse("documents:detail", args=args)
    lines = ["Version A", "Version A, people need to read it", "Version A, no new reading needed"]
    for reader, expected in ((lead, lines), (director, lines), (tech, [])):
        page = browser(reader).get(detail_url)
        assert page.status_code == 200
        history = page.context["history"]
        assert [
            entry["detail"] for entry in history if entry["title"] == "Version uploaded"
        ] == expected
        assert all(
            entry["detail"] == "Version A"
            for entry in history
            if entry["title"] == "Version withdrawn"
        )
        if expected:
            assert on_way_facts(page.content.decode())["Reading"] == "No new reading needed"
    assert list(events.values()) == original


# Execute the real older release's upload and follow its redirect on that same release.
OLD_UPLOAD = """
import json, sys
import django
django.setup()
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client
from documents.models import Version
from documents.sample import text_pdf

name, cookie, url, data = json.load(sys.stdin)
assert connection.settings_dict["NAME"] == name
assert "needs_reading" not in {f.name for f in Version._meta.fields}
settings.ALLOWED_HOSTS = ["testserver"]
settings.STORAGES["staticfiles"]={"BACKEND":"django.contrib.staticfiles.storage.StaticFilesStorage"}
client = Client()
client.cookies[settings.SESSION_COOKIE_NAME] = cookie
data["upload"] = SimpleUploadedFile("filing.pdf", text_pdf(["Example filing record"]))
result = client.post(url, data, follow=True)
html = result.content.decode()
panel = html[html.index('id="on-way-heading"'):].split("</section>", 1)[0]
print(json.dumps([result.redirect_chain, result.status_code, panel]))
"""


@pytest.mark.django_db(transaction=True)
def test_upgrade_help_points_to_a_reading_value_on_the_page_after_upload(
    base_app, module_on, lead, team
):
    document = new_document(lead, team)
    session = browser(lead)
    add_url = reverse("documents:version-add", args=[document.pk])
    detail_url = reverse("documents:detail", args=[document.pk])
    opened = session.get(add_url)
    form = opened.context["form"]
    fields = {field.name: field.value() for field in form.hidden_fields()}
    fields.update(
        label="A", change_summary="First issue.", needs_reading=form["needs_reading"].value()
    )
    assert fields["needs_reading"] == "yes"
    name = connection.settings_dict["NAME"]
    assert name.startswith("test_")
    db = urlsplit(os.environ["DATABASE_URL"])
    env = {
        **os.environ,
        "DATABASE_URL": urlunsplit(db._replace(path="/" + name)),
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    env.pop("TEST_DATABASE_NAME", None)
    cookie = session.cookies[settings.SESSION_COOKIE_NAME].value
    process = subprocess.run(
        [sys.executable, "-c", OLD_UPLOAD],
        cwd=base_app,
        env=env,
        input=json.dumps([name, cookie, add_url, fields]),
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    redirects, status, old_panel = json.loads(process.stdout.splitlines()[-1])
    assert redirects == [[detail_url, 302]] and status == 200
    version = Version.objects.get(document=document)
    assert version.needs_reading is True and version.state == "draft"
    new_facts = on_way_facts(session.get(detail_url).content.decode())
    assert new_facts["Reading"] == "People need to read it"
    old_facts = on_way_facts(old_panel)
    assert old_facts["Version"] == "A" and old_facts["Status"] == "Draft"
    # Tie the assertion to the new mixed-release instruction served with the upload form.
    # Qualifying the instruction for older detail pages can resolve the discrepancy too.
    guidance = opened.context["page_documentation"]
    assert guidance["id"] == "documents-version-add"
    unqualified_rule = (
        "While the application is being upgraded, an upload handled by the previous release "
        "records People need to read it whatever you chose. Check Reading under Version on its "
        "way on the document's page; if it does not show your choice, withdraw the draft "
        "and upload it again."
    )
    if any(
        item["description"] == unqualified_rule
        for section in guidance["sections"]
        for item in section.get("items", [])
    ):
        assert old_facts.get("Reading") == new_facts["Reading"], (
            f"After the redirect the previous release shows {list(old_facts)} for the saved draft"
        )


def test_whitespace_boundaries_preserve_the_entire_original_cell():
    # Python's whitespace repertoire, including the Unicode separators and C0 separators.
    whitespace = (
        "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
        + "".join(chr(value) for value in range(0x2000, 0x200B))
        + "\u2028\u2029\u202f\u205f\u3000"
    )
    for char in whitespace:
        prefix = "\u2009" + char * 2 + "\xa0"
        for mark in ("=", "+", "-", "@", "＝", "＋", "－", "＠", "\t", "\r", "\n"):
            value = prefix + mark + "Filing"
            assert views._cell(value) == "'" + value, repr(value)
        for suffix in ("", "Filing", "'Filing"):
            value = prefix + suffix
            expected = "'" + value if char in "\t\r\n" else value
            assert views._cell(value) == expected, repr(value)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name, marked",
    [
        ("\u2002" * 78 + "\rA", True),
        ("\u2002" * 80, False),
        ("\u2002\u200b+Filing", False),
        ("Filing\r\nRevised", False),
    ],
)
def test_team_name_round_trips_at_the_whitespace_boundary(module_on, lead, team, name, marked):
    team.name = name
    team.save(update_fields=["name"])
    new_document(lead, team)
    (row,) = csv_rows(browser(lead).get(reverse("documents:master-list")))
    assert row["Owner team"] == ("'" if marked else "") + name
