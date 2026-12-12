"""Laboratory assignments on shared quality records, including previous signatures."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.history import read_history
from core.models import AuditEvent, SignOffMeaning
from locations.models import PerformingLaboratory
from locations.quality import WHOLE
from nonconformance import capa_services, services, signing
from nonconformance.models import Capa, Nonconformance
from nonconformance.tests.test_capa_services import ctx as ctx
from nonconformance.tests.test_capa_services import helper as helper
from nonconformance.tests.test_capa_summary import reopened, signed_closing
from nonconformance.tests.test_review_my_work_round1_actions import action_list as action_list
from nonconformance.tests.test_review_my_work_round1_actions import action_url
from nonconformance.tests.test_review_recurrence_round1_concurrency import submit
from nonconformance.tests.test_signed_closing import kind as kind

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("module_on")]
NC = dict(title="Missing log", description="One entry absent.", source="internal", severity="minor")
CAPA = dict(title="Check logs", problem="Missing entries.", origin="trend")
REASON = "Correct the laboratory on the log."
RECORDS = pytest.mark.parametrize(
    "prefix,family,model,values,create",
    [
        ("", "nc", Nonconformance, NC, services.raise_nonconformance),
        ("capa-", "capa", Capa, CAPA, capa_services.raise_capa),
    ],
)


@pytest.fixture
def lab():
    return PerformingLaboratory.objects.create(name="River Laboratory", code="RIVER")


@RECORDS
def test_create_edit_and_keep_retired_laboratory(
    client, lead, tech, lab, prefix, family, model, values, create
):
    client.force_login(lead)
    url = reverse(f"nonconformance:{prefix}create")
    assert client.post(url, {**values, "laboratory": lab.pk}).status_code == 302
    record = model.objects.get()
    assert record.laboratory == lab
    edit = reverse(f"nonconformance:{prefix}edit", args=[record.pk])
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    with pytest.raises(ValidationError, match="active performing laboratory"):
        create(actor=lead, laboratory=lab, **values)
    assert "(inactive)" in client.get(edit).text
    assert client.post(url, {**values, "laboratory": lab.pk}).context["form"].errors["laboratory"]
    update = services.update_details if family == "nc" else capa_services.update_details
    # An integration omitting the new argument must leave the laboratory alone.
    corrected = update(
        actor=lead,
        **{family: record},
        expected_revision=record.revision,
        reason=REASON,
        **{**values, "title": "Correction to log"},
    )
    assert corrected.laboratory == lab
    data = {
        **values,
        "title": corrected.title,
        "expected_revision": corrected.revision,
        "laboratory": "",
        "reason": REASON,
    }
    assert client.post(edit, data).status_code == 302
    record.refresh_from_db()
    assert record.laboratory is None
    assert client.post(edit, {**data, "title": "Stale edit"}).context["form"].non_field_errors()
    report = read_history(tech, family, record.pk)
    assert not report.incomplete
    entry = report.entries[-1]
    assert entry.reason == REASON
    [change] = entry.changes
    assert (change.field, change.before, change.after) == (
        "Performing laboratory ID",
        str(lab.pk),
        None,
    )
    event = AuditEvent.objects.get(pk=entry.event_ids[0])
    assert (event.before["laboratory"], event.after["laboratory"]) == (lab.pk, None)


@RECORDS
def test_filter_group_and_count_with_retired_lab(
    client, lead, tech, portal, lab, prefix, family, model, values, create
):
    other = PerformingLaboratory.objects.create(name="Annex", code="ANNEX")
    entries = [
        create(actor=lead, owner=tech, laboratory=place, **values)
        for place in (lab, None, other, lab)
    ]
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    client.force_login(tech)
    url = reverse(f"nonconformance:{prefix}list")
    assert list(client.get(url, {"sort": "laboratory"}).context["page_obj"]) == [
        entries[2],
        entries[0],
        entries[3],
        entries[1],
    ]
    for selected, expected in [
        (lab.pk, [entries[0], entries[3]]),
        ("organization", [entries[1]]),
        ("0", []),
    ]:
        response = client.get(url, {"sort": "-laboratory", "laboratory": selected})
        assert list(response.context["page_obj"]) == expected
        assert bool(response.context["filter_form"].errors) == (selected == "0")
    detail = reverse(f"nonconformance:{prefix}detail", args=[entries[0].pk])
    assert lab.name in client.get(detail).text
    model.objects.filter(pk=entries[3].pk).update(raised_at=timezone.now() - timedelta(days=400))
    if family == "capa":
        signed_closing(entries[3], lead, timezone.now())
        reopened(entries[3])
        signed_closing(entries[3], lead, timezone.now())
    counts = client.get(reverse("nonconformance:summary")).context["laboratories"]
    by_name = {row["label"]: row for row in counts}
    for name in (lab.name, WHOLE, other.name):
        assert by_name[name]["raised" if family == "nc" else "opened"] == 1
    assert by_name[lab.name]["closed"] == (2 if family == "capa" else 0)
    client.force_login(portal)
    assert client.get(url, {"laboratory": lab.pk}).status_code == 403


def test_action_list_follows_the_parent_laboratory(action_list, client, lead, lab):
    key, make, _, _ = action_list
    action = make(lead, "Review log", timezone.localdate(), "open")
    client.force_login(lead)
    url = action_url(key)
    assert list(client.get(url, {"laboratory": "organization"}).context["page_obj"]) == [action]
    parent = action.nonconformance if key == "corrective-actions" else action.capa
    type(parent).objects.filter(pk=parent.pk).update(laboratory=lab)
    assert not client.get(url, {"laboratory": "organization"}).context["page_obj"]
    selected = client.get(url, {"laboratory": lab.pk, "sort": "laboratory", "show": "mine"})
    assert list(selected.context["page_obj"]) == [action]
    assert lab.name in selected.text.split("<tbody>")[1]


def test_linked_records_keep_their_own_scope(
    client, lab, lead, agent, restricted_ticket, complaint
):
    nc = services.open_from_complaint(
        actor=lead,
        request=complaint,
        expected_revision=complaint.revision,
        title=NC["title"],
        description=NC["description"],
        severity=NC["severity"],
    )
    assert nc.laboratory is None
    record = services.raise_nonconformance(actor=lead, laboratory=lab, owner=agent, **NC)
    services.link_ticket(
        actor=lead,
        nc=record,
        expected_revision=record.revision,
        request=restricted_ticket,
        reason=REASON,
    )
    record.refresh_from_db()
    client.force_login(agent)
    detail = client.get(reverse("nonconformance:detail", args=[record.pk]))
    assert lab.name in detail.text and restricted_ticket.number not in detail.text
    opened = client.get(reverse("nonconformance:capa-from-nc", args=[record.pk]))
    assert opened.context["form"]["laboratory"].value() == lab.pk
    capa = capa_services.open_from_nonconformance(
        actor=agent,
        nc=record,
        expected_revision=record.revision,
        title=CAPA["title"],
        problem=CAPA["problem"],
        reason=REASON,
    )
    assert capa.laboratory == lab


def test_open_from_a_retired_laboratory_does_not_assign_it(lead, lab):
    nc = services.raise_nonconformance(actor=lead, laboratory=lab, **NC)
    PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
    data = dict(
        actor=lead,
        nc=nc,
        expected_revision=nc.revision,
        title=CAPA["title"],
        problem=CAPA["problem"],
        reason=REASON,
    )
    with pytest.raises(ValidationError, match="active performing laboratory"):
        capa_services.open_from_nonconformance(**data, laboratory=lab)
    assert capa_services.open_from_nonconformance(**data).laboratory is None


def test_previous_closing_and_new_laboratory_snapshot(kind, lab):
    facts = kind.facts()
    assert facts[kind.facts_key].pop("laboratory") == {"id": None, "label": WHOLE}
    facts["closing"]["note"] = "Closed before laboratory assignments."
    previous = signoffs.sign(
        signer=kind.closer,
        meaning=SignOffMeaning.APPROVED,
        record_type=kind.record_type,
        record_id=kind.pk,
        facts=facts,
    )
    old = kind.new_closing(1, previous)
    record = kind.record()
    type(record).objects.filter(pk=record.pk).update(laboratory=lab)
    digest = kind.digest(kind.closer)
    PerformingLaboratory.objects.filter(pk=lab.pk).update(name="New name")
    with pytest.raises(ValidationError, match="What you would sign changed"):
        kind.close(shown_digest=digest)
    kind.close()
    PerformingLaboratory.objects.filter(pk=lab.pk).update(name="Later name")
    assert signing.closing_holds(old, previous, kind.record_type, kind.pk, kind.facts_key)
    latest = kind.closing_sign_offs()[-1]
    assert signoffs.signed(latest)["record"][kind.facts_key]["laboratory"] == {
        "id": lab.pk,
        "label": "New name",
    }


@pytest.mark.django_db(transaction=True)
def test_assignment_rechecks_a_laboratory_being_retired(lead, lab):
    with ThreadPoolExecutor() as pool, transaction.atomic():
        PerformingLaboratory.objects.filter(pk=lab.pk).update(is_active=False)
        _, attempt = submit(
            pool, lambda: services.raise_nonconformance(actor=lead, laboratory=lab, **NC)
        )
        with pytest.raises(ValidationError, match="editing this laboratory"):
            attempt.result(timeout=10)
    assert not Nonconformance.objects.exists()


def test_reverse_migration_cannot_discard_a_named_laboratory(lead, lab):
    record = capa_services.raise_capa(actor=lead, laboratory=lab, **CAPA)
    with pytest.raises(IrreversibleError, match="performing laboratory"), transaction.atomic():
        connection.cursor().execute("SET CONSTRAINTS ALL IMMEDIATE")
        MigrationExecutor(connection).migrate(
            [("nonconformance", "0014_merge_0013_decision_signatures_0013_external_origin")]
        )
    record.refresh_from_db()
    assert record.laboratory == lab
