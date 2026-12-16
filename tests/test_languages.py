"""Interface languages (core.languages, accounts.language): each signed-in account chooses its own;
everyone else sees English, and dates and numbers keep the English formats in every language."""

import ast
import datetime
import gettext
import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import formats, translation

from accounts.models import User
from core import languages, preferences
from core.models import AuditEvent, UserPreference

pytestmark = pytest.mark.django_db

ROOT = Path(settings.BASE_DIR)
OTHER = [code for code in languages.codes() if code != languages.DEFAULT]
URL = "/account/language/"


def choose(client, code):
    return client.post(reverse("account-language"), {"language": code})


def html_root(page):
    return re.search(r"<html [^>]*>", page.text).group(0)


def test_route_is_the_documented_address():
    assert reverse("account-language") == URL


def test_english_is_unchanged_for_a_person_who_chose_nothing(client, staff):
    for user in (None, staff("reader", "technical")):
        if user is not None:
            client.force_login(user)
        page = client.get(
            reverse("account_login") if user is None else reverse("account-sessions"),
            HTTP_ACCEPT_LANGUAGE="fr, ar;q=0.9",  # the browser's languages are not read
        )
        assert page.status_code == 200
        assert '<html lang="en" dir="ltr"' in html_root(page)
        assert page["Content-Language"] == "en"
        assert "bootstrap.rtl" not in page.text
    assert translation.get_language() == settings.LANGUAGE_CODE  # nothing leaks past the request


def test_portal_account_chooses_a_language_recorded_and_kept_across_sessions(
    client, client_org, portal_user
):
    user = portal_user(client_org)
    client.force_login(user)
    page = client.get(URL)
    assert page.status_code == 200
    assert 'class="vr-portal' in page.text  # the client's own shell
    assert 'lang="ar" dir="rtl">العربيّة</span>' in page.text
    assert page.context["form"]["language"].value() == "en"

    saved = choose(client, "fr")
    assert saved.status_code == 302 and saved.url == URL
    row = UserPreference.objects.get(user=user, key=preferences.LANGUAGE_KEY)
    assert row.value == "fr"
    event = AuditEvent.objects.get(action="account.language_changed")
    assert event.actor == user
    assert event.before == {"language": "en"} and event.after == {"language": "fr"}

    page = client.get(URL)
    assert '<html lang="fr" dir="ltr"' in html_root(page)
    assert page["Content-Language"] == "fr"
    assert "Langue enregistrée." in page.text  # the confirmation, in the language just chosen
    assert "Se déconnecter" in page.text and "Accueil" in page.text  # account and portal menus
    assert page.context["form"]["language"].value() == "fr"

    other = HttpClient()
    other.force_login(user)  # another browser: same choice
    assert '<html lang="fr"' in html_root(other.get(URL))

    choose(client, "fr")
    assert AuditEvent.objects.filter(action="account.language_changed").count() == 1  # no change
    choose(client, "en")  # back to the default: nothing stored
    assert not UserPreference.objects.filter(user=user, key=preferences.LANGUAGE_KEY).exists()
    assert '<html lang="en" dir="ltr"' in html_root(client.get(URL))


def test_arabic_and_urdu_read_right_to_left(client, staff):
    client.force_login(staff("reader", "technical"))
    for code in OTHER:
        choose(client, code)
        page = client.get(reverse("account-sessions"))
        rtl = code in ("ar", "ur")
        assert f'<html lang="{code}" dir="{"rtl" if rtl else "ltr"}"' in html_root(page)
        assert ("bootstrap.rtl.min." in page.text) is rtl
        assert ("bootstrap.min." in page.text) is not rtl


def test_refuses_an_unknown_language_and_ignores_an_unreadable_stored_one(client, staff):
    user = staff("reader", "technical")
    client.force_login(user)
    for posted in ({}, {"language": "de"}, {"language": "en-us"}):
        page = client.post(URL, posted)
        assert page.status_code == 200 and "language" in page.context["form"].errors
    assert not AuditEvent.objects.filter(action="account.language_changed").exists()
    UserPreference.objects.create(user=user, key=preferences.LANGUAGE_KEY, value="de")
    page = client.get(URL)
    assert '<html lang="en"' in html_root(page)
    assert page.context["form"]["language"].value() == "en"
    # Only the Language page writes it: the generic preference endpoint refuses the key.
    refused = client.post(
        reverse("preference"),
        {"key": preferences.LANGUAGE_KEY, "value": "fr"},
        content_type="application/json",
    )
    assert refused.status_code == 400


def test_signed_out_visitor_is_sent_to_sign_in(client):
    page = client.get(URL)
    assert page.status_code == 302 and reverse("account_login") in page.url
    assert client.post(URL, {"language": "fr"}).status_code == 302
    assert not UserPreference.objects.exists()


def test_shared_demonstration_account_keeps_the_choice_in_the_sign_in(client, staff):
    user = staff("demo_shared", "technical")
    User.objects.filter(pk=user.pk).update(credentials_locked=True)
    client.force_login(user)
    other = HttpClient()
    other.force_login(user)  # another visitor of the same account
    assert choose(client, "ar").status_code == 302
    assert not UserPreference.objects.filter(user=user).exists()
    assert '<html lang="ar" dir="rtl"' in html_root(client.get(URL))
    assert '<html lang="en" dir="ltr"' in html_root(other.get(URL))
    event = AuditEvent.objects.get(action="account.language_changed")
    assert event.before == {"language": "en"} and event.after == {"language": "ar"}


def test_menu_offers_the_page_to_every_signed_in_account(client, staff, client_org, portal_user):
    for user in (staff("reader", "technical"), portal_user(client_org)):
        client.force_login(user)
        assert f'href="{URL}"' in client.get(reverse("account-sessions")).text


FORMATS = (
    "DATE_FORMAT",
    "DATETIME_FORMAT",
    "SHORT_DATE_FORMAT",
    "TIME_FORMAT",
    "DATE_INPUT_FORMATS",
    "DATETIME_INPUT_FORMATS",
    "DECIMAL_SEPARATOR",
    "THOUSAND_SEPARATOR",
    "NUMBER_GROUPING",
    "FIRST_DAY_OF_WEEK",
)


@pytest.mark.parametrize("code", OTHER)
def test_dates_and_numbers_keep_the_english_formats(code):
    """Words such as month names follow the language; the formats themselves do not."""
    with translation.override("en"):
        expected = [formats.get_format(name) for name in FORMATS]
        number = formats.number_format(Decimal("12345.67"), 2, force_grouping=True)
    with translation.override(code):
        assert [formats.get_format(name) for name in FORMATS] == expected
        assert formats.localize(Decimal("12345.67")) == "12345.67"
        assert formats.number_format(Decimal("12345.67"), 2, force_grouping=True) == number
        assert formats.date_format(datetime.date(2026, 12, 16), "Y-m-d") == "2026-12-16"


# The catalogs: every entry translated, compiled from the current text, with the same
# placeholders and tags as the English.


def _read_po(path):
    """{(context, msgid): msgstr or (msgstr[0], ...)} of a .po file, with its flags."""
    entries, current, field, fuzzy = {}, {}, None, False

    def close():
        nonlocal current, fuzzy
        if "msgid" in current and current["msgid"]:
            plural = sorted(key for key in current if key.startswith("msgstr["))
            value = tuple(current[key] for key in plural) if plural else current["msgstr"]
            entries[(current.get("msgctxt"), current["msgid"])] = (value, fuzzy, current)
        current, fuzzy = {}, False

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            close()
        elif line.startswith("#,"):
            fuzzy = fuzzy or "fuzzy" in line
        elif line.startswith("#"):
            continue
        elif line.startswith('"'):
            current[field] += ast.literal_eval(line)
        else:
            field, _space, text = line.partition(" ")
            current[field] = ast.literal_eval(text)
    close()
    return entries


def _catalogs():
    return sorted((ROOT / "locale").glob("*/LC_MESSAGES/django.po"))


def test_every_language_has_a_catalog():
    found = {path.parts[-3] for path in _catalogs()}
    assert found == {translation.to_locale(code) for code in OTHER}


@pytest.mark.parametrize("path", _catalogs(), ids=lambda path: path.parts[-3])
def test_catalog_is_complete_and_compiled(path):
    entries = _read_po(path)
    assert entries
    with (path.with_suffix(".mo")).open("rb") as compiled:
        mo = gettext.GNUTranslations(compiled)
    for (context, msgid), (value, fuzzy, raw) in entries.items():
        assert not fuzzy, msgid
        forms = value if isinstance(value, tuple) else (value,)
        assert all(forms), f"untranslated: {msgid!r}"
        source = (msgid, raw.get("msgid_plural", msgid))
        for form in forms:
            for pattern in (r"%\(\w+\)s", r"</?[a-z][^>]*>", r"\{\}"):
                found = sorted(re.findall(pattern, form))
                assert found in (sorted(re.findall(pattern, text)) for text in source), (
                    f"{msgid!r} → {form!r}: {pattern}"
                )
        key = msgid if context is None else f"{context}\x04{msgid}"
        if isinstance(value, tuple):
            assert tuple(mo._catalog[(key, n)] for n in range(len(value))) == value
        else:
            assert mo._catalog[key] == value, f"recompile the catalog: {msgid!r}"
    stale = {key for key in mo._catalog if key != "" and not isinstance(key, tuple)}
    stale -= {msgid if c is None else f"{c}\x04{msgid}" for c, msgid in entries}
    assert not stale, f"compiled text no longer in the catalog: {stale}"


def test_catalogs_list_the_same_text():
    keys = [set(_read_po(path)) for path in _catalogs()]
    assert all(key == keys[0] for key in keys)


def test_image_carries_the_compiled_catalogs():
    rules = (ROOT / ".dockerignore").read_text().split()
    assert "!locale/*/LC_MESSAGES/django.mo" in rules


def test_notices_to_other_people_are_worded_in_the_deployment_language(staff, monkeypatch):
    """The first attempt runs inside the request of the person who made the change."""
    from jobs import outbox

    recipient = staff("recipient", "technical")
    notice = outbox.record(
        recipient=recipient,
        topic="desk.request",
        object_id=1,
        reference="REQ-000001",
        events=["assigned"],
    )
    seen = []

    def handler(found):
        seen.append(translation.get_language())

    monkeypatch.setattr(outbox, "mail_enabled", lambda: True)
    monkeypatch.setattr(outbox, "notice_handler", lambda topic: handler)
    with translation.override("fr"):
        assert outbox.attempt(notice.pk) == "not_sent"  # the handler found nothing to send
        assert translation.get_language() == "fr"  # the request's language is restored
    assert seen == [settings.LANGUAGE_CODE]


def test_records_and_exports_are_rendered_in_the_deployment_language(monkeypatch):
    """A printed or archived record reads the same whoever produced it (month names included)."""
    seen = []

    def render(*args, **kwargs):
        seen.append(translation.get_language())

    monkeypatch.setattr(languages, "render_to_string", render)
    with translation.override("ar"):
        languages.render_record("desk/record/report.html", {})
        assert translation.get_language() == "ar"
    assert seen == [settings.LANGUAGE_CODE]
    for module in ("desk/record/service.py", "labeval/packages.py", "core/record_history_views.py"):
        source = (ROOT / module).read_text()
        assert "render_record(" in source and "render_to_string(" not in source, module


def test_server_error_page_stays_english():
    from django.template.loader import get_template

    with translation.override("ar"):
        page = get_template("500.html").render({})
    assert '<html lang="en"' in page and ">Help<" in page and "مساعدة" not in page


def test_menu_toggle_carries_its_labels_in_the_language(client, staff):
    client.force_login(staff("reader", "technical"))
    choose(client, "fr")
    page = client.get(reverse("account-sessions")).text
    assert 'data-vr-label-expand="Développer le menu"' in page
    assert 'data-vr-label-collapse="Réduire le menu"' in page
