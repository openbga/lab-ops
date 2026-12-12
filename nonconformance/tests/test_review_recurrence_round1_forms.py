"""Two-browser recurrence workflows and compatibility with a form from the preceding release."""

import pytest
from django.db import transaction
from django.test import Client
from django.urls import reverse

from core.audit import record_event, snapshot
from core.models import AuditEvent
from nonconformance import capa_services, recurrence, signing
from nonconformance.models import CapaClosing, RecurrenceWatch
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    AREA,
    cur,
    fresh,
    hidden,
    marks_of,
    post_close,
    prepare,
    raise_nc,
    set_days,
    watched,
)

pytestmark = pytest.mark.django_db


def browser(person):
    client = Client()
    client.force_login(person)
    return client


def path(name, *objects):
    return reverse(f"nonconformance:{name}", args=[obj.pk for obj in objects])


def submit(client, url, **changes):
    """Post the values this browser saw, plus the person's edits."""
    opened = client.get(url)
    assert opened.status_code == 200
    fields = {f.name: f.value() for f in opened.context["form"]}
    fields = {key: value if value is not None else "" for key, value in fields.items()}
    return client.post(url, {**fields, **changes})


@pytest.fixture
def mark(ctx):  # noqa: F811
    watched(ctx)
    [row] = marks_of(raise_nc(ctx.tech))
    return row


def test_two_deciders_keep_the_first_decision_and_the_other_browsers_typing(ctx, mark):  # noqa: F811
    owner, supervisor = browser(ctx.agent), browser(ctx.lead)
    url = path("recurrence-decision", mark)
    opened = owner.get(url)
    assert submit(supervisor, url, decision="recurrence", note="Same cause.").status_code == 302
    second = owner.post(
        url, {**hidden(opened), "decision": "not_recurrence", "note": "A different assessment."}
    )
    assert second.status_code == 200
    assert recurrence.DECIDED in second.context["form"].non_field_errors()
    assert second.context["form"]["note"].value() == "A different assessment."
    assert second.context["form"]["decision"].value() == "not_recurrence"
    saved = fresh(mark)
    assert (saved.decided_by, saved.decision, saved.decision_note) == (
        ctx.lead,
        "recurrence",
        "Same cause.",
    )
    assert AuditEvent.objects.filter(action__endswith=".recurrence_decided").count() == 2


def test_reopened_capa_changes_owner_between_the_decision_page_and_save(ctx, mark):  # noqa: F811
    old_owner, supervisor = browser(ctx.agent), browser(ctx.lead)
    url = path("recurrence-decision", mark)
    opened = old_owner.get(url)
    assert opened.status_code == 200
    assert (
        submit(supervisor, path("capa-reopen", ctx.capa), reason="Review again.").status_code == 302
    )
    assert (
        submit(
            supervisor,
            path("capa-owner", ctx.capa),
            owner=ctx.tech.pk,
            reason="Transfer to the bench.",
        ).status_code
        == 302
    )
    denied = old_owner.post(url, {**hidden(opened), "decision": "recurrence", "note": "My review."})
    assert denied.status_code == 403
    assert fresh(mark).is_waiting
    assert (
        submit(browser(ctx.tech), url, decision="recurrence", note="New owner checked.").status_code
        == 302
    )
    assert fresh(mark).decided_by == ctx.tech


@pytest.mark.parametrize("change", ["lose_supervisor", "deactivate"])
def test_decision_is_refused_after_access_changes(ctx, mark, change):  # noqa: F811
    who = ctx.lead
    technical = ctx.tech.groups.get()
    who.groups.add(technical)
    reviewer = browser(who)
    url = path("recurrence-decision", mark)
    opened = reviewer.get(url)
    assert opened.status_code == 200
    if change == "lose_supervisor":
        who.groups.remove(who.groups.get(name="supervisor"))
    else:
        who.is_active = False
        who.save(update_fields=["is_active"])
    denied = reviewer.post(url, {**hidden(opened), "decision": "recurrence", "note": "My review."})
    if change == "lose_supervisor":
        assert denied.status_code == 403
    else:
        assert denied.status_code == 302 and reverse("account_login") in denied["Location"]
    assert fresh(mark).is_waiting
    assert not AuditEvent.objects.filter(action__endswith=".recurrence_decided").exists()


@pytest.mark.parametrize("changed", ["period", "area", "source"])
def test_closing_refreshes_what_the_second_browser_changed_before_it_signs(ctx, changed):  # noqa: F811
    set_days(ctx, 14)
    prepare(ctx, (AREA, "internal"))
    signer, editor = browser(ctx.lead2), browser(ctx.lead)
    opened = signer.get(path("capa-close", ctx.capa))
    assert opened.status_code == 200
    if changed == "period":
        saved = submit(
            editor, path("capa-settings"), recurrence_watch_days=17, reason="Extend monitoring."
        )
    else:
        saved = submit(
            editor,
            path("edit", ctx.linked_ncs[0]),
            reason="Correct the classification.",
            **{changed: "Packing" if changed == "area" else "audit"},
        )
    assert saved.status_code == 302
    refused = post_close(signer, ctx, opened, note="Checked by second reviewer.")
    assert refused.status_code == 200
    assert refused.context["refused"] == signing.SIGNED_CHANGED
    assert refused.context["form"]["note"].value() == "Checked by second reviewer."
    assert not CapaClosing.objects.exists() and not RecurrenceWatch.objects.exists()
    assert hidden(opened)["shown_digest"] != hidden(refused)["shown_digest"]
    assert post_close(signer, ctx, refused, note="Checked revised facts.").status_code == 302
    watch = RecurrenceWatch.objects.get(capa=ctx.capa)
    assert watch.period_days == (17 if changed == "period" else 14)
    assert [(p["area"], p["source"]) for p in watch.pairs] == [
        ("Packing" if changed == "area" else AREA, "audit" if changed == "source" else "internal")
    ]


def test_second_settings_save_preserves_the_winners_period_and_the_losers_typing(ctx):  # noqa: F811
    first, second = browser(ctx.lead), browser(ctx.lead2)
    url = path("capa-settings")
    opened = second.get(url)
    assert submit(first, url, recurrence_watch_days=25).status_code == 302
    stale = second.post(
        url, {**hidden(opened), "risk_levels": "Routine", "recurrence_watch_days": "40"}
    )
    assert stale.status_code == 200
    assert "changed after you opened" in str(stale.context["form"].non_field_errors())
    assert stale.context["form"]["risk_levels"].value() == "Routine"
    assert stale.context["form"]["recurrence_watch_days"].value() == "40"
    settings = capa_services.current_settings()
    assert (settings.risk_levels, settings.recurrence_watch_days) == ([], 25)


def test_previous_release_settings_form_does_not_silently_clear_the_period(ctx):  # noqa: F811
    set_days(ctx, 45)
    editor = browser(ctx.lead2)
    # These are all the fields on the CAPA lists form at 4225238. The supervisor
    # opens it on an older instance after someone has set a period on the new one.
    previous_form = {
        "reason": "Use the revised risk procedure.",
        "expected_revision": capa_services.current_settings().revision,
        "risk_levels": "Routine",
        "root_cause_methods": "",
    }
    answer = editor.post(path("capa-settings"), previous_form)
    assert answer.status_code in (200, 302)
    assert recurrence.watch_days() == 45, (
        "a list edit from the previous release cleared the 45-day period"
    )


def test_explicitly_empty_period_on_current_form_stops_only_future_watches(ctx):  # noqa: F811
    watched(ctx, days=45)
    assert (
        submit(
            browser(ctx.lead2),
            path("capa-settings"),
            recurrence_watch_days="",
            reason="End monitoring.",
        ).status_code
        == 302
    )
    assert recurrence.watch_days() == 0
    [mark] = marks_of(raise_nc(ctx.tech))
    assert mark.watch == ctx.watch and fresh(ctx.watch).period_days == 45


@pytest.mark.django_db(transaction=True)
def test_a_reopening_written_by_the_previous_release_ends_matching(ctx):  # noqa: F811
    watched(ctx)
    # Persist exactly the state and event written by reopen() in 4225238.
    # That release has no recurrence service. The new reader runs after its commit.
    with transaction.atomic():
        capa = cur(ctx)
        before = snapshot(capa)
        capa.status = "implementing"
        capa.closed_at = capa.closed_by = None
        capa.closure_note = ""
        capa.effectiveness = capa.effectiveness_note = ""
        capa.effectiveness_checked_at = capa.effectiveness_checked_by = None
        capa.revision += 1
        capa.save()
        record_event(
            actor=ctx.lead,
            action="capa.reopened",
            obj=capa,
            before=before,
            after=snapshot(capa),
            reason="Review again.",
        )

    assert not cur(ctx).is_closed
    raised = raise_nc(ctx.tech)
    matched_watches = [mark.watch_id for mark in marks_of(raised)]
    assert matched_watches == [], "a later record was marked against the reopened CAPA"
