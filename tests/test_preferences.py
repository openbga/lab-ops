"""Per-user presentation preferences (core/preferences.py): kept on the server, never shared."""

import json

import pytest
from django.urls import reverse

from core.models import UserPreference
from core.preferences import clean

LAYOUT = {"order": ["name", "account_number"], "hidden": ["state"]}


def post(client, key, value):
    return client.post(
        reverse("preference"),
        json.dumps({"key": key, "value": value}),
        content_type="application/json",
    )


def page_prefs(client, path):
    """The preferences a page hands to its scripts ({% client_preferences %})."""
    response = client.get(path)
    html = response.content.decode()
    start = html.index('<script id="vr-preferences" type="application/json">') + len(
        '<script id="vr-preferences" type="application/json">'
    )
    return json.loads(html[start : html.index("</script>", start)])


@pytest.mark.django_db
def test_grid_layout_is_saved_per_user_and_isolated(client, staff):
    first, second = staff("technical-a", "technical"), staff("technical-b", "technical")
    client.force_login(first)
    assert post(client, "grid:clients.clients:v1", LAYOUT).status_code == 204
    assert page_prefs(client, reverse("clients:client-list")) == {"grid:clients.clients:v1": LAYOUT}
    client.force_login(second)
    assert page_prefs(client, reverse("clients:client-list")) == {}  # defaults for everyone else
    client.force_login(first)
    assert post(client, "grid:clients.clients:v1", None).status_code == 204  # reset
    # Only the grid layout is removed; the What's new seen mark (core.changelog) stays.
    assert not UserPreference.objects.filter(user=first).exclude(key="whats_new.seen").exists()


@pytest.mark.django_db
def test_bad_values_are_refused_and_stored_junk_falls_back(client, staff):
    user = staff("technical-a", "technical")
    client.force_login(user)
    assert post(client, "grid:clients.clients:v1", {"order": "account_number"}).status_code == 400
    assert post(client, "grid:x:v1", {"order": ["<b>"], "hidden": []}).status_code == 400
    assert (
        post(client, "page:clients:client-list", {"per_page": 50}).status_code == 400
    )  # server-set
    assert post(client, "theme", "dark").status_code == 400
    assert (
        client.post(reverse("preference"), "not json", content_type="text/plain").status_code == 400
    )
    assert client.get(reverse("preference")).status_code == 405
    # Something stored in an older format is ignored, not trusted.
    UserPreference.objects.create(
        user=user, key="grid:clients.clients:v1", value=["account_number"]
    )
    UserPreference.objects.create(user=user, key="page:clients:client-list", value={"per_page": 7})
    client.logout()
    client.force_login(user)
    assert page_prefs(client, reverse("clients:client-list")) == {}
    response = client.get(reverse("clients:client-list"))
    assert response.context["page_obj"].paginator.per_page == 25


def test_clean_accepts_only_the_declared_shapes():
    assert clean("grid:a.b:v1", LAYOUT) == LAYOUT
    assert clean("grid:a.b:v1", {**LAYOUT, "extra": 1}) is None
    assert clean("page:clients:client-list", {"per_page": 100, "sort": "-name"}) == {
        "per_page": 100,
        "sort": "-name",
    }
    assert clean("page:clients:client-list", {"per_page": True}) is None
    assert clean("page:clients:client-list", {"sort": "x; drop"}) is None
    assert clean("nav.collapsed", True) is True
    assert clean("nav.collapsed", "yes") is None


@pytest.mark.django_db
def test_page_size_and_sort_persist_per_user_and_page(client, staff):
    user, other = staff("technical-b", "technical"), staff("technical-c", "technical")
    client.force_login(user)
    url = reverse("clients:client-list")
    assert client.get(url).context["page_obj"].paginator.per_page == 25  # default
    client.get(url, {"per_page": 50, "sort": "account_number"})
    response = client.get(url)  # no parameters: the saved ones apply
    assert response.context["page_obj"].paginator.per_page == 50
    assert response.context["request"].GET["sort"] == "account_number"
    assert client.get(url, {"per_page": 100}).context["page_obj"].paginator.per_page == 100
    assert client.get(url).context["page_obj"].paginator.per_page == 100
    client.get(url, {"per_page": 9})  # invalid: refused by the view, never saved
    assert UserPreference.objects.get(user=user, key="page:clients:client-list").value == {
        "per_page": 100,
        "sort": "account_number",
    }
    client.force_login(other)
    assert client.get(url).context["page_obj"].paginator.per_page == 25


@pytest.mark.django_db
def test_sidebar_state_and_anonymous_requests(client, staff):
    assert post(client, "nav.collapsed", True).status_code == 302  # sign in first
    user = staff("supervisor-a", "supervisor")
    client.force_login(user)
    assert post(client, "nav.collapsed", True).status_code == 204
    assert page_prefs(client, reverse("dashboard")) == {"nav.collapsed": True}


@pytest.mark.parametrize("key", ["nav.pins", "nav.recent"])
def test_menu_lists_accept_only_distinct_staff_destination_keys(key):
    many = ["requests", "clients", "dashboard", "teams", "training", "due"]
    assert clean(key, many[:5]) == many[:5]
    assert clean(key, many) == (None if key == "nav.recent" else many)
    assert clean(key, []) == []
    assert clean(key, ["requests", "clients"]) == ["requests", "clients"]
    for bad in (
        "requests",
        {"key": "requests"},
        ["requests", "requests"],
        ["requests", "portal-home"],
        ["desk:request-detail"],
        ["/tickets/42/"],
        [False],
        [["requests"]],
    ):
        assert clean(key, bad) is None


@pytest.mark.django_db
def test_menu_lists_preserve_order_and_reset_independently_per_user(client, staff):
    first, second = staff("technical-a", "technical"), staff("technical-b", "technical")
    dashboard = reverse("dashboard")
    pins = ["requests", "clients"]
    recent = ["due", "requests"]
    assert post(client, "nav.pins", pins).status_code == 302
    client.force_login(first)
    assert post(client, "nav.pins", pins).status_code == 204
    assert post(client, "nav.recent", recent).status_code == 204
    assert post(client, "nav.pins", ["unknown"]).status_code == 400
    assert post(client, "nav.recent", ["/tickets/42/"]).status_code == 400
    assert page_prefs(client, dashboard) == {"nav.pins": pins, "nav.recent": recent}
    client.force_login(second)
    assert page_prefs(client, dashboard) == {}
    client.force_login(first)
    assert post(client, "nav.pins", []).status_code == 204
    assert post(client, "nav.recent", None).status_code == 204
    assert page_prefs(client, dashboard) == {"nav.pins": []}


@pytest.mark.django_db
def test_settings_are_read_for_every_page_not_kept_in_the_session(client, staff):
    # Before: read once per sign-in and kept in the session, so another tab's or workstation's
    # change showed only from the next sign-in, and a tab's copy could put back an older value.
    user = staff("technical-d", "technical")
    client.force_login(user)
    assert post(client, "nav.collapsed", True).status_code == 204
    assert page_prefs(client, reverse("dashboard")) == {"nav.collapsed": True}
    UserPreference.objects.filter(user=user).delete()  # removed elsewhere
    assert page_prefs(client, reverse("dashboard")) == {}
    assert "vr_preferences" not in client.session
