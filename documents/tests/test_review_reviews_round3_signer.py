"""Real approval and review submissions as an ordinary account correction commits."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import Client
from django.urls import reverse

from accounts.models import SignInEvent, User
from accounts.tests.test_confirm_identity import page_data
from core import signoffs
from core.models import SignOff
from documents import services, views
from documents.models import Version

from .conftest import PASSWORD
from .test_concurrency import in_thread
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker
from .test_review_reviews_round2_signing import (
    form_payload,
    resulting_signature,
    set_name,
)
from .test_review_reviews_round2_signing import (
    signing as signing,
)
from .test_reviews import fresh

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]


@pytest.mark.django_db(transaction=True)
def test_name_corrected_before_digest_comparison_preserves_password_attempt(
    signing, client, director, make_user, monkeypatch
):
    action, _, _, url = signing
    opened = client.get(url)
    submitted = form_payload(opened, action, password="synthetic-typo")
    manager = make_user("account-editor", "admin", is_staff=True, is_superuser=True)
    second_browser = Client()
    second_browser.force_login(manager)
    edit_url = reverse("admin:accounts_user_change", args=[director.pk])
    edit_form = second_browser.get(edit_url).context["adminform"].form
    correction = page_data(edit_form, first_name="Mara", confirm_password=PASSWORD)
    count = SignOff.objects.count()

    # Complete the other browser's already-open form just before the document lookup.
    # Django has resolved the signed-in account. The signing view has not compared the digest.
    read_document = views._document_or_404
    with ThreadPoolExecutor(max_workers=1) as pool:

        def read_after_correction(user, pk):
            monkeypatch.setattr(views, "_document_or_404", read_document)
            response = pool.submit(
                in_thread(lambda: second_browser.post(edit_url, correction))
            ).result(timeout=15)
            assert response.status_code == 302
            assert fresh(director).first_name == "Mara"
            return read_document(user, pk)

        monkeypatch.setattr(views, "_document_or_404", read_after_correction)
        refused = client.post(url, submitted)

    assert refused.status_code == 200 and SignOff.objects.count() == count
    assert services.SHOWN_CHANGED in refused.context["form"].non_field_errors()
    failures = list(
        SignInEvent.objects.filter(user=director, kind="reauth_failed").values_list(
            "kind", flat=True
        )
    )
    assert not failures, (
        f"Name correction committed before digest comparison. Sign-in events: {failures}"
    )


@pytest.mark.django_db(transaction=True)
def test_name_committed_during_version_lock_wait_is_current_at_signing(signing, client, director):
    action, document, version, url = signing
    submitted = form_payload(client.get(url), action)
    waiting_pid = Queue()

    def decide():
        waiting_pid.put(backend_pid())
        kwargs = dict(
            actor=director,
            document=document,
            version_id=version.pk,
            expected_revision=int(submitted["expected_revision"]),
            shown_digest=submitted["shown_digest"],
            reason=submitted["reason"],
            password_hash=director.password,
        )
        try:
            if action == "approve":
                services.approve_version(**kwargs)
            else:
                services.review_version(
                    **kwargs, outcome=submitted["outcome"], note=submitted["note"]
                )
        except ValidationError as error:
            return error.messages
        return []

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Version.objects.select_for_update().get(pk=version.pk)
            decision = pool.submit(in_thread(decide))
            wait_for_blocker(waiting_pid.get(timeout=12), backend_pid())
            set_name(User.objects.get(pk=director.pk), "Mara")
        # Committing the name releases the version row the signing transaction was waiting for.
        errors = decision.result(timeout=12)

    if not errors:
        signed = resulting_signature(action, version)
        current_name = fresh(director).get_full_name()
        assert signed.signer_name == current_name, (
            f"Committed name {current_name!r}, signed name {signed.signer_name!r}"
        )
    assert services.SHOWN_CHANGED in errors


def test_stable_display_name_signs_with_updated_account_details(signing, client, director):
    action, _, version, url = signing
    set_name(director, "Mara")
    shown = form_payload(client.get(url), action)
    director.username = "mara.shift"
    director.email = "mara.shift@example.invalid"
    director.save(update_fields=["username", "email"])
    refused = client.post(url, shown)
    assert "confirm_username" in refused.context["form"].errors
    saved = client.post(url, {**shown, "confirm_username": director.username})
    assert saved.status_code == 302
    signature = resulting_signature(action, version)
    assert (signature.signed_by_id, signature.signer_name, signature.signer_username) == (
        director.pk,
        "Mara",
        "mara.shift",
    )
    assert signoffs.intact(signature)


def test_legacy_approval_checks_revision_before_password(
    client, module_on, lead, director, team, pdf
):
    from .test_reviews import new_document, submit, upload

    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    client.force_login(director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    revision = fresh(document).revision
    legacy = {"confirm_password": "synthetic-typo", "expected_revision": revision}
    services.edit_document(
        actor=lead,
        document=document,
        title="Updated review title",
        owner_team=document.owner_team,
        expected_revision=revision,
        reason="Correct the details of the synthetic document.",
    )
    refused = client.post(url, legacy)
    assert refused.status_code == 200
    assert list(refused.context["form"].non_field_errors()) == [services.STALE]
    assert not SignInEvent.objects.filter(user=director, kind="reauth_failed").exists()
    assert not SignOff.objects.exists()
    retry = form_payload(refused, "approve")
    assert retry["shown_digest"]
    assert client.post(url, retry).status_code == 302
    assert (
        signoffs.signed(resulting_signature("approve", version))["record"]["document"]["title"]
        == "Updated review title"
    )
