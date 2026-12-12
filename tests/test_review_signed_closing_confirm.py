"""Round-three regression checks for signed closings using synthetic records."""

import json
from copy import deepcopy
from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F
from django.template.loader import render_to_string
from django.utils import timezone

from accounts import deactivation
from accounts.models import User
from core import signoffs
from core.models import SignOff
from desk import services as desk_services
from desk.tests.test_kept_typing import browser_for
from nonconformance import capa_services, services, signing
from nonconformance.models import Capa, CapaStatus, Status
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests.test_signed_closing import fresh
from teams.models import TeamMembership
from tests import test_review_signed_closing_verify as earlier

pytestmark = pytest.mark.django_db

admin = earlier.admin
agent = earlier.agent
clinic = earlier.clinic
ctx = earlier.ctx
group = earlier.group
helper = earlier.helper
kind = earlier.kind
lead = earlier.lead
lead2 = earlier.lead2
lis = earlier.lis
make_user = earlier.make_user
module_on = earlier.module_on
no_role = earlier.no_role
plain_category = earlier.plain_category
plain_static_storage = earlier.plain_static_storage
plain_ticket = earlier.plain_ticket
portal = earlier.portal
quick_password_hasher = earlier.quick_password_hasher
tech = earlier.tech

CAPA_PEOPLE = (
    "owner",
    "action person",
    "done by",
    "verified by",
    "removed action person",
    "removed by",
    "checked by",
)
NC_PEOPLE = (
    "owner",
    "action person",
    "done by",
    "cancelled action person",
    "cancelled by",
    "checked by",
    "impact by",
    "client told by",
    "decided by",
)


def case_with_distinct_people(ctx, make_user, record_type):
    """Build both actions and all person-bearing facts through their production services."""
    people = {
        "owner": ctx.agent,
        "action person": ctx.tech,
        "done by": ctx.lead,
        "checked by": make_user("checker", "supervisor"),
    }
    if record_type == "capa":
        people.update(
            {
                "verified by": make_user("verifier", "supervisor"),
                "removed action person": ctx.helper,
                "removed by": make_user("remover", "supervisor"),
            }
        )
        plan.investigate(ctx)
        ctx.action = plan.add(ctx)
        extra = plan.add(ctx, description="Superseded check", owner=ctx.helper)
        capa_services.remove_action(
            actor=people["removed by"],
            capa=plan.cur(ctx),
            expected_revision=plan.rev(ctx),
            action=extra,
            reason="Duplicate check.",
        )
        plan.submit(ctx)
        plan.approve(ctx)
        plan.finish(ctx, actor=people["done by"])
        plan.verify(ctx, actor=people["verified by"])
        plan.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
        return plan.check(ctx, actor=people["checked by"]), people

    people.update(
        {
            "cancelled action person": ctx.helper,
            "cancelled by": make_user("canceller", "supervisor"),
            "impact by": make_user("assessor", "supervisor"),
            "client told by": make_user("caller", "technical"),
            "decided by": make_user("decider", "supervisor"),
        }
    )
    nc = plan.make_nc(ctx)
    for description, assignee, finisher, done in (
        ("Completed check", "action person", "done by", True),
        ("Superseded check", "cancelled action person", "cancelled by", False),
    ):
        nc = fresh(nc)
        action = services.add_action(
            reason="Address the cause found in the review.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            description=description,
            assignee=people[assignee],
            due_on=timezone.localdate() + timedelta(days=2),
        )
        nc = fresh(nc)
        services.finish_action(
            actor=people[finisher],
            nc=nc,
            expected_revision=nc.revision,
            action=action,
            done=done,
            note="Reviewed by shift staff.",
        )
    nc = fresh(nc)
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
    )
    nc = services.record_impact(
        reason="Document the results review.",
        actor=people["impact by"],
        nc=nc,
        expected_revision=nc.revision,
        impact="affected",
        impact_assessment="Reviewed affected orders.",
        client_notice="told",
        client_told_on=timezone.localdate(),
        client_told_how="Telephone",
        client_told_by=people["client told by"],
    )
    nc = services.record_effectiveness(
        actor=people["checked by"],
        nc=nc,
        expected_revision=nc.revision,
        result="effective",
        note="Checked the new process.",
    )
    capa_services.record_no_capa(
        actor=people["decided by"],
        nc=nc,
        expected_revision=nc.revision,
        note="Local correction complete.",
    )
    return fresh(nc), people


def people_in_document(facts):
    first, second = facts["actions"]
    if "capa" in facts:
        return {
            "owner": facts["capa"]["owner"],
            "action person": first["person"],
            "done by": first["done"]["by"],
            "verified by": first["verified"]["by"],
            "removed action person": second["person"],
            "removed by": second["removed"]["by"],
            "checked by": facts["effectiveness"]["by"],
        }
    return {
        "owner": facts["nonconformance"]["owner"],
        "action person": first["person"],
        "done by": first["finished"]["by"],
        "cancelled action person": second["person"],
        "cancelled by": second["finished"]["by"],
        "checked by": facts["effectiveness"]["by"],
        "impact by": facts["impact"]["by"],
        "client told by": facts["impact"]["client_told_by"],
        "decided by": facts["capa_decision"]["by"],
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("phase", ["before hold", "under hold"])
@pytest.mark.parametrize(
    "record_type,role",
    [("capa", role) for role in CAPA_PEOPLE] + [("nc", role) for role in NC_PEOPLE],
)
def test_each_named_person_at_the_two_readings(ctx, make_user, record_type, role, phase):
    record, people = case_with_distinct_people(ctx, make_user, record_type)
    close, shown = earlier.closing_operation(record, ctx.lead2)
    assert people_in_document(shown) == {
        key: signing.person(person) for key, person in people.items()
    }
    assert signing.named_people(shown) == sorted(person.pk for person in people.values())
    account = people[role]
    committed = []

    def rename():
        person = fresh(account)
        person.first_name = "New shift name"
        person.save()
        transaction.on_commit(lambda: committed.append(timezone.now()))

    if phase == "before hold":
        # The count is the last query in the first complete set of facts.
        table = record.closings.model._meta.db_table
        result, _ = earlier.overlap_at_statement(close, rename, table, "COUNT(")
        assert committed and fresh(account).first_name == "New shift name"
        if not isinstance(result, ValidationError):
            [row] = record.closings.all()
            stored = SignOff.objects.get(pk=row.sign_off_id)
            actual = people_in_document(signoffs.signed(stored)["record"])[role]
            assert (
                actual == {"id": account.pk, "name": "New shift name"}
                or stored.signed_at <= committed[0]
            ), (
                f"{role}: rename committed at {committed[0]}, "
                f"{actual['name']!r} signed at {stored.signed_at}"
            )
        assert isinstance(result, ValidationError), f"The closing accepted the old name for {role}."
        assert result.messages == [signing.SIGNED_CHANGED] and not record.closings.exists()
        retry, shown = earlier.closing_operation(record, ctx.lead2)
        assert people_in_document(shown)[role]["name"] == "New shift name"
        retry()
    else:

        def close_while_held():
            result = close()
            assert not committed, "Rename committed while the closing still held the people."
            return result

        result, _ = earlier.overlap_at_statement(
            close_while_held, rename, User._meta.db_table, "ORDER BY ID FOR SHARE"
        )
        assert isinstance(result, type(record))
        assert result.closed_at <= committed[0]
    earlier.verify_signed(record, shown)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("phase", ["before hold", "under hold"])
def test_signer_name_only_save_and_the_signed_identity(lis, kind, phase):
    close, _ = earlier.closing_operation(kind.record(), kind.closer)
    assert kind.closer.pk not in signing.named_people(kind.facts())
    displayed_name = signoffs.name_of(kind.closer)
    committed = []

    def rename():
        signer = fresh(kind.closer)
        signer.first_name = "Revised signer"
        signer.save(update_fields=["first_name"])
        transaction.on_commit(lambda: committed.append(timezone.now()))

    table, clause = (
        (kind.closing_model._meta.db_table, "COUNT(")
        if phase == "before hold"
        else (User._meta.db_table, "ORDER BY ID FOR SHARE")
    )
    result, _ = earlier.overlap_at_statement(close, rename, table, clause)
    if isinstance(result, ValidationError):
        assert result.messages == [signing.SIGNED_CHANGED] and not kind.closings()
    else:
        [stored] = kind.closing_sign_offs()
        assert stored.signer_name == displayed_name
        assert stored.signed_at <= committed[0], (
            f"{stored.signer_name!r} signed at {stored.signed_at}, rename committed {committed[0]}"
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["deactivate", "remove role"])
@pytest.mark.parametrize("who", ["named participant", "signer"])
@pytest.mark.parametrize("first", ["access change", "closing"])
def test_access_changes_and_the_closing(lis, kind, make_user, change, who, first):
    close, shown = earlier.closing_operation(kind.record(), kind.closer)
    person = kind.closer if who == "signer" else kind.w.tech
    if change == "deactivate":
        console_owner = make_user("console-owner", is_staff=True, is_superuser=True)
        drawn = deactivation.fingerprint(deactivation.holdings(person.pk))
        change_access = partial(
            deactivation.deactivate,
            actor=console_owner,
            account_id=person.pk,
            reason="The shift has ended.",
            drawn=drawn,
        )
    else:

        def change_access():
            fresh(person).groups.clear()

    def try_closing():
        try:
            return close()
        except PermissionDenied as exc:
            return exc

    if first == "closing":
        result, _ = earlier.overlap_at_statement(
            try_closing, change_access, User._meta.db_table, "ORDER BY ID FOR SHARE"
        )
    else:

        def committed_next():
            change_access()
            # Mark a point after the real mutation while its transaction is still open.
            return (
                User.objects.annotate(access_change_complete=F("pk"))
                .values_list("access_change_complete", flat=True)
                .get(pk=person.pk)
            )

        _, result = earlier.overlap_at_statement(
            committed_next, try_closing, User._meta.db_table, 'AS "ACCESS_CHANGE_COMPLETE"'
        )
    if change == "deactivate":
        assert not fresh(person).is_active
    else:
        assert not fresh(person).groups.exists()
    if first == "access change" and who == "signer":
        assert isinstance(result, PermissionDenied) and not kind.closings()
    else:
        assert isinstance(result, type(kind.record()))
        earlier.verify_signed(kind.record(), shown)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["closing", "other work"])
@pytest.mark.parametrize(
    "work",
    [
        "sign-in",
        "account page",
        "console owner steps down",
        "ticket assignment",
        "NC owner",
        "NC action",
        "NC impact",
        "CAPA owner",
        "CAPA action",
        "open CAPA from NC",
    ],
)
def test_named_account_holds_and_other_work(lis, kind, make_user, plain_ticket, first, work):
    from django.test import Client

    from accounts.tests.test_deactivation import change_url
    from nonconformance.tests.conftest import PASSWORD
    from tests.test_review_deactivation import account_data

    ctx = kind.w
    person = ctx.tech
    close, shown = earlier.closing_operation(kind.record(), kind.closer)
    assert person.pk in signing.named_people(shown)
    if work in {"account page", "console owner steps down"}:
        console_owner = make_user("owner-of-console", is_staff=True, is_superuser=True)
        http = browser_for(console_owner)
        # An email-address correction changes no signed name.
        changes = {"email": "revised@example.invalid"}
        if work == "console owner steps down":
            for owner in (person, kind.owner):
                owner.is_superuser = owner.is_staff = True
                owner.save(update_fields=["is_superuser", "is_staff"])
            changes["is_superuser"] = ""
        data = account_data(http, person, **changes)

        def other():
            response = http.post(change_url(person), data)
            assert response.status_code == 302, response.context["adminform"].form.errors
            assert fresh(person).email == "revised@example.invalid"
            if work == "console owner steps down":
                assert not fresh(person).is_superuser
    elif work == "sign-in":

        def other():
            assert Client().login(username=person.username, password=PASSWORD)
            assert fresh(person).last_login
    elif work == "ticket assignment":
        plain_ticket = fresh(plain_ticket)
        TeamMembership.objects.get_or_create(team=plain_ticket.team, user=person)
        other = partial(
            desk_services.assign,
            actor=ctx.lead,
            request=plain_ticket,
            expected_revision=plain_ticket.revision,
            team=plain_ticket.team,
            assignee=person,
        )
    elif work.startswith("NC ") or work == "open CAPA from NC":
        other_nc = plan.make_nc(ctx)
        args = {"actor": ctx.lead, "nc": other_nc, "expected_revision": other_nc.revision}
        if work == "NC owner":
            other = partial(
                services.set_owner, reason="Assign someone to investigate.", **args, owner=person
            )
        elif work == "NC action":
            other = partial(
                services.add_action,
                reason="Address the cause found in the review.",
                **args,
                description="Independent check",
                assignee=person,
                due_on=timezone.localdate(),
            )
        elif work == "NC impact":
            other = partial(
                services.record_impact,
                reason="Document the results review.",
                **args,
                impact="affected",
                impact_assessment="Reviewed the results.",
                client_notice="told",
                client_told_on=timezone.localdate(),
                client_told_how="Telephone",
                client_told_by=person,
            )
        else:
            other = partial(
                capa_services.open_from_nonconformance,
                reason="Follow-up is needed to prevent recurrence.",
                **args,
                title="New plan",
                problem="Review a separate event.",
                owner=person,
            )
    else:
        other_capa = capa_services.raise_capa(
            actor=ctx.lead,
            title="Independent plan",
            problem="Separate event.",
            origin="trend",
            owner=ctx.agent,
        )
        args = {"actor": ctx.lead, "capa": other_capa, "expected_revision": other_capa.revision}
        if work == "CAPA owner":
            other = partial(
                capa_services.set_owner,
                reason="Assign someone to investigate.",
                **args,
                owner=person,
            )
        else:
            other = partial(
                capa_services.add_action,
                reason="Address the cause found in the review.",
                **args,
                owner=person,
                kind="corrective",
                description="Review the log.",
                due_on=timezone.localdate(),
                done_when="Log reviewed.",
            )
    if first == "closing":
        signed, edited = earlier.overlap_at_statement(
            close, other, User._meta.db_table, "ORDER BY ID FOR SHARE"
        )
    else:
        edited, signed = earlier.overlap_at_statement(
            other, close, User._meta.db_table, "FOR NO KEY UPDATE"
        )
    assert not isinstance(edited, ValidationError)
    assert isinstance(signed, type(kind.record()))
    earlier.verify_signed(kind.record(), shown)


def detached_record(kind, stored, record):
    """Change only the in-memory copy used by the reader and recompute its checksum."""
    envelope = signoffs.signed(stored)
    envelope["record"] = record
    stored.content = json.dumps(envelope)
    stored.checksum = signoffs.checksum_of(stored.content)
    assert signoffs.intact(stored)
    [row] = kind.closings()
    return signing.closing_holds(row, stored, kind.record_type, kind.pk, kind.facts_key)


def test_every_required_section_and_list_item_kind(kind):
    kind.close()
    [stored] = kind.closing_sign_offs()
    record = signoffs.signed(stored)["record"]
    assert detached_record(kind, stored, record)
    for field, original in record.items():
        missing = deepcopy(record)
        del missing[field]
        assert not detached_record(kind, stored, missing), field
        malformed = deepcopy(record)
        malformed[field] = {} if isinstance(original, list) else []
        assert not detached_record(kind, stored, malformed), field
        if isinstance(original, list):
            malformed[field] = [None]
            assert not detached_record(kind, stored, malformed), field
    if kind.key == "nc":
        for inner in ({}, {"capas": {}}, {"capas": ["text"]}):
            assert not detached_record(kind, stored, {**record, "capa_decision": inner})


@pytest.mark.parametrize("missing", ["effectiveness result", "action description"])
def test_incomplete_parts_of_a_saved_closing_are_reported_as_a_mismatch(kind, missing):
    kind.close()
    [stored] = kind.closing_sign_offs()
    record = signoffs.signed(stored)["record"]
    partial_name = f"nonconformance/includes/{kind.key}_closing_facts.html"
    if missing == "effectiveness result":
        assert record["effectiveness"].pop("result")
        rendered = render_to_string(partial_name, {"facts": record, "level": 4})
        assert "Not recorded" in rendered.split("Effectiveness check</h4>")[1].split("</dl>")[0]
    else:
        assert record["actions"][0].pop("description")
    assert not detached_record(kind, stored, record)


def test_file_size_needs_to_be_readable_before_a_saved_disclosure_is_offered(
    ctx, plain_ticket, tmp_path, settings
):
    from nonconformance.tests import test_files as files

    settings.MEDIA_ROOT = tmp_path
    case = earlier.previous.NcKind(ctx, plain_ticket)
    [item] = files.add(ctx.lead, case.record(), files=[files.log_file()])
    case.close()
    [stored] = case.closing_sign_offs()
    record = signoffs.signed(stored)["record"]
    assert record["files"][0]["size"] == item.size
    record["files"][0]["size"] = "unknown"
    if detached_record(case, stored, record):
        # Exercise only the saved-disclosure partial, with the detached archive in memory.
        render_to_string(
            "nonconformance/includes/nc_closing_facts.html", {"facts": record, "level": 4}
        )
        pytest.fail("An unreadable file size was presented as part of an intact signed closing.")


@pytest.mark.parametrize("record_type", ["nc", "capa"])
def test_saved_closing_with_empty_collections(ctx, record_type):
    if record_type == "nc":
        record = plan.ready_nc(ctx)
        capa_services.record_no_capa(
            actor=ctx.agent,
            nc=record,
            expected_revision=record.revision,
            note="Correction complete.",
        )
        record = fresh(record)
        model_key = "nonconformance"
        record_key = services.SIGNED_RECORD
    else:
        # A minimal existing CAPA already at Effectiveness check. New plan approval
        # requires an action. Exercise the closing writer and reader on this older-style state.
        Capa.objects.filter(pk=ctx.capa.pk).update(status=CapaStatus.EFFECTIVENESS_CHECK)
        record = plan.check(ctx)
        model_key = "capa"
        record_key = capa_services.SIGNED_RECORD
    close, shown = earlier.closing_operation(record, ctx.lead2)
    assert shown["actions"] == []
    if record_type == "nc":
        assert (
            shown["files"]
            == shown["related"]
            == shown["records"]
            == shown["capa_decision"]["capas"]
            == []
        )
    else:
        assert shown["nonconformances"] == []
    close()
    [archived] = signing.closings(record.closings.all(), record_key, record.pk, model_key)
    assert archived.intact and archived.signed["actions"] == []
    earlier.verify_signed(record, shown)


@pytest.mark.parametrize("field", ["record_id", "signer id"])
def test_integer_id_checker_on_other_json_types(kind, field):
    kind.close()
    [stored] = kind.closing_sign_offs()
    envelope = signoffs.signed(stored)
    fields, key = (envelope, "record_id") if field == "record_id" else (envelope["signer"], "id")
    number = fields[key]
    for value in (float(number), str(number), False, None, [], {}):
        fields[key] = value
        stored.content = json.dumps(envelope)
        stored.checksum = signoffs.checksum_of(stored.content)
        assert not signoffs.intact(stored)
    fields[key] = number
    stored.content = json.dumps(envelope)
    stored.checksum = signoffs.checksum_of(stored.content)
    assert signoffs.intact(stored)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("first", ["closing", "assignment"])
def test_record_reassignment_and_a_closing_naming_the_new_owner(lis, kind, first):
    record = kind.record()
    close, displayed = earlier.closing_operation(record, kind.closer)
    recipient = kind.w.tech
    assert recipient.pk in signing.named_people(displayed)
    service = capa_services if isinstance(record, Capa) else services
    subject = "capa" if isinstance(record, Capa) else "nc"
    assign = partial(
        service.set_owner,
        actor=kind.other,
        **{subject: record},
        expected_revision=record.revision,
        owner=recipient,
        reason="Move this review to the action owner.",
    )
    if first == "closing":
        result, changed = earlier.overlap_at_statement(
            close, assign, User._meta.db_table, "ORDER BY ID FOR SHARE"
        )
        assert changed.messages == [kind.stale]
        assert isinstance(result, type(record))
        earlier.verify_signed(record, displayed)
    else:
        changed, result = earlier.overlap_at_statement(
            assign, close, User._meta.db_table, "FOR NO KEY UPDATE"
        )
        assert changed.owner_id == recipient.pk and result.messages == [kind.stale]
        assert not kind.closings()
        retry, current = earlier.closing_operation(record, kind.closer)
        retry()
        assert current[kind.facts_key]["owner"] == signing.person(recipient)
        earlier.verify_signed(record, current)


quality_team = earlier.quality_team
restricted_category = earlier.restricted_category


def test_restricted_ticket_positive_control_detects_a_missing_authorized_link(
    ctx, restricted_category, monkeypatch
):
    from django.urls import reverse

    from nonconformance import selectors
    from nonconformance.models import NonconformanceClosing

    # Model only the ordinary display regression that the positive control is meant
    # to catch. Keep the ticket, its authorization and the signing pages genuine.
    normal = selectors.linked_tickets
    monkeypatch.setattr(
        selectors, "linked_tickets", lambda *args, **kwargs: normal(*args, **kwargs).none()
    )
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE desk_servicerequest ALTER COLUMN id RESTART WITH 123")
    try:
        earlier.previous.test_restricted_ticket_fields_and_person_link_are_absent_from_nc_closing(
            ctx, restricted_category
        )
    except AssertionError:
        # A properly scoped positive control stops before signing.
        assert not NonconformanceClosing.objects.exists()
        return
    row = NonconformanceClosing.objects.get()
    detail = browser_for(ctx.lead).get(
        reverse("nonconformance:detail", args=[row.nonconformance_id])
    )
    assert detail.status_code == 200 and "REQ-000123" not in earlier.previous.page_of(detail)
    assert "REQ-000123" in detail.content.decode()
    pytest.fail(
        "The positive control passed even though the supervisor's record showed no ticket link."
    )


@pytest.mark.django_db(transaction=True)
def test_signing_session_and_a_second_sign_in_from_the_same_browser(lis, kind):
    from copy import copy

    from django.test import Client

    from accounts.models import AccountSession
    from accounts.sessions import SESSION_KEY, Ending
    from nonconformance.tests.conftest import PASSWORD

    first_tab = browser_for(kind.closer)
    prior_session = first_tab.session[SESSION_KEY]
    second_tab = Client()
    second_tab.cookies = copy(first_tab.cookies)
    drawn = first_tab.get(kind.url())
    submitted = earlier.previous.signing_data(drawn)
    facts = kind.facts()
    response, entered = earlier.overlap_at_statement(
        partial(first_tab.post, kind.url(), submitted),
        partial(second_tab.login, username=kind.closer.username, password=PASSWORD),
        User._meta.db_table,
        "ORDER BY ID FOR SHARE",
    )
    assert response.status_code == 302 and response.url == kind.detail_url() and entered
    [stored] = kind.closing_sign_offs()
    facts["closing"]["note"] = submitted["note"]
    assert signoffs.signed(stored)["record"] == facts
    ended = AccountSession.objects.get(pk=prior_session)
    assert ended.ending == Ending.SIGNED_IN_AGAIN and ended.ended_at >= stored.signed_at
    assert AccountSession.objects.get(pk=second_tab.session[SESSION_KEY]).ended_at is None
