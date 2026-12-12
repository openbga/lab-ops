"""Two synthetic examples, installed only with the fresh demonstration."""

from datetime import timedelta

from documents.services import laboratory_today

from . import services, signing


def seed_changes(*, admin, supervisor, policy):
    today = laboratory_today()
    services.create(
        actor=admin,
        title="Dispatch callback schedule",
        description="Add an afternoon callback window for clients who need an update.",
        rationale="Clients in a later time zone miss the morning window.",
        impact="Update the privacy policy and brief staff before the new schedule starts.",
        approver=supervisor,
        effective_on=today + timedelta(days=7),
        documents=[policy],
        training_topics=["Callback coverage"],
    )
    cover = services.create(
        actor=admin,
        title="Temporary callback cover",
        description="A second coordinator will return calls while the desk moves.",
        rationale="The regular coordinator is arranging the move.",
        impact="Both coordinators will review the callback list at the end of each shift.",
        approver=supervisor,
        effective_on=today,
        deviation=True,
        justification="The additional cover keeps the afternoon window open during the move.",
        ends_on=today + timedelta(days=6),
        scope_limit="Only calls assigned to the dispatch desk.",
    )
    signing.approve(
        actor=supervisor,
        change=cover,
        expected_revision=cover.revision,
        shown_digest=signing.preview(cover, supervisor)["digest"],
        proof=None,
        reason="The cover arrangements and end date are clear.",
    )
