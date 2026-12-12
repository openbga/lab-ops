"""A signer sees the corrected statement before confirming it on a second submission."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.test import Client
from django.urls import reverse

from accounts.tests.test_confirm_identity import page_data
from core import signing as signing_service
from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services

from .conftest import PASSWORD
from .test_concurrency import in_thread
from .test_review_reviews_round2_signing import form_payload, resulting_signature
from .test_review_reviews_round2_signing import signing as signing
from .test_reviews import fresh

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]


def test_name_corrected_after_comparison_is_redrawn_before_a_successful_retry(
    signing, client, director, make_user, monkeypatch
):
    action, document, version, url = signing
    original = form_payload(client.get(url), action)
    editor = make_user("round4-editor", "admin", is_staff=True, is_superuser=True)
    other = Client()
    other.force_login(editor)
    account_url = reverse("admin:accounts_user_change", args=[director.pk])
    account_form = other.get(account_url).context["adminform"].form
    correction = page_data(account_form, first_name="Dana", confirm_password=PASSWORD)
    check_password = signing_service.check_factors
    checked = []
    signoffs_before = SignOff.objects.count()
    event_type = "document.reviewed" if action == "review" else "document.version_approved"
    events = AuditEvent.objects.filter(action=event_type, object_id=str(document.pk))
    events_before = events.count()

    # The first request has compared the digest. Let account administration finish its
    # independent request just as this form starts checking the properly entered password.
    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as timing:

        def check_after_name_save(request, **details):
            response = pool.submit(in_thread(lambda: other.post(account_url, correction))).result(
                timeout=15
            )
            assert response.status_code == 302 and fresh(director).first_name == "Dana"
            result = check_password(request, **details)
            checked.append(result[1])
            return result

        timing.setattr(signing_service, "check_factors", check_after_name_save)
        refused = client.post(url, original)

    assert checked == [None]
    assert refused.status_code == 200
    form = refused.context["form"]
    assert list(form.non_field_errors()) == [services.SHOWN_CHANGED]
    assert SignOff.objects.count() == signoffs_before and events.count() == events_before
    assert fresh(document).revision == int(original["expected_revision"])
    assert refused.context["signer"].get_full_name() == "Dana"
    retry = form_payload(refused, action)
    assert retry["shown_digest"] != original["shown_digest"]
    if action == "review":
        assert form["note"].value() == original["note"]
        assert form["outcome"].value() == original["outcome"]
    assert client.post(url, retry).status_code == 302
    signature = resulting_signature(action, version)
    assert signature.signer_name == "Dana" and signoffs.intact(signature)
    assert events.count() == events_before + 1
    assert events.latest("pk").after["sign_off"] == signature.pk
    assert SignOff.objects.count() == signoffs_before + 1
