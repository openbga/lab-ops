"""Authorization, validation and history through the training pages."""

from datetime import timedelta

import pytest
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects

from core.models import LabModule
from training import services
from training.models import Review, TrainingRevision

pytestmark = pytest.mark.django_db


def _record(lead, basic, **changes):
    return services.create_record(actor=lead, **(basic | changes))


def _data(basic, **changes):
    return {
        **{k: v for k, v in basic.items() if k != "attendees"},
        "attendance-TOTAL_FORMS": 1,
        "attendance-INITIAL_FORMS": 0,
        "attendance-0-person": basic["attendees"][0].pk,
        "attendance-0-job_title": "",
        **changes,
    }


def test_module_off_removes_training_pages(client, lead):
    client.force_login(lead)
    assert client.get("/training/").status_code == 404
    lookup = reverse("lookup", args=["training-attendees"])
    assert client.get(lookup).status_code == 404


def test_staff_read_only_their_own_combined_history(
    client, module_on, lead, tech, portal, basic, version
):
    training = _record(lead, basic)
    other = _record(lead, basic, topic="Supervisor briefing", attendees=[lead])
    services.review_record(
        actor=lead,
        record_id=training.record_id,
        expected_revision=training.revision,
        note="Saved supervisor note",
    )
    client.force_login(tech)
    response = client.get(reverse("training:list"))
    assertContains(response, "Client services orientation")
    assertContains(response, "Reviewed")
    assertContains(response, "DOC-101")
    assertContains(response, "Acknowledged")
    assertNotContains(response, "Supervisor briefing")
    assertNotContains(response, "Saved supervisor note")
    assertNotContains(response, f'href="{reverse("training:create")}"')
    assertNotContains(response, reverse("training:detail", args=[training.record_id]))
    for route in (
        reverse("training:person", args=[lead.pk]),
        reverse("training:people"),
        reverse("training:create"),
        reverse("training:detail", args=[training.record_id]),
        reverse("training:correct", args=[other.record_id]),
        reverse("training:review", args=[other.record_id]),
        reverse("lookup", args=["training-attendees"]),
        reverse("lookup", args=["training-versions"]),
    ):
        assert client.get(route).status_code == 403
    assert client.post(reverse("training:create"), _data(basic)).status_code == 403
    client.force_login(portal)
    assert client.get(reverse("training:list")).status_code == 403
    assert client.get(reverse("training:person", args=[portal.pk])).status_code == 403


def test_supervisor_records_reviews_and_corrects_with_frozen_attribution(
    client, module_on, lead, basic, tech
):
    client.force_login(lead)
    create = reverse("training:create")
    assertContains(client.get(create), "New training record")
    response = client.post(create, _data(basic, repeat_months=12))
    revision = TrainingRevision.objects.get()
    detail = reverse("training:detail", args=[revision.record_id])
    assertRedirects(response, detail)
    assertContains(client.get(detail), "Awaiting review")
    assertContains(client.get(detail), "Expires on", count=0)

    review = reverse("training:review", args=[revision.record_id])
    response = client.post(review, {"expected_revision": revision.revision})
    assertContains(response, "This field is required.")
    assert not Review.objects.exists()
    response = client.post(
        review, {"expected_revision": revision.revision, "note": "Attendance checked."}
    )
    assertRedirects(response, detail)
    assertContains(client.get(detail), "Attendance checked.")
    revision.refresh_from_db()
    assert revision.revision == 2

    correct = reverse("training:correct", args=[revision.record_id])
    assertContains(client.get(correct), "Client services orientation")
    response = client.post(
        correct,
        _data(
            basic,
            topic="Client service induction",
            expected_revision=revision.revision,
            reason="Use the roster's title.",
        ),
    )
    assertRedirects(response, detail)
    response = client.get(detail)
    assertContains(response, "Client service induction")
    assertContains(response, "Awaiting review")
    assertContains(response, "Attendance checked.")
    assertContains(response, "Revision 1 reviewed")
    assertContains(response, "Revision 2 corrected")
    assertContains(response, "Use the roster&#x27;s title.")
    assertContains(response, '<del class="vr-prior">Client services orientation</del>', html=True)
    assertContains(
        client.get(reverse("training:person", args=[tech.pk])), "Client service induction"
    )
    assert TrainingRevision.objects.count() == 2
    assert Review.objects.get().revision == revision


def test_attending_supervisor_cannot_review_but_another_supervisor_can(
    client, module_on, lead, admin, basic
):
    training = _record(lead, basic, attendees=[lead])
    detail = reverse("training:detail", args=[training.record_id])
    review = reverse("training:review", args=[training.record_id])
    client.force_login(lead)
    assertContains(client.get(detail), "Another supervisor must review")
    assertNotContains(client.get(detail), f'href="{review}"')
    assert client.get(review).status_code == 403
    assert (
        client.post(
            review, {"expected_revision": training.revision, "note": "Can I review this?"}
        ).status_code
        == 403
    )
    assert not Review.objects.exists()
    client.force_login(admin)
    assertRedirects(
        client.post(review, {"expected_revision": training.revision, "note": "Checked."}), detail
    )


def test_a_review_between_open_and_save_refuses_correction_and_keeps_entries(
    client, module_on, lead, basic
):
    revision = _record(lead, basic)
    services.review_record(
        actor=lead,
        record_id=revision.record_id,
        expected_revision=revision.revision,
        note="Checked while the correction was open.",
    )
    client.force_login(lead)
    response = client.post(
        reverse("training:correct", args=[revision.record_id]),
        _data(basic, expected_revision=1, reason="Use a fuller topic.", topic="Draft topic"),
        HTTP_X_VR_FORM="1",
    )
    assertContains(response, "This record changed after you opened it.")
    assertContains(response, "Use a fuller topic.")
    assertContains(response, "Draft topic")
    assertNotContains(response, 'type="submit">Save correction</button>')
    assert TrainingRevision.objects.count() == 1


def test_documents_off_keeps_record_but_hides_document_and_actions(
    client, module_on, lead, tech, basic, version
):
    revision = _record(lead, basic, topic="", version=version)
    client.force_login(lead)
    detail = reverse("training:detail", args=[revision.record_id])
    assertContains(client.get(detail), "DOC-101")
    assertContains(client.get(reverse("training:list") + "?q=DOC-101"), "DOC-101")
    LabModule.objects.filter(key="documents").update(is_enabled=False)
    response = client.get(detail)
    assertContains(response, "Controlled documents are off")
    assertNotContains(response, "DOC-101")
    assertNotContains(response, f'href="{reverse("training:correct", args=[revision.record_id])}"')
    assertNotContains(response, f'href="{reverse("training:review", args=[revision.record_id])}"')
    response = client.post(reverse("training:create"), _data(basic, version=version.pk))
    assertContains(response, "Turn them on to use a document version.")
    assert TrainingRevision.objects.count() == 1
    assert client.get(reverse("lookup", args=["training-versions"])).json()["results"] == []
    client.force_login(tech)
    response = client.get(reverse("training:list"))
    assertNotContains(response, "DOC-101")
    assert [row.kind for row in response.context["page_obj"]] == ["Training"]
    assertContains(response, "Controlled document")


def test_add_attendee_preserves_draft_and_reports_malformed_rosters(client, module_on, lead, basic):
    client.force_login(lead)
    create = reverse("training:create")
    response = client.post(create, _data(basic, attendee_action="add", method=""))
    assertContains(response, 'name="attendance-1-person"')
    assert response.context["formset"].forms[1].fields["person"].widget.attrs["autofocus"]
    assertContains(response, "Client services orientation")
    assertNotContains(response, "This field is required.")
    assert not TrainingRevision.objects.exists()
    response = client.post(
        create,
        _data(
            basic,
            **{
                "attendance-TOTAL_FORMS": 2,
                "attendance-1-person": basic["attendees"][0].pk,
            },
        ),
    )
    assertContains(response, "This person is already listed above.")
    assert not TrainingRevision.objects.exists()


def test_required_type_specific_values_and_selectable_attendees(
    client, module_on, lead, basic, tech, make_user
):
    inactive = make_user("former-reader", "technical", is_active=False)
    client.force_login(lead)
    options = reverse("lookup", args=["training-attendees"])
    assert str(tech.pk) in [item["value"] for item in client.get(options).json()["results"]]
    assert client.get(options, {"q": inactive.username}).json()["results"] == []
    create = reverse("training:create")
    response = client.post(
        create,
        _data(
            basic,
            kind="bloodborne",
            summary="Synthetic training record summary.",
            trainer_qualifications="Synthetic trainer qualifications.",
        ),
    )
    assertContains(response, "Enter this person&#x27;s job title.")
    response = client.post(
        create,
        _data(
            basic,
            completed_on=basic["completed_on"] + timedelta(days=1),
            kind="privacy",
            **{"attendance-0-person": inactive.pk},
        ),
    )
    assertContains(response, "Select a valid choice.")
    assert not TrainingRevision.objects.exists()


def test_training_lookups_search_and_page_authorized_choices(
    client, module_on, lead, version, make_user
):
    for index in range(21):
        make_user(f"training-staff-{index:02}", "technical")
    make_user("training-staff-inactive", "technical", is_active=False)
    make_user("training-staff-roleless")
    client.force_login(lead)
    attendees = reverse("lookup", args=["training-attendees"])
    first = client.get(attendees, {"q": "training-staff", "page": 1}).json()
    second = client.get(attendees, {"q": "training-staff", "page": 2}).json()
    assert len(first["results"]) == 20 and first["more"]
    assert [item["text"] for item in second["results"]] == ["training-staff-20"]
    assert not second["more"]
    versions = reverse("lookup", args=["training-versions"])
    match = client.get(versions, {"q": "DOC-101"}).json()
    assert [item["value"] for item in match["results"]] == [str(version.pk)]
    assert client.get(versions, {"q": "Other document"}).json()["results"] == []
