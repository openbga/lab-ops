"""The recurrence pages: the Recurrences list, the decision form, the panels on the CAPA's and the
nonconformance's pages and the settings page's watch period. All data is synthetic."""

import pytest
from django.urls import reverse

from core.models import LabModule
from nonconformance import capa_services, recurrence
from nonconformance.models import CapaSettings, PossibleRecurrence, RecurrenceWatch
from nonconformance.tests.pages import assert_counted_panel
from nonconformance.tests.test_capa_services import ctx, helper  # noqa: F401
from nonconformance.tests.test_recurrence import (
    AREA,
    close,
    correct,
    cur,
    fresh,
    marks_of,
    other_world,
    prepare,
    raise_nc,
    set_days,
    watched,
)

pytestmark = pytest.mark.django_db

names = pytest.mark.parametrize

LIST = "nonconformance:recurrence-list"
DECISION = "nonconformance:recurrence-decision"


@pytest.fixture
def w(ctx):  # noqa: F811
    return watched(ctx)


@pytest.fixture
def marked(w):
    w.nc_marked = raise_nc(w.tech)
    w.mark = marks_of(w.nc_marked)[0]
    return w


def main(response):
    page = response.content.decode()
    return page[page.index("<main") : page.index("</main>")]


def sign_in_redirect(response):
    return response.status_code == 302 and "login" in response["Location"].lower()


# ------------------------------------------------------------------------------ routes


@names("name", ["lead", "lead2", "admin", "agent", "tech", "helper"])
def test_the_list_opens_for_every_staff_role(client, marked, name):
    client.force_login(getattr(marked, name))
    assert client.get(reverse(LIST)).status_code == 200


@names("route", [LIST, DECISION])
def test_anonymous_portal_and_roleless_accounts_are_kept_out(client, marked, route):
    args = [] if route == LIST else [marked.mark.pk]
    path = reverse(route, args=args)
    assert sign_in_redirect(client.get(path))
    for name in ("portal", "no_role"):
        client.force_login(getattr(marked, name))
        assert client.get(path).status_code == 403
        if route == DECISION:
            assert client.post(path, {"expected_revision": 1}).status_code == 403


@names("route", [LIST, DECISION])
def test_the_module_off_answers_404_to_everyone(client, marked, route):
    args = [] if route == LIST else [marked.mark.pk]
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    for name in ("lead", "agent", "tech", "no_role", "portal"):
        client.force_login(getattr(marked, name))
        assert client.get(reverse(route, args=args)).status_code == 404


@names(
    "name, code",
    [("agent", 200), ("lead", 200), ("lead2", 200), ("admin", 200), ("tech", 403), ("helper", 403)],
)
def test_the_decision_form_opens_for_the_owner_and_supervisors_only(client, marked, name, code):
    path = reverse(DECISION, args=[marked.mark.pk])
    client.force_login(getattr(marked, name))
    assert client.get(path).status_code == code
    posted = client.post(
        path, {"expected_revision": 1, "decision": "recurrence", "note": "Same step again."}
    )
    assert posted.status_code == (302 if code == 200 else 403)
    assert fresh(marked.mark).is_waiting == (code != 200)


def test_a_mark_that_does_not_exist_is_a_404(client, marked):
    client.force_login(marked.lead)
    assert client.get(reverse(DECISION, args=[10**9])).status_code == 404


def test_a_successful_decision_returns_to_the_capa_page(client, marked):
    client.force_login(marked.agent)
    path = reverse(DECISION, args=[marked.mark.pk])
    posted = client.post(
        path,
        {"expected_revision": 1, "decision": "not_recurrence", "note": "A different cause."},
        follow=False,
    )
    capa_page = reverse("nonconformance:capa-detail", args=[marked.capa.pk])
    assert (
        posted.status_code == 302 and posted["Location"] == capa_page
    )  # no fragment: the form dialog reloads on a new address
    row = fresh(marked.mark)
    assert row.decision == "not_recurrence" and row.decision_note == "A different cause."
    assert "Decision recorded." in [str(m) for m in posted.wsgi_request._messages]


def test_a_stale_post_shows_the_message_and_keeps_the_note(client, marked):
    PossibleRecurrence.objects.filter(pk=marked.mark.pk).update(revision=2)
    client.force_login(marked.lead)
    response = client.post(
        reverse(DECISION, args=[marked.mark.pk]),
        {"expected_revision": 1, "decision": "recurrence", "note": "My typed note"},
    )
    page = response.content.decode()
    assert response.status_code == 200
    assert "changed after you opened it" in page and "My typed note" in page
    assert fresh(marked.mark).is_waiting


def test_an_invalid_post_keeps_the_input_and_records_nothing(client, marked):
    client.force_login(marked.lead)
    path = reverse(DECISION, args=[marked.mark.pk])
    for data in (
        {"expected_revision": 1, "decision": "recurrence", "note": "   "},
        {"expected_revision": 1, "decision": "", "note": "A note I typed"},
        {"expected_revision": 1, "decision": "maybe", "note": "A note I typed"},
    ):
        response = client.post(path, data)
        assert response.status_code == 200
        assert fresh(marked.mark).is_waiting
    assert "A note I typed" in response.content.decode()


def test_a_decided_mark_opens_back_on_the_capa_with_the_reason(client, marked):
    client.force_login(marked.lead)
    path = reverse(DECISION, args=[marked.mark.pk])
    client.post(path, {"expected_revision": 1, "decision": "recurrence", "note": "Again."})
    response = client.get(path)
    assert response.status_code == 302
    assert response["Location"].startswith(
        reverse("nonconformance:capa-detail", args=[marked.capa.pk])
    )
    assert recurrence.DECIDED in [str(m) for m in response.wsgi_request._messages]
    again = client.post(
        path, {"expected_revision": 2, "decision": "not_recurrence", "note": "Second try."}
    )
    assert again.status_code == 200 and recurrence.DECIDED in again.content.decode()
    assert fresh(marked.mark).decision == "recurrence"


def test_the_decision_form_names_both_records(client, marked):
    client.force_login(marked.agent)
    page = main(client.get(reverse(DECISION, args=[marked.mark.pk])))
    assert marked.capa.number in page and marked.nc_marked.number in page
    assert "Is it a recurrence?" in page and 'name="note"' in page


# ------------------------------------------------------------------------------ the list


@pytest.fixture
def many(w, tech):
    """Four marks: two on w's CAPA (one decided), one on a CAPA owned by tech, in 'Cold room'."""
    first = w.nc_marked = raise_nc(tech, title="First recurrence title")
    second = raise_nc(tech, title="Second recurrence title")
    third_world = other_world(w, "Cold room CAPA")
    prepare(third_world, ("Cold room", "audit"))
    capa_services.set_owner(
        reason="Assign someone to investigate.",
        actor=w.lead,
        capa=cur(third_world),
        expected_revision=cur(third_world).revision,
        owner=w.tech,
    )
    close(third_world)
    third = raise_nc(w.lead, area="COLD  ROOM", source="audit", title="Third recurrence title")
    w.ncs = (first, second, third)
    w.other_capa = third_world.capa
    recurrence.decide(
        actor=w.lead,
        mark=marks_of(first)[0],
        expected_revision=1,
        decision="recurrence",
        note="It recurred.",
    )
    return w


def listed(client, user, **params):
    client.force_login(user)
    response = client.get(reverse(LIST), params)
    assert response.status_code == 200
    return [row.nonconformance_id for row in response.context["page_obj"]]


def test_the_list_shows_what_waits_by_default(client, many):
    first, second, third = many.ncs
    assert set(listed(client, many.lead)) >= {second.pk, third.pk}
    assert first.pk not in listed(client, many.lead)


@names(
    "params, expected",
    [
        ({"show": "decided"}, {0}),
        ({"show": "any"}, {0, 1, 2}),
        ({"show": ""}, {1, 2}),
        ({"show": "any", "decision": "recurrence"}, {0}),
        ({"show": "any", "decision": "not_recurrence"}, set()),
    ],
)
def test_the_show_and_decision_filters(client, many, params, expected):
    found = set(listed(client, many.lead, **params))
    assert found & {n.pk for n in many.ncs} == {many.ncs[i].pk for i in expected}


def test_mine_lists_what_waits_on_the_capas_i_own(client, many):
    first, second, third = many.ncs
    mine = set(listed(client, many.agent, show="mine"))
    assert second.pk in mine and first.pk not in mine and third.pk not in mine
    assert set(listed(client, many.tech, show="mine")) & {n.pk for n in many.ncs} == {third.pk}
    assert not set(listed(client, many.lead, show="mine")) & {n.pk for n in many.ncs}


def test_search_by_number_and_area(client, many):
    first, second, third = many.ncs
    assert listed(client, many.lead, show="any", q=second.number) == [second.pk]
    assert listed(client, many.lead, show="any", q=many.other_capa.number) == [third.pk]
    assert listed(client, many.lead, show="any", q="cold") == [third.pk]
    assert listed(client, many.lead, show="any", q="nothing matches this") == []


def test_the_list_shows_the_numbers_links_and_a_notice_when_no_period_is_set(client, many):
    client.force_login(many.lead)
    page = main(client.get(reverse(LIST), {"show": "any"}))
    for nc in many.ncs:
        assert nc.number in page
    assert (
        reverse("nonconformance:capa-detail", args=[many.capa.pk]) + "#recurrence-heading" in page
    )
    assert "No watch set" not in page
    set_days(many, None)
    assert "No watch set" in main(client.get(reverse(LIST)))


def test_an_empty_list_says_so(client, ctx):  # noqa: F811
    client.force_login(ctx.lead)
    page = main(client.get(reverse(LIST)))
    assert "No possible recurrences yet" in page and "No watch set" in page


def test_a_bad_filter_value_is_not_a_server_error(client, many):
    client.force_login(many.lead)
    response = client.get(reverse(LIST), {"show": "bogus", "decision": "bogus"})
    assert response.status_code == 200
    assert list(response.context["page_obj"]) == []


# ------------------------------------------------------------------------------ record pages


def test_the_capa_page_shows_the_watch_and_the_marks(client, marked):
    client.force_login(marked.lead)
    response = client.get(reverse("nonconformance:capa-detail", args=[marked.capa.pk]))
    page = main(response)
    assert_counted_panel(response, "recurrence-heading", "Recurrence watch", 1)
    assert "Watching" in page and f"from closing {marked.closing.number}" in page
    assert marked.nc_marked.number in page and "Waiting for a decision" in page
    assert AREA in page and "Found internally" in page
    [watch] = response.context["watches"]
    assert watch.in_force and watch.last_day == marked.watch.ends_on
    assert reverse(DECISION, args=[marked.mark.pk]) in page


@names(
    "name, offered",
    [("agent", True), ("lead", True), ("lead2", True), ("tech", False), ("helper", False)],
)
def test_the_decision_button_is_for_the_owner_and_supervisors_while_it_waits(
    client, marked, name, offered
):
    path = reverse(DECISION, args=[marked.mark.pk])
    client.force_login(getattr(marked, name))
    capa_page = main(client.get(reverse("nonconformance:capa-detail", args=[marked.capa.pk])))
    nc_page = main(client.get(reverse("nonconformance:detail", args=[marked.nc_marked.pk])))
    assert (path in capa_page) is offered and (path in nc_page) is offered
    client.force_login(marked.lead)
    client.post(path, {"expected_revision": 1, "decision": "recurrence", "note": "It recurred."})
    for user in (marked.lead, getattr(marked, name)):
        client.force_login(user)
        for url in (
            reverse("nonconformance:capa-detail", args=[marked.capa.pk]),
            reverse("nonconformance:detail", args=[marked.nc_marked.pk]),
        ):
            page = main(client.get(url))
            assert path not in page
            assert "A recurrence" in page and "It recurred." in page


def test_the_capa_page_of_a_watch_that_was_reopened_says_so(client, marked):
    from nonconformance.tests.test_recurrence import reopen

    reopen(marked)
    client.force_login(marked.lead)
    page = main(client.get(reverse("nonconformance:capa-detail", args=[marked.capa.pk])))
    assert "Ended when it was reopened" in page and "Watching" not in page


def test_the_capa_page_with_no_watch_explains_why(client, ctx):  # noqa: F811
    client.force_login(ctx.lead)
    path = reverse("nonconformance:capa-detail", args=[ctx.capa.pk])
    assert "has set no recurrence watch period" in main(client.get(path))
    set_days(ctx, 20)
    assert "next 20 days" in main(client.get(path))


def test_the_capa_page_history_names_the_watch_and_the_marks(client, marked):
    client.force_login(marked.lead)
    page = main(client.get(reverse("nonconformance:capa-detail", args=[marked.capa.pk])))
    assert "Recurrence watch started" in page and "Possible recurrence marked" in page
    client.post(
        reverse(DECISION, args=[marked.mark.pk]),
        {"expected_revision": 1, "decision": "not_recurrence", "note": "Other cause."},
    )
    page = main(client.get(reverse("nonconformance:capa-detail", args=[marked.capa.pk])))
    assert "Recurrence decision recorded" in page and "Not a recurrence" in page


def test_the_nonconformance_page_shows_the_panel_only_when_marked(client, marked):
    client.force_login(marked.tech)
    unmarked = raise_nc(marked.tech, area="Elsewhere")
    response = client.get(reverse("nonconformance:detail", args=[unmarked.pk]))
    assert 'href="#recurrence-heading"' not in response.content.decode()
    assert 'id="recurrence-heading"' not in main(response)
    response = client.get(reverse("nonconformance:detail", args=[marked.nc_marked.pk]))
    assert_counted_panel(response, "recurrence-heading", "Possible recurrence", 1)
    page = main(response)
    assert marked.capa.number in page and marked.capa.title in page
    assert "Waiting for a decision" in page and "Marked as a possible recurrence" in page
    assert reverse("nonconformance:capa-detail", args=[marked.capa.pk]) in page


def test_a_correction_that_marks_is_shown_in_the_history(client, marked):
    late = raise_nc(marked.tech, area="Elsewhere")
    correct(marked, late, area=AREA)
    client.force_login(marked.lead)
    page = main(client.get(reverse("nonconformance:detail", args=[late.pk])))
    assert "Marked as a possible recurrence" in page and f"Of {marked.capa.number}" in page


# ------------------------------------------------------------------------------ settings page

SETTINGS = "nonconformance:capa-settings"


def post_settings(client, **over):
    data = {
        "reason": "Use the revised risk procedure.",
        "expected_revision": capa_services.current_settings().revision,
        "risk_levels": "",
        "root_cause_methods": "",
        **over,
    }
    return client.post(reverse(SETTINGS), data)


def test_a_supervisor_sees_the_field_and_others_the_read_only_panel(client, ctx):  # noqa: F811
    set_days(ctx, 21)
    client.force_login(ctx.lead)
    page = main(client.get(reverse(SETTINGS)))
    assert 'name="recurrence_watch_days"' in page and 'value="21"' in page
    client.force_login(ctx.tech)
    page = main(client.get(reverse(SETTINGS)))
    assert 'name="recurrence_watch_days"' not in page
    assert "For 21 days after a CAPA closes" in page
    set_days(ctx, None)
    assert "None set" in main(client.get(reverse(SETTINGS)))


@names("name", ["tech", "agent", "helper"])
def test_a_post_by_a_non_supervisor_is_refused(client, ctx, name):  # noqa: F811
    client.force_login(getattr(ctx, name))
    assert post_settings(client, recurrence_watch_days=30).status_code == 403
    assert not CapaSettings.objects.filter(recurrence_watch_days__isnull=False).exists()


def test_a_supervisor_saves_changes_and_clears_the_period_on_the_page(client, ctx):  # noqa: F811
    client.force_login(ctx.lead)
    assert post_settings(client, recurrence_watch_days=45).status_code == 302
    assert recurrence.watch_days() == 45
    assert post_settings(client, recurrence_watch_days="").status_code == 302
    assert recurrence.watch_days() == 0
    assert capa_services.current_settings().recurrence_watch_days is None


@names("bad", ["0", "731", "-5", "abc", "2.5"])
def test_the_page_refuses_a_bad_period_and_keeps_the_input(client, ctx, bad):  # noqa: F811
    client.force_login(ctx.lead)
    response = post_settings(client, recurrence_watch_days=bad, risk_levels="Typed level")
    assert response.status_code == 200
    assert "Typed level" in response.content.decode()
    assert not CapaSettings.objects.filter(recurrence_watch_days__isnull=False).exists()


def test_a_stale_settings_post_is_shown_and_saves_nothing(client, ctx):  # noqa: F811
    set_days(ctx, 10)
    client.force_login(ctx.lead)
    response = post_settings(client, expected_revision=1, recurrence_watch_days=99)
    assert response.status_code == 200 and "changed after you opened" in response.content.decode()
    assert recurrence.watch_days() == 10


def test_the_watch_a_closing_started_keeps_its_period_when_the_setting_changes(ctx):  # noqa: F811
    watched(ctx, days=30)
    set_days(ctx, 5)
    assert RecurrenceWatch.objects.get().period_days == 30
    assert recurrence.watch_days() == 5
