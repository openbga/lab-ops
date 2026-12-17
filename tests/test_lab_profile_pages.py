"""Laboratory profile pages: every staff role reads the profile, only the admin role changes it
through core.lab_profile, a stale form is refused with its input kept, and the logo image is
served to staff as stored."""

import io
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from PIL import Image

from accounts.models import User
from attachments import scan_job, scanning
from attachments.inspection import inspect_bytes, inspect_upload
from attachments.models import ScanRequest
from clients.models import Client
from core import lab_profile
from core.models import AuditEvent, Lab, LabCertificate, LabContact, LabLogo
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory, Region
from teams.models import Team

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def lab():
    Lab.objects.create(name="Example Reference Laboratory")
    return PerformingLaboratory.objects.get(pk=INITIAL_LABORATORY_ID)


@pytest.fixture
def admin(staff):
    return staff("profile-page-admin", "admin")


@pytest.fixture
def portal_user(db):
    return User.objects.create_user(
        "profile-client",
        "profile-client@example.invalid",
        "test-password-729!",
        client=Client.objects.create(name="Example Clinic"),
    )


def image_file(name="logo.png", image_format="PNG", size=(120, 60)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, format=image_format)
    return SimpleUploadedFile(name, buffer.getvalue())


def identity_data(**changes):
    data = {
        "phone": "555-0100",
        "email": "lab@example.invalid",
        "website": "https://lab.example.invalid",
    }
    return data | changes


def certificate_data(**changes):
    data = {
        "kind": LabCertificate.Kind.CERTIFICATE,
        "authority": "Example State Laboratory Program",
        "program": "Drinking water",
        "number": "EX-00001",
        "valid_from": "",
        "valid_until": "",
        "position": "0",
    }
    return data | changes


def token(client, url):
    return client.get(url).context["form"]["original_state"].value()


def test_other_staff_read_without_controls_and_cannot_change_anything(
    client, lab, admin, staff, portal_user
):
    listed, _ = lab_profile.save_certificate(
        actor=admin,
        instance=LabCertificate(authority="Example Authority", number="EX-1"),
    )
    lab_profile.set_logo(actor=admin, uploaded=image_file())
    sha = LabLogo.objects.get().sha256
    before = AuditEvent.objects.count()
    page_url = reverse("lab-profile", args=[lab.pk])
    image_url = reverse("lab-logo-image", args=[sha])
    forms = [
        reverse("lab-profile-edit", args=[lab.pk]),
        reverse("lab-logo-edit", args=[lab.pk]),
        reverse("lab-certificate-create", args=[lab.pk]),
        reverse("lab-certificate-edit", args=[lab.pk, listed.pk]),
    ]
    actions = [
        reverse("lab-logo-remove", args=[lab.pk]),
        reverse("lab-certificate-remove", args=[lab.pk, listed.pk]),
    ]

    technician = staff("profile-page-technical", "technical")
    client.force_login(technician)
    page = client.get(page_url)
    assert page.status_code == 200 and not page.context["can_manage"]
    text = page.content.decode()
    assert "Example Authority" in text and image_url in text
    for url in forms + actions:
        assert f'href="{url}"' not in text and f'action="{url}"' not in text
    assert 'data-bs-target="#remove-' not in text
    assert client.get(image_url).status_code == 200
    for url in forms:
        assert client.get(url).status_code == 403
    assert client.get(actions[1]).status_code == 403
    posts = [
        (forms[0], identity_data()),
        (forms[1], {"logo": image_file("other.png", size=(90, 90))}),
        (forms[2], certificate_data(number="EX-2")),
        (forms[3], certificate_data(number="EX-3", reason="Correct the number.")),
        (actions[0], {}),
        (actions[1], {}),
    ]
    for url, data in posts:
        assert client.post(url, data).status_code == 403, url
    lab.refresh_from_db()
    assert lab.city == "" and lab.logo_id is not None and LabLogo.objects.count() == 1
    assert list(LabCertificate.objects.values_list("number", flat=True)) == ["EX-1"]
    assert AuditEvent.objects.count() == before

    client.force_login(portal_user)
    assert client.get(page_url).status_code == 403
    client.logout()
    for url in (page_url, image_url):
        response = client.get(url)
        assert response.status_code == 302 and reverse("account_login") in response["Location"]

    client.force_login(admin)
    text = client.get(page_url).content.decode()
    assert all(f'href="{url}"' in text for url in forms)
    assert f'action="{actions[0]}"' in text and f'href="{actions[1]}"' in text


def test_a_portal_account_fetches_only_the_current_logo(client, lab, admin, portal_user):
    lab_profile.set_logo(actor=admin, uploaded=image_file())
    lab.refresh_from_db()
    first = reverse("lab-logo-image", args=[lab_profile.logo_facts(lab)["sha256"]])
    client.force_login(portal_user)
    response = client.get(first)
    assert response.status_code == 200 and response["Content-Type"] == "image/png"
    lab_profile.set_logo(actor=admin, uploaded=image_file(size=(90, 90)))
    lab.refresh_from_db()
    assert client.get(first).status_code == 404  # an earlier logo is not the current one
    current = reverse("lab-logo-image", args=[lab_profile.logo_facts(lab)["sha256"]])
    assert client.get(current).status_code == 200
    assert client.get(reverse("lab-logo-image", args=["0" * 64])).status_code == 404
    lab_profile.remove_logo(actor=admin)
    assert client.get(current).status_code == 404  # no current logo: nothing to fetch


def test_held_logo_is_hidden_on_staff_and_portal_pages(client, lab, admin, portal_user, settings):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    lab_profile.set_logo(actor=admin, uploaded=image_file())
    logo = LabLogo.objects.get()
    image = reverse("lab-logo-image", args=[logo.sha256])
    request = ScanRequest.objects.get(source="core.lablogo", object_id=logo.pk)
    pages = [(admin, reverse("lab-profile", args=[lab.pk])), (portal_user, reverse("portal:home"))]

    def assert_held(label):
        for user, page in pages:
            client.force_login(user)
            text = client.get(page).content.decode()
            assert label in text and image not in text
            assert client.get(image).status_code == 403

    assert_held("Awaiting scan")
    scanning.complete(request, reason="detected")
    # Reusing the image after a removal cannot clear a hold.
    lab_profile.remove_logo(actor=admin)
    lab_profile.set_logo(actor=admin, uploaded=image_file())
    settings.ATTACHMENT_SCANNER_SOCKET = ""
    assert_held("The scanner detected a threat.")

    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    lab_profile.set_logo(actor=admin, uploaded=image_file(size=(90, 90)))
    current = LabLogo.objects.exclude(pk=logo.pk).get()
    scanning.complete(ScanRequest.objects.get(source="core.lablogo", object_id=current.pk))
    new_image = reverse("lab-logo-image", args=[current.sha256])
    for user, page in pages:
        client.force_login(user)
        text = client.get(page).content.decode()
        assert new_image in text and "Scanned (clean)" in text
        assert client.get(new_image).status_code == 200
        assert client.get(image).status_code == (403 if user == admin else 404)


def test_certificate_scans_follow_earlier_evidence(client, lab, admin, settings, monkeypatch):
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    row, _ = lab_profile.save_certificate(
        actor=admin,
        instance=LabCertificate(authority="Example issuer", number="EX-SCAN"),
        files=[inspect_bytes("first.txt", b"Original copy")],
    )
    first = reverse("lab-certificate-file", args=[lab.pk, row.evidence_id])
    profile = reverse("lab-profile", args=[lab.pk])
    edit = reverse("lab-certificate-edit", args=[lab.pk, row.pk])
    client.force_login(admin)
    for page in (profile, edit, reverse("locations:certificates")):
        text = client.get(page).content.decode()
        assert first not in text and "Awaiting scan" in text
    assert client.get(first).status_code == 403
    row, _ = lab_profile.save_certificate(
        actor=admin,
        instance=row,
        reason="Reissued.",
        files=[inspect_bytes("new.txt", b"Reissued")],
    )
    current = reverse("lab-certificate-file", args=[lab.pk, row.evidence_id])
    assert ScanRequest.objects.filter(source="core.labcertificatefile").count() == 2
    monkeypatch.setattr("attachments.clamd.scan", lambda data: data == b"Reissued")
    scan_job.run(timezone.now())
    lab_profile.remove_certificate(actor=admin, pk=row.pk, reason="Removed from listing.")
    text = client.get(profile).content.decode()
    assert first not in text and "The scanner detected a threat." in text
    assert current in text and "Scanned (clean)" in text
    assert client.get(first).status_code == 403
    assert not AuditEvent.objects.filter(action="lab.certificate_file_downloaded").exists()
    assert client.get(current).content == b"Reissued"


def test_forms_save_through_the_service_and_refuse_a_stale_edit(client, lab, admin):
    client.force_login(admin)
    edit = reverse("lab-profile-edit", args=[lab.pk])
    stale = token(client, edit)
    assert "address_line1" not in client.get(edit).context["form"].fields
    saved = client.post(edit, identity_data(city="Other city", original_state=stale))
    assert saved.status_code == 302 and saved["Location"] == reverse("lab-profile", args=[lab.pk])
    lab.refresh_from_db()
    assert (lab.city, lab.phone) == ("", "555-0100")
    event = AuditEvent.objects.get(action="lab.profile_changed")
    assert event.actor == admin and event.after["phone"] == "555-0100"

    fresh = token(client, edit)
    unchanged = client.post(edit, identity_data() | {"original_state": fresh}, follow=True)
    assert "No changes to save." in unchanged.content.decode()
    assert AuditEvent.objects.count() == 1

    # A form opened before that change is refused and keeps what was typed.
    refused = client.post(edit, identity_data(phone="555-0123") | {"original_state": stale})
    assert refused.status_code == 200
    assert b"changed after you opened it" in refused.content and b"555-0123" in refused.content
    lab.refresh_from_db()
    assert lab.phone == "555-0100"

    invalid = client.post(
        edit, identity_data(website="ftp://x.example.invalid") | {"original_state": fresh}
    )
    assert invalid.status_code == 200 and "website" in invalid.context["form"].errors

    # Certificates: add, change, refuse a stale change, remove.
    create = reverse("lab-certificate-create", args=[lab.pk])
    assert (
        client.post(
            create,
            certificate_data(
                original_state=token(client, create),
                valid_from="2026-02-01",
                valid_until="2026-01-01",
            ),
        ).status_code
        == 200
    )
    assert (
        client.post(create, certificate_data(original_state=token(client, create))).status_code
        == 302
    )
    row = LabCertificate.objects.get()
    assert row.number == "EX-00001"
    url = reverse("lab-certificate-edit", args=[lab.pk, row.pk])
    cert_token = token(client, url)
    assert (
        client.post(
            url,
            certificate_data(
                number="EX-00002", reason="Correct the number.", original_state=cert_token
            ),
        ).status_code
        == 302
    )
    page = client.post(
        url,
        certificate_data(number="EX-STALE", reason="Correct it again.", original_state=cert_token),
    )
    assert page.status_code == 200 and b"changed after you opened it" in page.content
    assert b"EX-STALE" in page.content
    row.refresh_from_db()
    assert row.number == "EX-00002"
    # Removal carries the token of the row the administrator saw: none, or one from before a
    # change, is refused.
    remove = reverse("lab-certificate-remove", args=[lab.pk, row.pk])
    missing = client.post(remove, {"reason": "Retire the listing."})
    assert "original_state" in missing.context["form"].errors
    refused = client.post(remove, {"reason": "Retire the listing.", "original_state": cert_token})
    assert b"changed after you opened it" in refused.content
    assert b"Retire the listing." in refused.content
    assert LabCertificate.objects.filter(pk=row.pk).exists()
    assert (
        client.post(
            remove, {"reason": "Retire the listing.", "original_state": token(client, remove)}
        ).status_code
        == 302
    )
    assert not LabCertificate.objects.exists()
    assert [e.action for e in AuditEvent.objects.order_by("occurred_at")][1:] == [
        "lab.certificate_added",
        "lab.certificate_changed",
        "lab.certificate_removed",
    ]

    # Logo: upload, then a removal based on a stale page is refused, a current one succeeds.
    logo_url = reverse("lab-logo-edit", args=[lab.pk])
    page_token = client.get(reverse("lab-profile", args=[lab.pk])).context["lab_token"]
    upload = client.post(
        logo_url, {"logo": image_file(), "original_state": token(client, logo_url)}
    )
    assert upload.status_code == 302
    lab.refresh_from_db()
    assert lab.logo_id is not None
    remove = reverse("lab-logo-remove", args=[lab.pk])
    for stale in ({}, {"original_state": page_token}):
        refused = client.post(remove, stale, follow=True)
        assert "changed after you opened it" in refused.content.decode()
    lab.refresh_from_db()
    assert lab.logo_id is not None
    current = client.get(reverse("lab-profile", args=[lab.pk])).context["lab_token"]
    assert client.post(remove, {"original_state": current}).status_code == 302
    lab.refresh_from_db()
    assert lab.logo_id is None
    assert (
        AuditEvent.objects.filter(action__in=["lab.logo_changed", "lab.logo_removed"]).count() == 2
    )


def test_an_invalid_upload_shows_the_service_message(client, lab, admin):
    client.force_login(admin)
    url = reverse("lab-logo-edit", args=[lab.pk])
    for upload, message in (
        (SimpleUploadedFile("logo.png", b"not an image"), "This file could not be read"),
        (image_file(size=(10, 10)), "Each side must be between"),
        (image_file("logo.gif", image_format="GIF"), "Upload a PNG or JPEG image"),
    ):
        page = client.post(url, {"logo": upload, "original_state": token(client, url)})
        assert page.status_code == 200 and message in page.content.decode()
    assert not LabLogo.objects.exists() and not AuditEvent.objects.exists()


def test_page_shows_state_and_escapes_lab_text(client, lab, admin, staff):
    today = timezone.localdate()
    lab_profile.save_identity(
        actor=admin,
        values={"address_line1": "<script>alert(1)</script>", "city": "<b>Own</b>"},
    )
    for number, start, end in (
        ("EX-NOW", today, today),
        ("EX-OLD", None, today - timedelta(days=1)),
    ):
        lab_profile.save_certificate(
            actor=admin,
            instance=LabCertificate(
                authority="<i>Authority</i>",
                number=number,
                valid_from=start,
                valid_until=end,
            ),
        )
    client.force_login(staff("profile-page-reader", "supervisor"))
    page = client.get(reverse("lab-profile", args=[lab.pk]))
    text = page.content.decode()
    assert "<script>alert" not in text and "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "<i>Authority</i>" not in text and "<b>Own</b>" not in text
    states = {row.number: row.state_label for row in page.context["certificates"]}
    assert states == {"EX-NOW": "Current", "EX-OLD": "Expired"}
    assert "Not recorded" in text  # phone, email and website are blank


def test_removal_form_names_the_certificate_as_recorded(client, lab, admin):
    row, _ = lab_profile.save_certificate(
        actor=admin, instance=LabCertificate(authority="123", number="456")
    )
    client.force_login(admin)
    text = client.get(reverse("lab-profile", args=[lab.pk])).content.decode()
    url = reverse("lab-certificate-remove", args=[lab.pk, row.pk])
    assert f'href="{url}"' in text
    page = client.get(url)
    assert page.context["page_title"] == "Remove certificate 123 456"
    assert page.context["form"].fields["reason"].required


def test_page_without_a_laboratory_offers_no_changes(client, admin):
    client.force_login(admin)
    page = client.get(reverse("lab-profile", args=[INITIAL_LABORATORY_ID]))
    assert page.status_code == 200 and b"No laboratory configured" in page.content
    assert (
        f'href="{reverse("lab-profile-edit", args=[INITIAL_LABORATORY_ID])}"'.encode()
        not in page.content
    )
    form = client.post(reverse("lab-profile-edit", args=[INITIAL_LABORATORY_ID]), identity_data())
    assert form.status_code == 200 and b"No laboratory configured" in form.content
    assert not Lab.objects.exists()


def test_image_route_serves_the_stored_bytes(client, lab, admin, staff):
    upload = image_file("logo.jpg", image_format="JPEG")
    data = upload.read()
    upload.seek(0)
    lab_profile.set_logo(actor=admin, uploaded=upload)
    sha = LabLogo.objects.get().sha256
    client.force_login(staff("profile-page-technical", "technical"))
    response = client.get(reverse("lab-logo-image", args=[sha]))
    assert response.status_code == 200 and response.content == data
    assert response["Content-Type"] == "image/jpeg"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "private" in response["Cache-Control"] and "no-store" in response["Cache-Control"]
    assert client.get(reverse("lab-logo-image", args=["0" * 64])).status_code == 404
    assert client.get(reverse("lab-logo-image", args=["not-a-hash"])).status_code == 404


def test_selected_profile_scopes_the_record_and_its_actions(client, lab, admin, staff, portal_user):
    other = PerformingLaboratory.objects.create(
        name="Northern laboratory",
        code="NTH",
        timezone="Europe/Paris",
        city="North City",
        country="FR",
        all_regions=False,
    )
    other.regions.add(Region.objects.create(name="Northern region"))
    team = Team.objects.create(name="Northern team", slug="north", laboratory=other)
    client.force_login(admin)
    profile = reverse("lab-profile", args=[other.pk])
    for route, data in (
        ("lab-profile-edit", identity_data(phone="555-0198")),
        ("lab-logo-edit", {"logo": image_file()}),
        ("lab-certificate-create", certificate_data(number="NTH-1234")),
    ):
        url = reverse(route, args=[other.pk])
        response = client.post(url, data | {"original_state": token(client, url)})
        assert response.status_code == 302 and response.url == profile
    for kind in LabContact.Kind.values:
        url = reverse("lab-contact-edit", args=[other.pk, kind]) + "?from=security"
        response = client.post(
            url,
            {
                "name": f"Northern {kind}",
                "expected_revision": 0,
                "reason": "Office confirmed",
                "original_state": token(client, url),
            },
        )
        assert response.status_code == 302 and response.url == profile

    page = client.get(profile)
    text = page.content.decode()
    assert page.context["page_title"] == other.name
    assert page.context["lab"].name == "Example Reference Laboratory"
    assert reverse("locations:overview") in text and "Regions and laboratories" in text
    assert reverse("locations:laboratory-edit", args=[other.pk]) in text
    team_link = reverse("teams:team-detail", args=[team.pk])
    assert team_link in text and "Northern team" in text and "Northern region" in text
    # The directory's menu search metadata mentions this panel. A profile must never render it.
    assert "Optional modules" not in strip_tags(text)
    assert 'id="modules-heading"' not in text
    logo_url = reverse("lab-logo-image", args=[LabLogo.objects.get().sha256])
    details = (
        "North City",
        "France",
        "Europe/Paris",
        "NTH-1234",
        "555-0198",
        "Northern security",
        "Northern privacy",
        "Northern director",
        logo_url,
    )
    assert all(value in text for value in details)
    assert len(page.context["history"]) == 6
    initial = client.get(reverse("lab-profile", args=[lab.pk]))
    assert not initial.context["history"]
    assert all(value not in initial.content.decode() for value in details)
    client.force_login(staff("profiles-reader", "technical"))
    text = client.get(profile).content.decode()
    assert all(value in text for value in details)
    assert team_link not in text and "Northern team" not in text and "Northern region" not in text
    for route in ("locations:laboratory-edit", "lab-profile-edit"):
        assert f'href="{reverse(route, args=[other.pk])}"' not in text
    assert client.get(logo_url).status_code == 200
    client.force_login(portal_user)
    assert client.get(profile).status_code == 403
    assert client.get(logo_url).status_code == 404


def test_a_form_for_one_laboratory_cannot_change_another(client, lab, admin):
    other = PerformingLaboratory.objects.create(name="West laboratory", code="WEST")
    lab_profile.set_logo(actor=admin, laboratory_id=other.pk, uploaded=image_file())
    certificate, _ = lab_profile.save_certificate(
        actor=admin, instance=LabCertificate(authority="East authority", number="E-1")
    )
    before = AuditEvent.objects.count()
    client.force_login(admin)
    for route, args, data in (
        ("lab-profile-edit", [], identity_data()),
        ("lab-logo-edit", [], {"logo": image_file(size=(90, 90))}),
        ("lab-certificate-create", [], certificate_data()),
        (
            "lab-contact-edit",
            ["privacy"],
            {"name": "West", "expected_revision": 0, "reason": "Office change"},
        ),
    ):
        old = reverse(route, args=[lab.pk, *args])
        new = reverse(route, args=[other.pk, *args])
        response = client.post(new, data | {"original_state": token(client, old)})
        assert response.status_code == 200
        assert b"changed after you opened it" in response.content

    edit = reverse("lab-certificate-edit", args=[lab.pk, certificate.pk])
    state = {"original_state": token(client, edit)}
    wrong = reverse("lab-certificate-edit", args=[other.pk, certificate.pk])
    assert client.get(wrong).status_code == 404
    assert client.post(wrong, certificate_data() | state).status_code == 404
    wrong_remove = reverse("lab-certificate-remove", args=[other.pk, certificate.pk])
    assert client.get(wrong_remove).status_code == 404
    assert client.post(wrong_remove, state).status_code == 404
    initial_state = client.get(reverse("lab-profile", args=[lab.pk])).context["lab_token"]
    client.post(reverse("lab-logo-remove", args=[other.pk]), {"original_state": initial_state})
    other.refresh_from_db()
    assert other.logo_id is not None and not other.phone
    assert not LabContact.objects.exists()
    assert LabCertificate.objects.get().number == "E-1"
    assert AuditEvent.objects.count() == before
    assert client.get(reverse("lab-profile", args=[999999])).status_code == 404


def test_original_profile_bookmark_keeps_filters_and_never_redirects_a_write(client, lab, admin):
    client.force_login(admin)
    path = "/lab/profile/?certificates=ending&per_page=50"
    target = reverse("lab-profile", args=[lab.pk], query={"certificates": "ending", "per_page": 50})
    response = client.get(path)
    assert response.status_code == 302 and response.url == target
    assert client.post(path, identity_data()).status_code == 405


def test_all_certificates_link_to_their_laboratory_and_keep_grid_scope(
    client, lab, admin, staff, portal_user
):
    other = PerformingLaboratory.objects.create(name="Alpine laboratory", code="ALPINE")
    today = timezone.localdate(timezone=timezone.get_default_timezone())
    records = LabCertificate.objects.bulk_create(
        [
            LabCertificate(
                laboratory=lab if index % 2 else other,
                authority=f"Authority {index:02}",
                number=f"EX-{index:02}",
                valid_until=today + timedelta(days=index - 1),
            )
            for index in range(26)
        ]
    )
    url = reverse("locations:certificates")
    client.force_login(admin)
    first = client.get(url)
    assert list(first.context["page_obj"]) == records[:25]
    for owner in (lab, other):
        link = reverse("lab-profile", args=[owner.pk]) + "#certificates-heading"
        assert f'href="{link}"' in first.content.decode()
    assert list(client.get(url, {"page": 2}).context["page_obj"]) == records[25:]
    for size in (50, 100):
        page = client.get(url, {"per_page": size, "sort": "-authority"}).context["page_obj"]
        assert page.paginator.per_page == size
        assert list(page) == records[::-1]
    sorted_page = client.get(url, {"sort": "laboratory"}).context["page_obj"]
    assert sorted_page[0].laboratory == other
    filtered = client.get(url, {"certificates": "expired"})
    assert list(filtered.context["page_obj"]) == [records[0]]
    assert client.get(url, {"per_page": "5000"}).status_code == 400
    for denied in (staff("no-certificate-directory", "supervisor"), portal_user):
        client.force_login(denied)
        assert client.get(url).status_code == 403


def test_credential_kind_and_validity_filters_compose(client, lab, admin):
    other = PerformingLaboratory.objects.create(name="Coastal laboratory", code="COAST")
    yesterday = timezone.localdate(timezone=timezone.get_default_timezone()) - timedelta(days=1)
    expired, _, distant, _ = LabCertificate.objects.bulk_create(
        [
            LabCertificate(
                laboratory=owner,
                kind=kind,
                authority="Example issuer",
                number=f"CRED-{index}",
                valid_until=until,
            )
            for index, (owner, kind, until) in enumerate(
                [
                    (lab, LabCertificate.Kind.LICENCE, yesterday),
                    (lab, LabCertificate.Kind.LICENCE, None),
                    (other, LabCertificate.Kind.LICENCE, yesterday),
                    (lab, LabCertificate.Kind.ACCREDITATION, yesterday),
                ]
            )
        ]
    )
    client.force_login(admin)
    params = {"kind": LabCertificate.Kind.LICENCE, "certificates": "expired"}
    profile = reverse("lab-profile", args=[lab.pk])
    directory = reverse("locations:certificates")
    assert client.get(profile, params).context["certificates"] == [expired]
    assert list(client.get(directory, params).context["page_obj"]) == [distant, expired]
    for url, rows in ((profile, "certificates"), (directory, "page_obj")):
        invalid = client.get(url, {"kind": "unavailable"})
        assert "kind" in invalid.context["filter_form"].errors
        assert not list(invalid.context[rows])


def test_credential_form_validates_owner_file_and_change_reason(
    client, lab, admin, staff, portal_user
):
    owner = staff("credential-owner", "supervisor")
    create = reverse("lab-certificate-create", args=[lab.pk])
    client.force_login(admin)
    base = certificate_data(kind=LabCertificate.Kind.LICENCE, original_state=token(client, create))
    portal_owner = client.post(create, base | {"owner": portal_user.pk})
    assert "owner" in portal_owner.context["form"].errors
    invalid_file = client.post(
        create, base | {"files": SimpleUploadedFile("false.pdf", b"invalid")}
    )
    assert "files" in invalid_file.context["form"].errors
    multiple = client.post(create, base | {"files": [image_file(), image_file()]})
    assert "Choose one file." in multiple.context["form"].errors["files"]
    assert not LabCertificate.objects.exists()
    upload = image_file("example-original.png")
    created = client.post(create, base | {"owner": owner.pk, "files": upload})
    assert created.status_code == 302
    row = LabCertificate.objects.get()
    assert row.kind == LabCertificate.Kind.LICENCE and row.owner == owner and row.evidence_id
    edit = reverse("lab-certificate-edit", args=[lab.pk, row.pk])
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    editing = client.get(edit)
    assert editing.context["form"]["owner"].value() == owner.pk
    assert b"credential-owner" in editing.content
    values = base | {"owner": owner.pk, "original_state": token(client, edit)}
    assert client.post(edit, values).status_code == 302  # An unchanged listing needs no reason.
    refused = client.post(
        edit, values | {"program": "Revised scope", "files": image_file("reissued.png")}
    )
    assert "reason" in refused.context["form"].errors
    assert b"Revised scope" in refused.content
    assert b"Choose files again" in refused.content and b"reissued.png" in refused.content
    missing = client.post(
        edit,
        values | {"reason": "Use the reissued document.", "files-previous": "reissued.png"},
    )
    assert "files" in missing.context["form"].errors
    assert (
        client.post(
            edit, values | {"program": "Revised scope", "reason": "Correct the scope."}
        ).status_code
        == 302
    )
    row.refresh_from_db()
    assert row.owner == owner and row.program == "Revised scope"


def test_current_and_earlier_evidence_links_are_staff_only_and_laboratory_scoped(
    client, lab, admin, staff, portal_user
):
    other = PerformingLaboratory.objects.create(name="Alpine laboratory", code="ALPINE")
    row, _ = lab_profile.save_certificate(
        actor=admin,
        instance=LabCertificate(authority="Example issuer", number="EX-FILE"),
        files=[inspect_upload(image_file("original.png"))],
    )
    original_file_id = row.evidence_id
    original_url = reverse("lab-certificate-file", args=[lab.pk, original_file_id])
    replacement = image_file("replacement.png", size=(85, 60))
    replacement_bytes = replacement.read()
    replacement.seek(0)
    client.force_login(admin)
    edit = reverse("lab-certificate-edit", args=[lab.pk, row.pk])
    assert original_url.encode() in client.get(edit).content
    changed = client.post(
        edit,
        certificate_data(
            authority=row.authority,
            number=row.number,
            original_state=token(client, edit),
            reason="Attach the reissued document.",
            files=replacement,
        ),
    )
    assert changed.status_code == 302
    row.refresh_from_db()
    assert row.evidence_id != original_file_id
    current_url = reverse("lab-certificate-file", args=[lab.pk, row.evidence_id])
    wrong_url = reverse("lab-certificate-file", args=[other.pk, row.evidence_id])
    directory = client.get(reverse("locations:certificates"))
    assert current_url.encode() in directory.content
    client.force_login(staff("credential-reader", "technical"))
    profile = reverse("lab-profile", args=[lab.pk])
    contents = client.get(profile).content
    assert current_url.encode() in contents and original_url.encode() in contents
    assert b"Download earlier evidence" in contents
    download = client.get(current_url)
    assert download.status_code == 200 and download.content == replacement_bytes
    assert f"laboratory-credential-{row.evidence_id}.png" in download["Content-Disposition"]
    assert "replacement" not in download["Content-Disposition"]
    assert client.get(wrong_url).status_code == 404
    assert client.get(original_url).status_code == 200
    client.force_login(portal_user)
    assert client.get(current_url).status_code == 403
    assert client.get(original_url).status_code == 403

    client.force_login(admin)
    remove = reverse("lab-certificate-remove", args=[lab.pk, row.pk])
    state = {"original_state": token(client, remove)}
    assert "reason" in client.post(remove, state).context["form"].errors
    assert client.post(remove, state | {"reason": "Document was withdrawn."}).status_code == 302
    contents = client.get(profile).content.decode()
    for url in (original_url, current_url):
        assert f'href="{url}">Download earlier evidence' in contents
    assert "Document was withdrawn." in contents
    assert not LabCertificate.objects.filter(pk=row.pk).exists()
