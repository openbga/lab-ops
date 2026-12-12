"""Keyboard use of a redrawn period form on its ordinary full page."""

import pytest
from django.urls import reverse
from helpers import field, make_user, sign_in
from playwright.sync_api import expect

from accounts.models import User
from core.models import AuditEvent
from documents import services
from documents.models import Document

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "still_supervisor",
    [
        pytest.param(True, id="editable"),
        pytest.param(
            False,
            id="unavailable",
            marks=pytest.mark.xfail(
                strict=True,
                reason=(
                    "Documented limit (round 4): a reader who is no longer a supervisor "
                    "or admin saves nothing, and what they typed may not be kept (a "
                    "refusal of access replaces the form; "
                    "docs/pages/documents/review-period.json, Stale form)."
                ),
            ),
        ),
    ],
)
def test_enter_on_the_redrawn_period_form_follows_its_available_action(
    new_context, demo, still_supervisor
):
    document = Document.objects.get(number="FRM-SR-004")
    actor = make_user("period-keyboard", demo.password, "supervisor", "technical")
    page = new_context(java_script_enabled=False).new_page()
    sign_in(page, actor.username, demo.password)
    url = reverse("documents:review-period", args=[document.pk])
    page.goto(url)
    detail_url = page.url.removesuffix(url) + reverse("documents:detail", args=[document.pk])
    months = field(page, "Review period, in months")
    months.fill("8")
    reason = "Align with the synthetic checklist."
    field(page, "Reason").fill(reason)
    events = AuditEvent.objects.filter(
        action="document.review_period_set", object_id=str(document.pk)
    )
    before = events.count()
    manager = User.objects.get(username="demo_supervisor")
    services.edit_document(
        actor=manager,
        document=document,
        title="Revised synthetic checklist",
        owner_team=document.owner_team,
        expected_revision=document.revision,
        reason="Correct the details of the synthetic document.",
    )
    if not still_supervisor:
        actor.groups.remove(actor.groups.get(name="supervisor"))
    save = page.get_by_role("button", name="Save review period", exact=True)
    save.click()
    expected_notice = services.STALE if still_supervisor else services.MANAGE_REFUSAL
    expect(page.get_by_text(expected_notice, exact=True).first).to_be_visible()
    expect(save).to_have_count(1 if still_supervisor else 0)
    expect(field(page, "Reason")).to_have_value(reason)
    assert events.count() == before

    post_statuses = []

    def record_period_post(response):
        if response.request.method == "POST" and response.url.endswith(url):
            post_statuses.append(response.status)

    page.on("response", record_period_post)
    months.press("Enter")
    page.wait_for_load_state("load")
    if still_supervisor:
        expect(page).to_have_url(detail_url)
        assert events.count() == before + 1 and events.get(reason=reason).actor_id == actor.pk
    else:
        assert events.count() == before
        assert post_statuses == [], (
            f"Enter with Save absent submitted the form. HTTP responses: {post_statuses}. "
            f"Reason field remaining: {field(page, 'Reason').count()}."
        )
        expect(field(page, "Reason")).to_have_value(reason)
