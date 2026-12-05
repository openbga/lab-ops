"""Review round 1 of the CAPA counts on the quality summary: regression tests on synthetic data."""

from datetime import timedelta

import pytest
from django.utils import timezone

from nonconformance.models import CapaCheck
from nonconformance.tests.test_capa_summary import capa, main_of, page

pytestmark = pytest.mark.django_db

NONE_OPENED_OR_CLOSED = "No CAPAs opened or closed in the last twelve months"


def panel(text, heading_id, next_heading_id):
    return text[text.index(f'id="{heading_id}"') : text.index(f'id="{next_heading_id}"')]


def test_with_only_a_check_both_opened_and_closed_tables_show_their_empty_state(
    client, module_on, agent
):
    # A CAPA opened thirteen months ago, still open, checked this month: nothing was opened or
    # closed in the twelve months, so both tables that count CAPAs opened and closings have
    # nothing to show, and each says so (docs/ui-standards.md, list states: the empty state in
    # place of the table, no placeholder rows).
    record = capa(agent, timezone.now() - timedelta(days=400))
    CapaCheck.objects.create(
        capa=record, number=1, plan_revision=1, result="effective", note="Checked.",
        checked_by=agent, checked_at=timezone.now(),
    )  # fmt: skip
    text = main_of(page(client, agent))
    sources = panel(text, "capa-sources-heading", "capa-areas-heading")
    areas = panel(text, "capa-areas-heading", "capa-actions-heading")
    assert NONE_OPENED_OR_CLOSED in areas
    assert NONE_OPENED_OR_CLOSED in sources
    assert "<table" not in sources
