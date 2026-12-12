"""Staff access and the file, term and review forms for both kinds of agreement."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from agreements import services, suppliers
from agreements.models import Agreement, Outcome
from documents.services import laboratory_today
from region_access.models import RegionGrant, RegionPolicy

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]


def url(name, *args):
    return reverse(f"agreements:{name}", args=args)


def upload(pdf):
    return SimpleUploadedFile("private-title.pdf", pdf.data)


def terms(party):
    return {
        "title": "Courier service terms",
        "starts_on": laboratory_today(),
        "expected_revision": party.revision,
    }


def assignment(organization, tech):
    return {
        **terms(organization),
        "title": "Client contact agreement",
        "reviewer": tech.pk,
        "review_due_on": laboratory_today() - timedelta(days=1),
    }


@pytest.fixture
def agreement(manager, organization, tech, pdf):
    fields = assignment(organization, tech) | {"reviewer": tech}
    return services.create(actor=manager, client=organization, files=[pdf], **fields)


def test_client_form_upload_and_filtered_register(client, manager, organization, tech, pdf):
    client.force_login(manager)
    register = url("client-list", organization.pk)
    create = url("client-create", organization.pk)
    empty = client.get(register)
    assertContains(empty, "No agreements to show")
    assertContains(empty, create)
    assertContains(client.get(create), organization.name)
    invalid = client.post(create, terms(organization))
    assert set(invalid.context["form"].errors) == {"files", "reviewer", "review_due_on"}
    fields = assignment(organization, tech)
    invalid = client.post(
        create, fields | {"files": upload(pdf), "ends_on": laboratory_today() - timedelta(days=1)}
    )
    assert "ends_on" in invalid.context["form"].errors
    for text in (fields["title"], tech.username, "Choose files again"):
        assertContains(invalid, text)
    assertNotContains(invalid, "private-title")
    assert not Agreement.objects.exists()
    saved = client.post(create, fields | {"files": upload(pdf)}, headers={"X-VR-Form": "1"})
    record = Agreement.objects.get()
    assert saved.status_code == 204 and saved["HX-Redirect"] == url("detail", record.pk)
    for query in (
        {},
        {"q": record.number.lower()},
        {"status": "open", "sort": "due", "q": "contact"},
    ):
        page = client.get(register, query)
        assert list(page.context["page_obj"]) == [record]
        assertContains(page, "Overdue 1 d")
        assertContains(page, url("detail", record.pk))
    assertContains(client.get(register, {"status": "ended"}), "No agreements match these filters")
    assertContains(client.get(register, {"status": "bad"}), "These filters cannot be applied")


def test_supplier_form_omits_review_and_retirement_only_blocks_creation(
    client, supplier, lead, tech, pdf
):
    client.force_login(lead)
    create = url("supplier-create", supplier.pk)
    fields = client.get(create).context["form"].fields
    assert not {"reviewer", "review_due_on", "reason"}.intersection(fields)
    invalid = client.post(create, terms(supplier) | {"files": [upload(pdf), upload(pdf)]})
    assert "files" in invalid.context["form"].errors
    saved = client.post(create, terms(supplier) | {"files": upload(pdf), "reviewer": tech.pk})
    record = supplier.agreements.get()
    detail = url("detail", record.pk)
    assertRedirects(saved, detail)
    page = client.get(detail)
    assert page.context["nav_item"] == "suppliers"
    assert record.reviewer_id is None
    review = url("review", record.pk)
    assertNotContains(page, f'href="{review}"')
    assert client.get(review).status_code == client.post(review).status_code == 404
    suppliers.retire(actor=lead, supplier=supplier, expected_revision=1, reason="Service ended.")
    assertContains(client.post(create, terms(supplier)), "Action unavailable")
    assertContains(client.get(detail), "Retired supplier")
    assertRedirects(
        client.post(url("end", record.pk), {"expected_revision": 1, "reason": "Replaced."}), detail
    )
    assert supplier.agreements.count() == 1


def test_named_reviewer_only_and_replacement_keeps_the_file_reviewed(
    client, manager, tech, agreement, pdf
):
    detail = url("detail", agreement.pk)
    change = url("change", agreement.pk)
    review = url("review", agreement.pk)
    end = url("end", agreement.pk)
    original = agreement.files.get()
    original_url = url("download", agreement.pk, original.pk)
    client.force_login(manager)
    page = client.get(detail)
    assert "no-store" in page["Cache-Control"]
    assertContains(page, "No reviews recorded")
    assertNotContains(page, f'href="{review}"')
    assert client.get(review).status_code == client.post(review).status_code == 403

    client.force_login(tech)
    page = client.get(detail)
    assertContains(page, review)
    assertContains(client.get(review), original_url)
    for path in (change, end, url("client-create", agreement.client_id)):
        assertNotContains(page, f'href="{path}"')
        assert client.get(path).status_code == client.post(path).status_code == 403
    result = {
        "expected_revision": 1,
        "reviewed_on": laboratory_today(),
        "outcome": Outcome.END,
        "note": "New office contact requested.",
    }
    invalid = client.post(review, result | {"next_due_on": laboratory_today()})
    assert "next_due_on" in invalid.context["form"].errors
    assertContains(invalid, result["note"])
    assertRedirects(client.post(review, result), detail)
    stale = client.post(review, result | {"note": "Another outcome."})
    assertContains(stale, "This record changed after you opened it.")
    assertContains(stale, "Another outcome.")
    assert agreement.reviews.get().file == original

    client.force_login(manager)
    form = client.get(change).context["form"]
    assert not form.fields["files"].required and not form.fields["review_due_on"].required
    assert form.initial["reviewer"] == tech.pk
    fields = assignment(agreement.client, tech) | {"expected_revision": 2, "review_due_on": ""}
    assert "reason" in client.post(change, fields).context["form"].errors
    fields.update(reason="Updated contact.", files=SimpleUploadedFile("office.txt", b"New terms"))
    assertRedirects(client.post(change, fields), detail)
    current_url = url("download", agreement.pk, agreement.files.first().pk)
    page = client.get(detail)
    assertContains(page, result["note"])
    assertContains(page, "End recommended")
    assertContains(page, "No review scheduled")
    assertContains(page, fields["reason"])
    assertContains(page, f'href="{original_url}"', count=2)
    assertContains(page, current_url)
    assert client.get(original_url).content == pdf.data
    assert client.get(current_url).content == b"New terms"
    assert client.post(current_url).status_code == 405
    assertRedirects(client.post(end, {"expected_revision": 3, "reason": "Terms replaced."}), detail)
    page = client.get(detail)
    assertContains(page, "Terms replaced.")
    for path in (change, end):
        assertNotContains(page, f'href="{path}"')
        assertContains(client.post(path, {"expected_revision": 4}), "Action unavailable")
    client.force_login(tech)
    assertContains(client.post(review, result), "Action unavailable")
    assert client.get(original_url).content == pdf.data


def test_client_access_follows_current_reviewer_even_after_deactivation(
    client, agreement, manager, tech, lead, pdf
):
    organization = agreement.client
    second = services.create(
        actor=manager,
        client=organization,
        files=[pdf],
        **(assignment(organization, lead) | {"title": "Other office terms", "reviewer": lead}),
    )
    register = url("client-list", organization.pk)
    detail = url("detail", agreement.pk)
    file = url("download", agreement.pk, agreement.files.get().pk)
    client.force_login(tech)
    assertNotContains(client.get(register), second.title)
    assert client.get(url("detail", second.pk)).status_code == 404
    assert client.get(url("download", second.pk, second.files.get().pk)).status_code == 404
    assert client.get(url("download", agreement.pk, second.files.get().pk)).status_code == 404
    organization.is_active = False
    organization.save()
    client.force_login(manager)
    assertContains(client.post(url("client-create", organization.pk)), "Action unavailable")
    assertContains(client.get(detail), "Inactive client")
    data = assignment(organization, lead) | {"reason": "Transferred to another reviewer."}
    assertRedirects(client.post(url("change", agreement.pk), data), detail)
    client.force_login(tech)
    for path in (register, detail, file, url("review", agreement.pk)):
        assert client.get(path).status_code == 404
    client.force_login(lead)
    assertContains(client.get(detail), url("review", agreement.pk))


def test_manager_sees_when_reviewer_loses_access(client, agreement, tech, manager):
    client.force_login(manager)
    tech.is_active = False
    tech.save(update_fields=["is_active"])
    assertContains(client.get(url("detail", agreement.pk)), "Reviewer unavailable")
    change = url("change", agreement.pk)
    assertNotContains(client.get(change), f'<option value="{tech.pk}" selected')
    refused = client.post(change, assignment(agreement.client, tech) | {"reason": "Update terms."})
    assert "reviewer" in refused.context["form"].errors
    agreement.refresh_from_db()
    assert agreement.revision == 1


def test_reviewer_lookup_matches_validation(client, manager, organization, tech, make_user):
    lookup = reverse("lookup", args=["agreement-reviewers"])
    create = url("client-create", organization.pk)
    inactive = make_user("candidate-inactive", "technical", is_active=False)
    portal = make_user("candidate-client", client=organization)
    eligible = [make_user(f"candidate-{n:02}", "technical") for n in range(21)]
    query = {"client": organization.pk, "q": "candidate"}
    client.force_login(manager)
    assertContains(client.get(create), f'data-vr-lookup="{lookup}?client={organization.pk}"')
    assert client.get(lookup, {"client": "invalid"}).status_code == 404
    first = client.get(lookup, query).json()
    second = client.get(lookup, query | {"page": 2}).json()
    assert first["more"] and not second["more"]
    assert {item["value"] for item in first["results"] + second["results"]} == {
        str(user.pk) for user in eligible
    }
    RegionPolicy.objects.create(is_enabled=True)
    RegionGrant.objects.create(user=manager, region=None, granted_by=manager)
    assert not client.get(lookup, query).json()["results"]
    for person in (eligible[0], inactive, portal):
        invalid = client.post(create, assignment(organization, person))
        assert "reviewer" in invalid.context["form"].errors
        assertNotContains(invalid, person.username)
    for actor in (portal, tech):
        client.force_login(actor)
        assert client.get(lookup, query).status_code == 403


def test_recheck_after_refused_save(client, manager, agreement, monkeypatch):
    client.force_login(manager)

    def lose_access(**kwargs):
        manager.groups.clear()
        raise ValidationError("Agreement changed.")

    monkeypatch.setattr(services, "end", lose_access)
    refused = client.post(url("end", agreement.pk), {"expected_revision": 1, "reason": "Closing."})
    assertNotContains(refused, agreement.title, status_code=404)


def test_module_off_hides_all_routes(client, agreement, supplier, manager, module_on):
    client.force_login(manager)
    module_on.is_enabled = False
    module_on.save()
    for path in (
        url("client-list", agreement.client_id),
        url("client-create", agreement.client_id),
        url("supplier-create", supplier.pk),
        url("detail", agreement.pk),
        url("change", agreement.pk),
        url("review", agreement.pk),
        url("end", agreement.pk),
        url("download", agreement.pk, agreement.files.get().pk),
    ):
        assert client.get(path).status_code == client.post(path).status_code == 404
    lookup = reverse("lookup", args=["agreement-reviewers"])
    assert client.get(lookup, {"client": agreement.client_id}).status_code == 404
