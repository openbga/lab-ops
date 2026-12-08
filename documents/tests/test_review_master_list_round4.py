"""Follow the upgrade help on one synthetic draft across the release handoff."""

import json
import os
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit

import pytest
from django.conf import settings
from django.db import connection
from django.urls import reverse

from documents.models import Version

from .test_reading import post_version
from .test_review_master_list_round1_upgrade import ROOT
from .test_review_master_list_round1_upgrade import base_app as base_app
from .test_review_master_list_round3 import OLD_UPLOAD, on_way_facts
from .test_reviews import new_document
from .test_reviews_round1_resolution import browser


@pytest.mark.django_db(transaction=True)
def test_supervisor_checks_and_replaces_the_draft_after_upgrade(
    base_app, module_on, lead, team, pdf
):
    document = new_document(lead, team)
    session = browser(lead)
    upload = reverse("documents:version-add", args=[document.pk])
    detail = reverse("documents:detail", args=[document.pk])
    opened = session.get(upload)
    form = opened.context["form"]
    assert ("no", "No new reading needed") in form.fields["needs_reading"].choices
    fields = {field.name: field.value() for field in form.hidden_fields()}
    fields.update(label="A", change_summary="Corrected spelling.", needs_reading="no")

    name = connection.settings_dict["NAME"]
    assert name.startswith("test_")
    db = urlsplit(os.environ["DATABASE_URL"])
    env = dict(
        os.environ,
        DATABASE_URL=urlunsplit(db._replace(path="/" + name)),
        DJANGO_SETTINGS_MODULE="config.settings",
        PYTHONPATH=str(ROOT),
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("TEST_DATABASE_NAME", None)
    cookie = session.cookies[settings.SESSION_COOKIE_NAME].value
    old = subprocess.run(
        [sys.executable, "-c", OLD_UPLOAD],
        cwd=base_app,
        env=env,
        input=json.dumps([name, cookie, upload, fields]),
        text=True,
        capture_output=True,
        timeout=30,
        check=True,
    )
    redirects, status, panel = json.loads(old.stdout.splitlines()[-1])
    assert redirects == [[detail, 302]] and status == 200
    old_facts = on_way_facts(panel)
    assert old_facts["Version"] == "A" and old_facts["Status"] == "Draft"
    assert "Reading" not in old_facts

    saved = Version.objects.get(document=document)
    assert saved.needs_reading is True
    assert on_way_facts(session.get(detail).content.decode())["Reading"] == "People need to read it"
    withdraw = reverse("documents:version-withdraw", args=[document.pk, saved.pk])
    revision = session.get(withdraw).context["form"]["expected_revision"].value()
    assert (
        session.post(
            withdraw, {"expected_revision": revision, "reason": "Correct reading choice."}
        ).status_code
        == 302
    )
    assert post_version(session, document, pdf, label="A", needs_reading="no").status_code == 302
    saved.refresh_from_db()
    assert saved.state == "withdrawn" and saved.needs_reading is True
    replacement = Version.objects.get(document=document, state="draft")
    assert replacement.pk != saved.pk and replacement.needs_reading is False
    assert on_way_facts(session.get(detail).content.decode())["Reading"] == "No new reading needed"
