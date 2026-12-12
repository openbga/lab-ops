"""The final reader of a refused form determines which assignment facts can be rendered."""

from datetime import timedelta
from inspect import unwrap
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from documents import reading, reading_views, services, views
from documents.models import ReadingAssignment

from .conftest import grant
from .test_flow import fresh, new_document
from .test_reading_requests import assign, remove

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "audience", ["supervisor", "type-approver", "other-approver", "ended", "ordinary"]
)
@pytest.mark.parametrize("action", ["assign", "remove"])
def test_open_form_shows_only_messages_and_roster_facts_allowed_to_its_final_reader(
    module_on, client, lead, admin, team, tech, make_user, monkeypatch, action, audience
):
    doc = new_document(lead, team)
    witness = make_user(
        "roster-record", "technical", first_name="Private", last_name="Rosterrecord"
    )
    assignment, _ = assign(lead, doc, person=witness)
    assign(lead, doc, person=tech)
    args = [doc.pk, assignment.pk] if action == "remove" else [doc.pk]
    path = reverse(f"documents:reading-{action}", args=args)
    client.force_login(lead)
    original = client.get(path)
    assert original.status_code == 200 and witness.get_full_name().encode() in original.content
    revision = original.context["form"]["expected_revision"].value()
    if action == "remove":
        remove(admin, doc, assignment)
        entered = {"reason": "Rotation ended on Friday."}
    else:
        entered = {"person": tech.pk, "reason": "The assignee uses this procedure."}
    before = fresh(doc).revision
    read = views.reading_account

    def final_reader(request):
        if audience != "supervisor":
            lead.groups.set([Group.objects.get(name="technical")])
        if audience in {"type-approver", "other-approver", "ended"}:
            cap = "approve_policies" if audience == "other-approver" else "approve_procedures"
            grant(lead, cap)
            if audience == "ended":
                CapabilityEnd.objects.create(
                    user=lead,
                    permission=lead.user_permissions.get(codename=cap),
                    ends_at=timezone.now() - timedelta(days=1),
                )
        return read(request)

    monkeypatch.setattr(views, "reading_account", final_reader)
    response = client.post(path, {"expected_revision": revision, **entered})
    assert response.status_code == 200 and fresh(doc).revision == before
    form = response.context["form"]
    sees_panel = audience in {"supervisor", "type-approver"}
    assert (witness.get_full_name().encode() in response.content) == sees_panel
    if not sees_panel:
        assert dict(form.errors) == {"__all__": [services.MANAGE_REFUSAL]}
        assert response.context["unavailable"] == services.MANAGE_REFUSAL
    elif action == "remove":
        assert list(form.non_field_errors()) == [reading.ALREADY_REMOVED]
        assert response.context["unavailable"] == reading.ALREADY_REMOVED
    else:
        assert list(form.errors["person"]) == [reading.ASSIGNED_PERSON]
        assert list(form.non_field_errors()) == (
            [] if audience == "supervisor" else [services.MANAGE_REFUSAL]
        )
    field = next(iter(entered))
    assert str(form[field].value()) == str(entered[field])


def test_hidden_remove_summary_is_identical_when_its_private_assignment_is_unavailable(
    module_on, lead, team, tech, monkeypatch
):
    document = new_document(lead, team)
    assignment, _ = assign(lead, document, team=team)
    reader = SimpleNamespace(user=tech)

    # Compare only the two facts that the final renderer uses. The private relation
    # can be withheld from its data source without changing the reader or the record.
    def public_summary(request, pk, **options):
        reason = options["available"](document)
        facts = options["extra"](document)
        return reason, bool(facts.get("shows_name"))

    monkeypatch.setattr(reading_views, "_document_form", public_summary)
    summary = unwrap(reading_views.reading_remove)
    shown = summary(reader, document.pk, assignment.pk)
    assert shown == ("", False)
    hidden = ReadingAssignment.objects.none()
    monkeypatch.setattr(ReadingAssignment.objects, "select_related", lambda *fields: hidden)
    assert summary(reader, document.pk, assignment.pk) == shown
