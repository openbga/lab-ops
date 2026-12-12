"""Signing and redrawing genuine synthetic approval and review forms during account changes."""

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.urls import reverse

from accounts.models import SignInEvent, User
from core import signoffs
from core.models import AuditEvent, SignOff
from documents import services
from documents.models import Document, Review

from .conftest import PASSWORD
from .test_concurrency import in_thread
from .test_review_reviews_round1_concurrent import backend_pid, wait_for_blocker
from .test_reviews import fresh, in_effect, new_document, submit, upload

pytestmark = [pytest.mark.django_db, pytest.mark.confirmation]


class HiddenInputs(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.fields = {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        field = dict(attrs)
        if tag == "input" and field.get("type") == "hidden":
            if field.get("name") in {
                "shown_digest",
                "expected_revision",
                "signing_policy_revision",
                "history_boundary",
            }:
                self.fields[field["name"]] = field["value"]


@pytest.fixture(params=["approve", "review"])
def signing(request, module_on, lead, team, director, pdf, client):
    doc = new_document(lead, team)
    if request.param == "approve":
        version = upload(lead, doc, pdf)
        submit(lead, doc, version)
    else:
        version = in_effect(lead, director, doc, pdf)
    url = reverse(f"documents:version-{request.param}", args=[doc.pk, version.pk])
    client.force_login(director)
    return request.param, doc, version, url


def form_payload(response, action, password=PASSWORD):
    assert response.status_code == 200
    data = HiddenInputs(response).fields
    assert set(data) == {
        "expected_revision",
        "shown_digest",
        "signing_policy_revision",
        "history_boundary",
    }
    data["reason"] = "Reviewed the version and its recorded facts."
    data["confirm_username"] = response.wsgi_request.user.username
    data["confirm_password"] = password
    if action == "review":
        data.update(outcome="revision_needed", note="Synthetic reference needs revision.")
    return data


def resulting_signature(action, version):
    if action == "approve":
        return fresh(version).approval
    return Review.objects.get(version=version).sign_off


def set_name(user, first_name):
    user.first_name = first_name
    user.save(update_fields=["first_name"])


def test_name_change_is_explained_before_an_attempt_is_counted(signing, client, director):
    action, _, version, url = signing
    opened = client.get(url)
    signature_count = SignOff.objects.count()
    set_name(director, "Renée")

    refused = client.post(url, form_payload(opened, action, password="synthetic-typo"))
    form = refused.context["form"]
    assert services.SHOWN_CHANGED in form.non_field_errors()
    assert SignOff.objects.count() == signature_count
    assert not Review.objects.filter(version=version).exists()
    failures = SignInEvent.objects.filter(user=director, kind="reauth_failed")
    assert list(failures.values_list("kind", "factor")) == []


def test_repeated_name_changes_require_the_signer_to_see_the_final_name(signing, client, director):
    action, _, version, url = signing
    page = client.get(url)
    original_count = SignOff.objects.count()
    for name in ("Renée", "Robin"):
        shown = form_payload(page, action)
        set_name(director, name)
        page = client.post(url, shown)
        assert page.status_code == 200
        assert list(page.context["form"].non_field_errors()) == [services.SHOWN_CHANGED]
        assert name.encode() in page.content
        assert SignOff.objects.count() == original_count
        assert HiddenInputs(page).fields["shown_digest"] != shown["shown_digest"]
        if action == "review":
            assert page.context["form"]["note"].value() == shown["note"]
    assert client.post(url, form_payload(page, action)).status_code == 302
    signature = resulting_signature(action, version)
    assert signature.signer_name == "Robin" and signature.signed_by_id == director.pk
    assert signoffs.intact(signature)
    if action == "review":
        assert signoffs.signed(signature)["record"]["review"]["note"] == shown["note"]


def test_title_edit_and_name_change_redraw_the_document_and_advance_both_hidden_fields(
    signing, lead, client, director
):
    action, doc, version, url = signing
    opened = client.get(url)
    original = form_payload(opened, action)
    services.edit_document(
        actor=lead,
        document=doc,
        title="Revised synthetic title",
        owner_team=doc.owner_team,
        expected_revision=int(original["expected_revision"]),
        reason="Correct the details of the synthetic document.",
    )
    set_name(director, "Renée")
    refused = client.post(url, original)
    assert list(refused.context["form"].non_field_errors()) == [services.STALE]
    assert b"Revised synthetic title" in refused.content and "Renée".encode() in refused.content
    redrawn = form_payload(refused, action)
    assert int(redrawn["expected_revision"]) == int(original["expected_revision"]) + 1
    assert redrawn["shown_digest"] != original["shown_digest"]
    assert client.post(url, redrawn).status_code == 302
    signed = signoffs.signed(resulting_signature(action, version))
    assert (signed["record"]["document"]["title"], signed["signer"]["name"]) == (
        "Revised synthetic title",
        "Renée",
    )


def test_legacy_approval_form_acquires_current_digest_before_signing(
    module_on, lead, team, director, pdf, client
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    url = reverse("documents:version-approve", args=(document.pk, version.pk))
    client.force_login(director)
    old_fields = {
        "expected_revision": fresh(document).revision,
        "confirm_password": "synthetic-typo",
    }
    refused = client.post(url, old_fields)
    assert services.SHOWN_CHANGED in refused.context["form"].non_field_errors()
    assert not fresh(version).approval_id
    current_fields = form_payload(refused, "approve")
    set_name(director, "Maya")
    renamed = client.post(url, current_fields)
    assert list(renamed.context["form"].non_field_errors()) == [services.SHOWN_CHANGED]
    assert client.post(url, form_payload(renamed, "approve")).status_code == 302
    signature = resulting_signature("approve", version)
    assert signature.meaning == "approved" and signature.signer_name == "Maya"
    assert AuditEvent.objects.filter(action="document.version_approved").count() == 1


def test_old_approval_post_requires_current_factors_and_record_before_signing(
    module_on, lead, team, director, pdf, client
):
    document = new_document(lead, team)
    version = upload(lead, document, pdf)
    submit(lead, document, version)
    url = reverse("documents:version-approve", args=[document.pk, version.pk])
    client.force_login(director)
    # Before the change, approval POSTs carried just the revision and the password.
    legacy = {"expected_revision": fresh(document).revision, "confirm_password": PASSWORD}
    set_name(director, "Mara")
    refused = client.post(url, legacy)
    assert refused.status_code == 200 and not fresh(version).approval_id
    done = client.post(url, form_payload(refused, "approve"), follow=True)
    assert done.redirect_chain == [(reverse("documents:detail", args=[document.pk]), 302)]
    assert "Version approved. Set the day it takes effect next." in {
        str(message) for message in done.context["messages"]
    }
    signature = resulting_signature("approve", version)
    assert signature.signer_name == "Mara" and signature.meaning == "approved"
    assert signoffs.intact(signature)


@pytest.mark.django_db(transaction=True)
def test_signing_waiting_for_document_recognizes_a_completed_name_correction(
    signing, client, director
):
    """A name correction can complete while an ordinary document-row read is waiting."""
    action, document, version, url = signing
    form = form_payload(client.get(url), action)
    pids = Queue()

    def decide():
        pids.put(backend_pid())
        kwargs = {
            "actor": director,
            "version_id": version.pk,
            "document": document,
            "shown_digest": form["shown_digest"],
            "expected_revision": int(form["expected_revision"]),
            "reason": form["reason"],
            "password_hash": director.password,
        }
        try:
            if action == "approve":
                services.approve_version(**kwargs)
            else:
                services.review_version(outcome=form["outcome"], note=form["note"], **kwargs)
        except ValidationError as error:
            return error.messages
        return []

    def correct_name():
        pids.put(backend_pid())
        set_name(User.objects.get(pk=director.pk), "Mara")

    with ThreadPoolExecutor(2) as pool:
        with transaction.atomic():
            Document.objects.select_for_update().get(pk=document.pk)
            decision = pool.submit(in_thread(decide))
            signing_pid = pids.get(timeout=10)
            wait_for_blocker(signing_pid, backend_pid())
            correction = pool.submit(in_thread(correct_name))
            correction_pid = pids.get(timeout=10)
            # Either the name is held through signing or the decision must pick up the change.
            deadline = monotonic() + 10
            with connection.cursor() as cursor:
                while not correction.done():
                    cursor.execute("SELECT pg_blocking_pids(%s)", [correction_pid])
                    if signing_pid in cursor.fetchone()[0]:
                        break
                    assert monotonic() < deadline, "No commit or lock wait from the name correction"
                    sleep(0.01)
            corrected_while_waiting = correction.done()
            if corrected_while_waiting:
                correction.result()
                assert fresh(director).first_name == "Mara"
        refusals = decision.result(timeout=10)
        correction.result(timeout=10)
    if corrected_while_waiting:
        stored = None if refusals else resulting_signature(action, version).signer_name
        assert refusals == [services.SHOWN_CHANGED], (
            f"Name committed before signing: {fresh(director).get_full_name()!r}; "
            f"name in the new signature: {stored!r}"
        )
    else:
        assert refusals == []
        assert resulting_signature(action, version).signer_name == director.username
