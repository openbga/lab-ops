"""Round four: the paired programme/item read and HEAD for plans opened from an item."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext

from internal_audits import programme_services as ps
from internal_audits import programme_views, services
from internal_audits.models import Audit, Programme, ProgrammeItem
from internal_audits.tests.conftest import fresh
from internal_audits.tests.test_pages import url
from internal_audits.tests.test_programme_services import add, approve, events, remove, write
from internal_audits.tests.test_review_audits_round1_forms import browser
from internal_audits.tests.test_review_programme_round1_plan import drawn_plan
from nonconformance.tests.test_review_kept_typing_nonconformance import PostedControls

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action", ["edit", "remove"])
def test_forms_read_item_and_programme_in_one_statement(modules_on, sup, action):
    programme = write(sup)
    item = add(programme, sup)
    editor = browser(sup)
    address = url(f"programme-item-{action}", programme.pk, item.pk)
    with CaptureQueriesContext(connection) as queries:
        page = editor.get(address)
    parent_table = connection.ops.quote_name(Programme._meta.db_table)
    item_table = connection.ops.quote_name(ProgrammeItem._meta.db_table)
    reads = [
        entry["sql"]
        for entry in queries.captured_queries
        if entry["sql"].lstrip().startswith("SELECT")
        and any(table in entry["sql"] for table in [parent_table, item_table])
    ]
    assert len(reads) == 1 and parent_table in reads[0] and item_table in reads[0], reads
    assert page.context["programme"].pk == programme.pk and page.context["item"].pk == item.pk
    assert PostedControls(page).values["expected_revision"] == str(fresh(programme).revision)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["edit", "remove"])
def test_valid_post_rereads_a_removal_committed_after_join(
    modules_on, aud, sup, monkeypatch, action
):
    programme = write(aud)
    item = add(programme, aud)
    editor, colleague = browser(aud), browser(sup)
    address = url(f"programme-item-{action}", programme.pk, item.pk)
    removal = url("programme-item-remove", programme.pk, item.pk)
    values = PostedControls(editor.get(address)).values
    other = PostedControls(colleague.get(removal)).values
    before = events(programme).count()
    draft = (
        {"area": "Night shift", "change_reason": "Cover evening dispatch."}
        if action == "edit"
        else {"reason": "My proposed reason."}
    )

    def save_removal():
        try:
            assert (
                colleague.post(removal, {**other, "reason": "Transferred to dispatch."}).status_code
                == 302
            )
        finally:
            connections.close_all()

    original = programme_views._programme_and_item
    with ThreadPoolExecutor(max_workers=1) as pool:

        def read_then_remove(*args, **kwargs):
            parent, live = original(*args, **kwargs)
            assert live.removed_at is None and str(parent.revision) == values["expected_revision"]
            monkeypatch.setattr(programme_views, "_programme_and_item", original)
            pool.submit(save_removal).result(timeout=15)
            return parent, live

        monkeypatch.setattr(programme_views, "_programme_and_item", read_then_remove)
        declined = editor.post(address, {**values, **draft})
    assert declined.status_code == 200
    assert list(declined.context["form"].non_field_errors()) == [ps.ITEM_GONE]
    returned = PostedControls(declined).values
    assert all(returned[key] == value for key, value in draft.items())
    assert fresh(item).removal_reason == "Transferred to dispatch."
    assert fresh(item).area == item.area and events(programme).count() == before + 1


@pytest.mark.parametrize(
    "state", ["eligible", "removed", "not-approved", "expired", "missing", "malformed"]
)
def test_head_matches_get_for_item_eligibility_and_form_metadata(
    modules_on, sup, monkeypatch, state
):
    programme = write(sup)
    item = add(
        programme, sup, area="Réception & tri", processes="Packing <A>", requirements="SYN-3"
    )
    if state != "not-approved":
        approve(programme, sup)
    if state == "removed":
        remove(programme, sup, item)
    today = programme.period_to + timedelta(days=int(state == "expired"))
    monkeypatch.setattr(services, "laboratory_today", lambda: today)
    key = {"missing": item.pk + 1, "malformed": "invalid-id"}.get(state, item.pk)
    reader = browser(sup)
    endpoint = url("create")
    get = reader.get(endpoint, {"item": key})
    head = reader.head(endpoint, {"item": key})
    assert head.status_code == get.status_code == 200 and head.content == b""
    assert head.context["form"].initial == get.context["form"].initial
    assert head["Content-Type"] == get["Content-Type"]
    assert head["Cache-Control"] == get["Cache-Control"]
    if "Content-Length" in head:
        assert int(head["Content-Length"]) == len(get.content)
    values = PostedControls(get).values
    assert values.get("items") == (str(item.pk) if state == "eligible" else None)
    assert [values[name] for name in ["areas", "processes", "requirements"]] == (
        [item.area, item.processes, item.requirements] if state == "eligible" else ["", "", ""]
    )
    assert not Audit.objects.exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["current", "legacy"])
def test_create_post_with_item_in_url_respects_an_empty_selection(
    modules_on, sup, plan_args, monkeypatch, legacy
):
    programme = write(sup)
    item = add(programme, sup)
    approve(programme, sup)
    monkeypatch.setattr(services, "laboratory_today", lambda: programme.period_to)
    planner = browser(sup)
    data = drawn_plan(planner, "create", None, item, plan_args, sup)
    data.pop("items")
    if legacy:
        data.pop("items_offered")
    endpoint = url("create") + f"?item={item.pk}"
    response = planner.post(endpoint, data)
    assert response.status_code == 302
    saved = Audit.objects.get(title=data["title"])
    assert not services.live_coverage(saved).exists()
