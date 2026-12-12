"""The signer a version records when it becomes available for an ordinary signing."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from django.db import transaction
from django.urls import reverse

from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Version

from .test_concurrency import in_thread
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker
from .test_review_reviews_round2_signing import form_payload, resulting_signature, set_name
from .test_review_reviews_round2_signing import signing as signing
from .test_reviews import fresh, new_document, submit, upload

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.confirmation]


def finish_name_correction_while_signing_waits(monkeypatch, version, director, name, sign):
    # Identify the real signing connection even for HTTP, where Django manages connections
    # at the request boundary. Leave the actual version query and its lock untouched.
    signing_pid = Queue()
    lock_version = services._version

    def identify_connection(*args):
        signing_pid.put(backend_pid())
        return lock_version(*args)

    monkeypatch.setattr(services, "_version", identify_connection)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Version.objects.select_for_update().get(pk=version.pk)
            signing_result = pool.submit(in_thread(sign))
            wait_for_blocker(signing_pid.get(timeout=15), backend_pid())
            set_name(fresh(director), name)
        return signing_result.result(timeout=15)


def test_restored_displayed_name_accepts_the_original_decision(
    signing, director, client, monkeypatch
):
    action, document, version, url = signing
    name = "Mara"
    set_name(director, name)
    shown = form_payload(client.get(url), action)
    expected_revision = int(shown["expected_revision"])
    set_name(director, "Maria")
    before = SignOff.objects.count()

    def sign():
        kwargs = {
            "actor": director,
            "document": document,
            "version_id": version.pk,
            "shown_digest": shown["shown_digest"],
            "expected_revision": expected_revision,
            "reason": shown["reason"],
            "password_hash": director.password,
        }
        if action == "approve":
            return services.approve_version(**kwargs)
        return services.review_version(**kwargs, outcome=shown["outcome"], note=shown["note"])

    finish_name_correction_while_signing_waits(monkeypatch, version, director, name, sign)
    signature = resulting_signature(action, version)
    assert signature.signed_by_id == director.pk and signature.signer_name == name
    assert signoffs.intact(signature)
    assert SignOff.objects.count() == before + 1
    assert fresh(document).revision == expected_revision + 1
    event = AuditEvent.objects.get(after__sign_off=signature.pk)
    assert event.actor_id == director.pk and event.after["checksum"] == signature.checksum
    if action == "review":
        assert signoffs.signed(signature)["record"]["review"]["note"] == shown["note"]


def test_approval_requires_fresh_review_of_name_corrected_while_waiting_for_the_version(
    module_on, lead, director, team, pdf, client, monkeypatch
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    client.force_login(director)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    payload = form_payload(client.get(url), "approve")
    response = finish_name_correction_while_signing_waits(
        monkeypatch, version, director, "Mara", lambda: client.post(url, payload)
    )
    assert response.status_code == 200 and not fresh(version).approval_id
    assert services.SHOWN_CHANGED in response.context["form"].non_field_errors()
    response = client.post(url, form_payload(response, "approve"))
    assert response.status_code == 302
    assert response.url == reverse("documents:detail", args=[document.pk])
    signature = resulting_signature("approve", version)
    assert signature.meaning == "approved" and signature.signer_name == "Mara"
    assert signature.signed_by_id == director.pk and signoffs.intact(signature)
    event = AuditEvent.objects.get(action="document.version_approved", after__sign_off=signature.pk)
    assert event.actor_id == director.pk and event.after["checksum"] == signature.checksum
