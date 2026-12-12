"""Synthetic assignments for a fresh demonstration only."""

from datetime import timedelta

from . import services, signing


def seed_declarations(*, supervisor, person, today):
    services.assign(
        actor=supervisor,
        people=[person],
        title="Dispatch impartiality",
        statement=(
            "I will handle dispatch requests in the agreed order and tell my supervisor "
            "about any personal interest that could affect a decision."
        ),
        repeat_months=12,
        first_due_on=today + timedelta(days=7),
    )
    (record,) = services.assign(
        actor=supervisor,
        people=[person],
        title="Client confidentiality",
        statement=(
            "I will use client contact details only for assigned work. I will disclose "
            "any outside commitments that overlap with that work."
        ),
        repeat_months=6,
        first_due_on=today,
    )
    signing.sign(
        actor=person,
        assignment=record,
        expected_revision=record.revision,
        shown_digest=signing.preview(record, person)["digest"],
        proof=None,
        has_interest=True,
        disclosure="I volunteer on the events committee of a client association.",
    )
