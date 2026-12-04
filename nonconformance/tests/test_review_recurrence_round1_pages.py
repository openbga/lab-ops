"""Cross-check the watch's recorded facts against the facts offered to staff on its pages."""

import pytest
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    AREA,
    correct,
    marks_of,
    raise_nc,
    set_days,
    watched,
)

pytestmark = pytest.mark.django_db


def page_text(response):
    assert response.status_code == 200
    main = response.content.decode().split("<main", 1)[1].split(">", 1)[1].split("</main>", 1)[0]
    return " ".join(strip_tags(main).split())


def test_list_help_after_clearing_period_with_an_active_watch(ctx, client):  # noqa: F811
    watched(ctx)
    set_days(ctx, None)
    nc = raise_nc(ctx.tech)
    assert [row.watch_id for row in marks_of(nc)] == [ctx.watch.pk]

    client.force_login(ctx.lead)
    listed = client.get(reverse("nonconformance:recurrence-list"))
    assert nc.number in page_text(listed)
    assert "No watch set" in page_text(listed)
    advice = listed.context["page_documentation"]["good_to_know"]
    assert not any("Nothing is marked while no watch period is set" in line for line in advice), (
        f"{nc.number} was marked after the period was cleared, yet the list's help says "
        "'Nothing is marked while no watch period is set.'"
    )


def test_decision_form_identifies_a_corrected_pair_as_the_values_at_marking(ctx, client):  # noqa: F811
    watched(ctx)
    nc = raise_nc(ctx.tech, area="Packing", source="audit")
    assert not marks_of(nc)
    correct(ctx, nc, area=AREA, source="internal")
    [mark] = marks_of(nc)
    assert mark.marked_at > nc.raised_at
    # Correct once more: the mark's preserved classification now differs from both
    # the original record and the record as the decision maker sees it today.
    correct(ctx, nc, area="Archive", source="equipment")
    client.force_login(ctx.agent)
    response = client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk]))
    text = page_text(response)
    assert AREA in text and nc.number in text
    raised = timezone.localdate(nc.raised_at).isoformat()
    claim = f"raised {raised} in {AREA}, Found internally"
    assert claim not in text, (
        f"The form says '{claim}'. The original pair was Packing, Audit finding."
    )


def test_deciding_a_mark_on_a_reopened_capa_gives_applicable_next_steps(ctx, client):  # noqa: F811
    from nonconformance import recurrence
    from nonconformance.tests.test_capa_services import cur, reopen

    watched(ctx)
    [mark] = marks_of(raise_nc(ctx.tech))
    reopened = reopen(ctx)
    assert not reopened.is_closed
    client.force_login(ctx.agent)
    form = client.get(reverse("nonconformance:recurrence-decision", args=[mark.pk]))
    instructions = page_text(form)
    help_text = " ".join(form.context["page_documentation"]["good_to_know"])
    recurrence.decide(
        actor=ctx.agent,
        mark=mark,
        expected_revision=mark.revision,
        decision="recurrence",
        note="The same synthetic label error occurred.",
    )
    assert cur(ctx).status == reopened.status
    assert f"can reopen {ctx.capa.number}" not in instructions and "the CAPA stays closed" not in (
        help_text
    ), f"The CAPA is {reopened.get_status_display()}. The decision form and help say it is closed."
