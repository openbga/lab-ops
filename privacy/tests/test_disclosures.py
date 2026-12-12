"""Synthetic ticket and person disclosures. No key is used to join or render an accounting."""

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from core import modules
from core.models import AuditEvent
from desk.models import RequestEntry, ServiceRequest
from links.models import ExternalSystem
from links.services import add_link, remove_link, update_link
from privacy import disclosure_services as services
from privacy.disclosure_selectors import disclosure_log, history
from privacy.models import Disclosure
from privacy.permissions import CAPABILITY
from region_access import services as regions
from taxonomy.models import RequestCategory
from teams.models import Team, TeamMembership, ensure_default_team

pytestmark = pytest.mark.django_db
KEY = "TEST-MASKED-0012"
DETAILS = {
    "recipient": "Example county office",
    "address": "10 Example Lane",
    "description": "Report title",
    "purpose": "Example audit",
}


def _user(name, role, *, patient=True):
    user = User.objects.create(username=name, email=f"{name}@example.invalid")
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    if patient:
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label="accounts", codename=CAPABILITY)
        )
    return user


def _ticket(ctx, number, *, team=None):
    return ServiceRequest.objects.create(
        number=number,
        category=ctx.category,
        team=team or ensure_default_team(),
        channel="phone",
        subject="Example",
        created_by=ctx.actor,
    )


def _attach(ctx, ticket, *, key=KEY, system=None, kind="patient"):
    attachment, _ = add_link(
        actor=ctx.actor,
        system=system or ctx.system,
        request_id=ticket.pk,
        record_type=kind,
        identifier=key,
    )
    ticket.refresh_from_db()
    return {
        "ticket_id": ticket.pk,
        "expected_revision": ticket.revision,
        "person_id": attachment.pk,
        "link_revision": attachment.link.revision,
    }


@pytest.fixture
def case():
    ctx = SimpleNamespace(
        admin=_user("setup", "admin", patient=False),
        actor=_user("worker", "supervisor"),
        category=RequestCategory.objects.create(
            key="restricted", name="Restricted", is_restricted=True
        ),
        system=ExternalSystem.objects.create(key="test", name="Example system"),
        today=timezone.localdate(),
    )
    modules.set_enabled(
        actor=ctx.admin, key="privacy", enabled=True, expected_revision=0, reason="Example."
    )
    ctx.ticket = _ticket(ctx, "REQ-000101")
    ctx.target = _attach(ctx, ctx.ticket)
    return ctx


def _record(ctx, **values):
    return services.record_disclosure(
        **({"actor": ctx.actor, "disclosed_on": ctx.today} | DETAILS | ctx.target | values)
    )


def _export(ctx, **values):
    return services.export_accounting(
        **({"actor": ctx.actor, "start": ctx.today, "end": ctx.today} | ctx.target | values)
    )


def _url(route, pk):
    return reverse("privacy:disclosure-" + route, args=[pk])


def _post(ctx):
    return {k: v for k, v in ctx.target.items() if k != "ticket_id"}


def test_only_explicit_current_person_associations_are_exported(case):
    old = _record(case, person_id=None)
    assert _export(case) == []
    linked = _record(case, replaces_id=old.pk, reason="Checked the reference")
    assert _export(case) == [(case.today, *DETAILS.values(), "")]
    assert disclosure_log(case.actor).get().disclosure_count == 1
    assert list(history(case.actor, case.ticket.pk)) == [old, linked]
    for reason in ("", "Already replaced"):
        with pytest.raises(ValidationError):
            _record(case, replaces_id=old.pk, reason=reason)
    with pytest.raises(ValidationError, match="Change at least"):
        _record(case, replaces_id=linked.pk, reason="No change")
    with pytest.raises(ValidationError, match="Explain why"):
        _record(case, replaces_id=linked.pk, recipient="Correction", reason=" ")
    remove_link(actor=case.actor, attachment_id=linked.person_id, reason_code="wrong_person")
    with pytest.raises(ValidationError):
        _export(case)
    for key in ("TEST-SECOND-0012", KEY):
        new = _attach(case, case.ticket, key=key)
        assert _export(case, **new) == []
        if key != KEY:
            remove_link(actor=case.actor, attachment_id=new["person_id"], reason_code="other")
    _record(case, **new, replaces_id=linked.pk, reason="Person verified")
    assert len(_export(case, **new)) == 1


def test_scope_and_exact_link_across_tickets_and_dates(case):
    worker = _user("limited", "technical")
    TeamMembership.objects.create(team=case.ticket.team, user=worker)
    first = case.today - timedelta(days=3)
    _record(case, disclosed_on=first)
    _record(case, disclosed_on=first - timedelta(days=1), recipient="Outside")
    other = _attach(case, _ticket(case, "REQ-000102"))
    _record(case, **other, recipient="Second")
    hidden = _ticket(case, "REQ-000103", team=Team.objects.create(name="Other", slug="other"))
    _record(case, **_attach(case, hidden), recipient="Hidden")
    other_system = ExternalSystem.objects.create(key="second", name="Same key in other system")
    _record(case, **_attach(case, _ticket(case, "REQ-000104"), system=other_system))
    _record(case, **_attach(case, _ticket(case, "REQ-000105"), kind="donor"))
    assert [r[1] for r in _export(case, actor=worker, start=first)] == [
        DETAILS["recipient"],
        "Second",
    ]
    assert len(_export(case, start=first)) == 3
    assert not history(worker, hidden.pk).exists()
    assert not disclosure_log(worker).filter(pk=hidden.pk).exists()
    with pytest.raises(ServiceRequest.DoesNotExist):
        _export(case, actor=worker, ticket_id=hidden.pk)
    with pytest.raises(ValidationError):
        _export(case, start=case.today, end=first)


def test_wrong_target_stale_label_and_non_person_links_refused(case):
    old = _record(case)
    other = _attach(case, _ticket(case, "REQ-000102"))
    sample = _attach(case, case.ticket, kind="sample")
    for target in (sample, other | {"person_id": old.person_id}):
        with pytest.raises(ValidationError):
            _record(case, **target)
        with pytest.raises(ValidationError):
            _export(case, **target)
        with pytest.raises(DatabaseError), transaction.atomic():
            Disclosure.objects.create(
                ticket_id=target["ticket_id"],
                person_id=target["person_id"],
                actor=case.actor,
                disclosed_on=case.today,
                **DETAILS,
            )
    with pytest.raises(ValidationError):
        _record(case, **other, replaces_id=old.pk, reason="Other ticket")
    update_link(
        actor=case.actor,
        link_id=old.person.link_id,
        expected_revision=1,
        display_label="Replacement alias",
        reason_code="other",
    )
    with pytest.raises(ValidationError, match="person link changed"):
        _export(case, **other)
    with pytest.raises(ValidationError, match="person link changed"):
        _record(case, **other)


def test_content_rules_immutable_history_and_atomic_audit(case, monkeypatch):
    for bad in (
        {"disclosed_on": case.today + timedelta(days=1)},
        {"recipient": "  "},
        {"description": ""},
        {"purpose": " ", "request_reference": ""},
        {"address": "x" * 501},
    ):
        with pytest.raises(ValidationError):
            _record(case, **bad)
    row = _record(case, address="", purpose="", request_reference="Example letter")
    with pytest.raises(DatabaseError), transaction.atomic():
        Disclosure.objects.filter(pk=row.pk).update(address="Rewrite")
    with pytest.raises(DatabaseError), transaction.atomic():
        Disclosure.objects.filter(pk=row.pk).delete()

    def refuse(**kwargs):
        raise RuntimeError("Audit unavailable")

    monkeypatch.setattr(services, "record_event", refuse)
    with pytest.raises(RuntimeError):
        _record(case, replaces_id=row.pk, reason="Revise")
    with pytest.raises(RuntimeError):
        _export(case)
    assert Disclosure.objects.get() == row


def test_patient_grant_and_module_switch_rechecked_for_all_reads_and_writes(case, client):
    row = _record(case)
    routes = [reverse("privacy:disclosures"), _url("correct", row.pk)] + [
        _url(name, case.ticket.pk) for name in ("ticket", "add", "accounting")
    ]
    case.actor.user_permissions.clear()
    for actor in (case.admin, case.actor, _user("no-role", None)):
        with pytest.raises(PermissionDenied):
            history(actor, case.ticket.pk)
        with pytest.raises(PermissionDenied):
            _record(case, actor=actor)
        with pytest.raises(PermissionDenied):
            _export(case, actor=actor)
    client.force_login(case.admin)
    for route in routes:
        assert client.get(route).status_code == 403
        assert client.post(route, {}).status_code in {403, 405}
    modules.set_enabled(
        actor=case.admin, key="privacy", enabled=False, expected_revision=1, reason="Pause"
    )
    for route in routes:
        assert client.get(route).status_code == 404
    with pytest.raises(modules.ModuleOff):
        _export(case)
    assert Disclosure.objects.get() == row


def test_region_grants_apply_to_supervisors_too(case, regional_network):
    _record(case)
    for actor in (case.admin, case.actor, regional_network.admin):
        regions.add_grant(
            actor=case.admin,
            user_id=actor.pk,
            region_id=regional_network.regions["NORTH"].pk,
            reason="Northern work.",
        )
    regions.set_policy(actor=case.admin, is_enabled=True, expected_revision=1, reason="Ready")
    assert not disclosure_log(case.actor).exists()
    with pytest.raises(ServiceRequest.DoesNotExist):
        _export(case)
    with pytest.raises(ServiceRequest.DoesNotExist):
        _record(case)


def test_forms_csv_and_audit_keep_private_data_out_of_the_desk_and_keys_hidden(case, client):
    client.force_login(case.actor)
    before = RequestEntry.objects.count()
    add = _url("add", case.ticket.pk)
    ticket = _url("ticket", case.ticket.pk)
    export = _url("accounting", case.ticket.pk)
    data = (
        _post(case)
        | DETAILS
        | {"disclosed_on": case.today.isoformat(), "purpose": "", "address": ""}
    )
    failed = client.post(add, data)
    assert failed.status_code == 200 and "purpose" in failed.context["form"].errors
    assert DETAILS["recipient"] in failed.content.decode()
    data.update(request_reference="Letter A")
    assert client.post(add, data).url == ticket
    row = Disclosure.objects.get()
    correct = _url("correct", row.pk)
    data.update(recipient="=Test", description="Results, signed", reason="Private correction")
    assert client.post(correct, data).url == ticket
    log = reverse("privacy:disclosures")
    for url in (log, ticket, add, correct, export):
        page = client.get(url)
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert KEY not in page.content.decode()
    filtered = client.get(log, {"entries": "yes", "linked": "yes", "q": "101"})
    assert case.ticket.number in filtered.content.decode()
    assert "Private correction" in client.get(ticket).content.decode()
    assert RequestEntry.objects.count() == before
    response = client.post(
        export, _post(case) | {"start": data["disclosed_on"], "end": data["disclosed_on"]}
    )
    assert response.status_code == 200
    assert "attachment" in response["Content-Disposition"]
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    text = response.content.decode("utf-8-sig")
    header, result = csv.reader(io.StringIO(text))
    assert header[0] == "Date disclosed"
    assert result == [data["disclosed_on"], "'=Test", "", "Results, signed", "", "Letter A"]
    events = AuditEvent.objects.filter(action__startswith="privacy.")
    assert events.count() == 3
    event = events.get(action="privacy.accounting_exported")
    assert event.after == {"rows": 1}
    assert event.object_type == "links.linkattachment"
    assert event.object_id == str(row.person_id)
    for private in (KEY, row.person.link.display_label, "Private correction", case.ticket.number):
        assert private not in text
    for private in (KEY, row.person.link.display_label, "Letter A", "Private correction", "=Test"):
        assert private not in str(list(events.values()))


@pytest.mark.django_db(transaction=True)
def test_simultaneous_corrections_keep_one_current_entry(case):
    first = _record(case)
    ready = Barrier(2)

    def correct(recipient):
        try:
            ready.wait(timeout=15)
            return _record(case, replaces_id=first.pk, reason="Checked", recipient=recipient)
        except ValidationError as error:
            return error
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(correct, ["First office", "Second office"]))
    [winner] = [result for result in results if isinstance(result, Disclosure)]
    [refusal] = [result for result in results if isinstance(result, ValidationError)]
    assert "latest disclosure" in str(refusal)
    assert len(_export(case)) == 1
    assert Disclosure.objects.get(replacement=None) == winner
    assert AuditEvent.objects.filter(action="privacy.disclosure_corrected").count() == 1
