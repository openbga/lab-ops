"""Round-four signed-closing regression checks on synthetic laboratory records."""

import json
from copy import deepcopy
from datetime import timedelta

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core import signoffs
from core.models import AuditEvent, SignOff
from desk.tests.test_kept_typing import browser_for
from nonconformance import capa_services, services, signing
from nonconformance.models import Capa, CapaStatus, Nonconformance, Status
from nonconformance.tests import test_capa_services as plan
from nonconformance.tests import test_capa_verification as extensions
from nonconformance.tests import test_files as files
from nonconformance.tests import test_links as links
from nonconformance.tests.test_signed_closing import fresh, page_of
from tests import test_review_signed_closing as first
from tests import test_review_signed_closing_confirm as third
from tests import test_review_signed_closing_verify as second

pytestmark = pytest.mark.django_db

admin = third.admin
agent = third.agent
clinic = third.clinic
ctx = third.ctx
group = third.group
helper = third.helper
kind = third.kind
lead = third.lead
lead2 = third.lead2
lis = third.lis
make_user = third.make_user
module_on = third.module_on
no_role = third.no_role
plain_category = third.plain_category
plain_static_storage = third.plain_static_storage
plain_ticket = third.plain_ticket
portal = third.portal
quick_password_hasher = third.quick_password_hasher
tech = third.tech


def populated_capa(ctx):
    plan.save_lists(ctx, "High", "5 Whys")
    plan.investigate(
        ctx,
        risk_level="High",
        risk_reasoning="Repeated across shifts.",
        extent="Both shifts.",
        root_cause_method="5 Whys",
    )
    active = plan.add(ctx, description="Repeat the shift comparison.")
    removed = plan.add(ctx, description="Duplicate comparison.")
    ordinary = plan.add(ctx, description="Check the retained log.")
    plan.submit(ctx)
    plan.approve(ctx)
    ctx.action = removed
    grant = extensions.ask(ctx)
    extensions.decide(ctx, grant)
    capa_services.remove_action(
        actor=ctx.agent,
        capa=plan.cur(ctx),
        expected_revision=plan.rev(ctx),
        action=removed,
        reason="Already in the first action.",
    )
    plan.submit(ctx)
    plan.approve(ctx)
    ctx.action = active
    first_due = fresh(active).due_on
    for _ in range(2):
        extension = extensions.ask(ctx)
        extensions.decide(ctx, extension)
    waiting = extensions.ask(ctx)
    plan.finish(ctx)
    assert fresh(waiting).state == "lapsed"
    plan.verify(ctx, result="not_verified", note="Repeat after the shift change.")
    plan.finish(ctx, note="Repeated after shift change.")
    plan.verify(ctx, note="The two results agree.")
    plan.finish(ctx, action=ordinary)
    plan.verify(ctx, action=ordinary, note="Checked the retained log.")
    plan.link_nc(ctx)
    plan.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    record = plan.check(ctx)
    facts = capa_services.closing_facts(record)
    by_id = {item["id"]: item for item in facts["actions"]}
    assert by_id[active.pk]["extended"] == {"times": 2, "first_due_on": first_due.isoformat()}
    assert by_id[active.pk]["verified"]["note"] == "The two results agree."
    assert by_id[active.pk]["done"]["note"] == "Repeated after shift change."
    assert by_id[removed.pk]["removed"]["reason"] and by_id[removed.pk]["extended"]["times"] == 1
    assert (
        by_id[ordinary.pk]["extended"] is None
        and by_id[ordinary.pk]["verified"]["note"] == "Checked the retained log."
    )
    assert facts["nonconformances"] and facts["capa"]["risk_level"] == "High"
    return record


def initialized_nc(ctx, scenario):
    complete = scenario == "told and linked"
    if complete:
        earlier = plan.make_nc(ctx)
    nc = plan.make_nc(ctx)
    if complete:
        nc = services.update_details(
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            title=nc.title,
            description=nc.description,
            source=nc.source,
            severity=nc.severity,
            area="Receiving",
            reason="Identify the affected section.",
        )
        nc = services.record_investigation(
            reason="Record the findings of the review.",
            actor=ctx.agent,
            nc=nc,
            expected_revision=nc.revision,
            containment="Checked other benches.",
            root_cause="Outdated record.",
            similar_cases="Reviewed both shifts.",
        )
        for done in (True, False):
            nc = fresh(nc)
            action = services.add_action(
                reason="Address the cause found in the review.",
                actor=ctx.agent,
                nc=nc,
                expected_revision=nc.revision,
                description="Cross-check the log." if done else "Second copy of the check.",
                assignee=ctx.tech,
                due_on=timezone.localdate() + timedelta(days=1),
            )
            nc = fresh(nc)
            services.finish_action(
                actor=ctx.agent,
                nc=nc,
                expected_revision=nc.revision,
                action=action,
                done=done,
                note="Recorded by the shift lead.",
            )
        links.relate(ctx.lead, nc, earlier, "recurrence_of")
        links.relate(ctx.lead, nc, plan.make_nc(ctx), "recurred_in")
        links.relate(ctx.lead, nc, plan.make_nc(ctx))
        links.link(ctx.lead, nc, display_label="Synthetic order review")
        links.link(ctx.lead, nc, identifier="ORD-SYN-0098")
        [live, withdrawn] = files.add(
            ctx.lead, nc, files=[files.log_file("live.txt"), files.log_file("withdrawn.txt")]
        )
        files.withdraw(ctx.lead, withdrawn)
        plan.link_nc(ctx, nc)
        nc = fresh(nc)
        capa_services.open_from_nonconformance(
            reason="Follow-up is needed to prevent recurrence.",
            actor=ctx.lead,
            nc=nc,
            expected_revision=nc.revision,
            title="Second plan",
            problem="Review the other shift.",
            owner=ctx.agent,
        )
    else:
        plan.no_capa(ctx, nc)
    nc = fresh(nc)
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
    )
    impact, notice = {
        "told and linked": ("affected", "told"),
        "notice not needed": ("affected", "not_needed"),
        "no results affected": ("none", ""),
        "no review text": ("not_applicable", ""),
    }[scenario]
    nc = services.record_impact(
        reason="Document the results review.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        impact=impact,
        client_notice=notice,
        impact_assessment="Compared both reports.",
        client_told_on=timezone.localdate() if complete else None,
        client_told_by=ctx.helper if complete else None,
        client_told_how="Telephone" if complete else "",
    )
    if scenario == "no review text":
        # record_impact requires review text now. Closing can encounter an existing blank value.
        Nonconformance.objects.filter(pk=nc.pk).update(impact_assessment="")
        nc = fresh(nc)
    nc = services.record_effectiveness(
        actor=ctx.lead,
        nc=nc,
        expected_revision=nc.revision,
        result="effective" if complete else "no_action_needed",
        note="Checked the shift log.",
    )
    facts = services.closing_facts(nc)
    assert bool(facts["impact"]["reviewed"]) == (scenario != "no review text")
    assert bool(facts["impact"]["client_told_by"]) == complete
    if complete:
        assert {item["id"]: item["withdrawn"] for item in facts["files"]} == {
            live.pk: False,
            withdrawn.pk: True,
        }
        assert len(facts["capa_decision"]["capas"]) == 2 and len(facts["records"]) == 2
        assert {item["how"] for item in facts["related"]} == set(services.RELATION_WORDS.values())
        assert {item["status"] for item in facts["actions"]} == {"Done", "Cancelled"}
    else:
        assert (
            facts["actions"]
            == facts["files"]
            == facts["records"]
            == facts["related"]
            == facts["capa_decision"]["capas"]
            == []
        )
        assert facts["capa_decision"]["note"]
    return nc


def closing_routes(record):
    if isinstance(record, Capa):
        return capa_services, "capa", "nonconformance:capa-close", "nonconformance:capa-detail"
    return services, "nc", "nonconformance:close", "nonconformance:detail"


@pytest.mark.parametrize("entry", ["service", "page"])
@pytest.mark.parametrize(
    "scenario",
    [
        "populated CAPA",
        "empty CAPA",
        "told and linked",
        "notice not needed",
        "no results affected",
        "no review text",
    ],
)
def test_genuine_closings_survive_both_signings_and_reopening(
    ctx, lis, settings, tmp_path, entry, scenario
):
    settings.MEDIA_ROOT = tmp_path
    if scenario == "populated CAPA":
        record = populated_capa(ctx)
    elif scenario == "empty CAPA":
        # Existing CAPA at Effectiveness check. Submitting a new plan requires an action.
        Capa.objects.filter(pk=ctx.capa.pk).update(status=CapaStatus.EFFECTIVENESS_CHECK)
        record = plan.check(ctx)
        facts = capa_services.closing_facts(record)
        assert facts["actions"] == facts["nonconformances"] == []
    else:
        record = initialized_nc(ctx, scenario)
    service, key, close_route, detail_route = closing_routes(record)
    address = reverse(close_route, args=[record.pk])
    http = browser_for(ctx.lead2)
    reader = browser_for(ctx.helper)
    expected = {}
    signatures = {}
    for number in (1, 2):
        record = fresh(record)
        shown = service.closing_facts(record)
        assert shown["closing"] == {"number": number}
        note = f"Checked the shift log for closing {number}."
        if entry == "page":
            preview = http.get(address)
            assert preview.status_code == 200 and preview.context["facts"] == shown
            data = {**first.signing_data(preview), "note": note}
            reply = http.post(address, data)
            assert reply.status_code == 302 and reply.url == reverse(detail_route, args=[record.pk])
        else:
            service.close(
                actor=ctx.lead2,
                **{key: record},
                expected_revision=record.revision,
                note=note,
                shown_digest=signing.facts_digest(shown, ctx.lead2),
                password_hash=ctx.lead2.password,
            )
        expected[number] = {**shown, "closing": {"number": number, "note": note}}
        detail = reader.get(reverse(detail_route, args=[record.pk]))
        assert detail.status_code == 200
        closings = detail.context["closings"]
        assert [item.number for item in closings] == list(range(number, 0, -1))
        for item in closings:
            assert item.intact and item.signed == expected[item.number]
            assert signoffs.signed(item.sign_off)["record"] == item.signed
            if item.number in signatures:
                assert signatures[item.number] == (item.sign_off_id, item.sign_off.checksum)
            signatures[item.number] = (item.sign_off_id, item.sign_off.checksum)
            archived = (
                page_of(detail)
                .split(f'aria-labelledby="closing-{item.number}"', 1)[1]
                .split("</section>", 1)[0]
            )
            assert "What was signed" in archived and item.signed["closing"]["note"] in archived
            assert item.sign_off.checksum in archived and "Does not match" not in archived
        if number == 1:
            record = fresh(record)
            record = service.reopen(
                actor=ctx.lead,
                **{key: record},
                expected_revision=record.revision,
                reason="Review the next shift.",
            )
            assert reader.get(reverse(detail_route, args=[record.pk])).context["closings"][0].intact
            if key == "capa":
                if record.status == CapaStatus.INVESTIGATING:
                    plan.to_effectiveness(ctx)
                else:
                    plan.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
                plan.check(ctx, note="Second shift checked.")
            else:
                if record.status != Status.VERIFICATION:
                    record = services.change_status(
                        reason="Move to the next stage of the investigation.",
                        actor=ctx.agent,
                        nc=record,
                        expected_revision=record.revision,
                        status=Status.VERIFICATION,
                    )
                services.record_effectiveness(
                    actor=ctx.lead,
                    nc=record,
                    expected_revision=record.revision,
                    result="no_action_needed" if scenario == "told and linked" else "effective",
                    note="Second shift checked.",
                )


def detached_holds(record, row, stored, facts):
    service, key, _, _ = closing_routes(record)
    payload = signoffs.signed(stored)
    payload["record"] = facts
    stored.content = json.dumps(payload)
    stored.checksum = signoffs.checksum_of(stored.content)
    assert signoffs.intact(stored)
    return signing.closing_holds(
        row, stored, service.SIGNED_RECORD, record.pk, "nonconformance" if key == "nc" else key
    )


def paths_in(value, prefix=()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield prefix + (key,), child
            yield from paths_in(child, prefix + (key,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from paths_in(child, prefix + (index,))


def parent_at(value, path):
    for key in path[:-1]:
        value = value[key]
    return value


@pytest.mark.parametrize("record_type", ["capa", "nc"])
def test_every_written_key_and_json_kind_in_a_populated_closing(
    ctx, lis, tmp_path, settings, record_type
):
    settings.MEDIA_ROOT = tmp_path
    record = (
        populated_capa(ctx) if record_type == "capa" else initialized_nc(ctx, "told and linked")
    )
    close, _ = second.closing_operation(record, ctx.lead2)
    close()
    row = record.closings.get()
    stored = SignOff.objects.get(pk=row.sign_off_id)
    facts = signoffs.signed(stored)["record"]
    assert detached_holds(record, row, stored, facts)
    # Both v1 and v2 closings predate performing-laboratory labels. The whole
    # snapshot can be absent on an older receipt, but never one of its fields.
    location = ("capa" if record_type == "capa" else "nonconformance", "laboratory")
    assert parent_at(facts, location)["laboratory"]["label"]
    for path, value in paths_in(facts):
        changed = deepcopy(facts)
        parent = parent_at(changed, path)
        del parent[path[-1]]
        assert detached_holds(record, row, stored, changed) is (path == location), ("absent", path)
        for bad in {
            bool: [1],
            int: [True, -1, 1.0],
            str: [False],
            list: [{}],
            dict: [[]],
            type(None): [False],
        }[type(value)]:
            parent[path[-1]] = bad
            assert not detached_holds(record, row, stored, changed), ("wrong kind", path)
    for path in (
        ("closing", "note"),
        ("effectiveness", "result"),
        ("actions", 0, "description"),
        ("capa" if record_type == "capa" else "nonconformance", "title"),
        ("capa" if record_type == "capa" else "nonconformance", "number"),
    ):
        changed = deepcopy(facts)
        parent_at(changed, path)[path[-1]] = " \t\u2003"
        assert not detached_holds(record, row, stored, changed), path


@pytest.mark.parametrize("lost", ["owner", "completion"])
def test_required_owner_and_completed_action_remain_attributable_in_history(kind, lost):
    kind.close()
    [row] = kind.closings()
    stored = SignOff.objects.get(pk=row.sign_off_id)
    facts = signoffs.signed(stored)["record"]
    template = f"nonconformance/includes/{kind.key}_closing_facts.html"
    original = render_to_string(template, {"facts": facts, "level": 4})
    if lost == "owner":
        assert facts[kind.facts_key]["owner"]["id"] == kind.owner.pk
        facts[kind.facts_key]["owner"] = None
    else:
        [action] = facts["actions"]
        if kind.key == "capa":
            assert action["verified"]["by"] and action["done"]["by"]
            action["verified"] = None
        else:
            assert action["status"] == "Done" and action["finished"]["by"]
            action["finished"] = None
    displayed = render_to_string(template, {"facts": facts, "level": 4})
    if lost == "owner":
        assert "Nobody" in displayed and "Nobody" not in original
    else:
        marker = "Verified <time" if kind.key == "capa" else "Done <time"
        assert marker in original and marker not in displayed
    assert not detached_holds(kind.record(), row, stored, facts)


def test_repeated_person_is_also_the_signer_under_one_hold(ctx):
    record = plan.ready_nc(ctx)
    plan.no_capa(ctx, record, actor=ctx.lead)
    nc = fresh(record)
    nc = services.record_effectiveness(
        actor=ctx.lead,
        nc=nc,
        expected_revision=nc.revision,
        result="effective",
        note="An independent review is complete.",
    )
    close, shown = second.closing_operation(nc, ctx.lead)
    assert shown["effectiveness"]["by"] == shown["capa_decision"]["by"] == signing.person(ctx.lead)
    close()
    second.verify_signed(nc, shown)
    doc = signoffs.signed(SignOff.objects.get(pk=record.closings.get().sign_off_id))
    assert (
        doc["signer"]["id"] == ctx.lead.pk
        and doc["signer"]["name"] == shown["effectiveness"]["by"]["name"]
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("when", ["before the people hold", "during the people hold"])
def test_password_hash_is_checked_on_the_held_reading(lis, kind, when):
    from django.core.exceptions import ValidationError
    from django.db import transaction

    from accounts.models import User
    from tests.test_session_limits import NEW_PASSWORD

    close, shown = second.closing_operation(kind.record(), kind.closer)
    committed = []

    def update():
        signer = fresh(kind.closer)
        signer.set_password(NEW_PASSWORD)
        signer.first_name = "Updated signer"
        signer.save(update_fields=["password", "first_name"])
        transaction.on_commit(lambda: committed.append(timezone.now()))

    before = when == "before the people hold"
    table, clause = (
        (kind.closing_model._meta.db_table, "COUNT(")
        if before
        else (User._meta.db_table, "ORDER BY ID FOR SHARE")
    )
    result, _ = second.overlap_at_statement(close, update, table, clause)
    assert fresh(kind.closer).check_password(NEW_PASSWORD)
    if before:
        assert isinstance(result, ValidationError) and result.message_dict == {
            "confirm_password": [signing.PASSWORD_CHANGED]
        }
        assert not kind.closings()
        retry, current = second.closing_operation(kind.record(), fresh(kind.closer))
        retry()
        second.verify_signed(kind.record(), current)
        assert kind.closing_sign_offs()[0].signer_name == "Updated signer"
    else:
        assert isinstance(result, type(kind.record())) and result.closed_at <= committed[0]
        second.verify_signed(kind.record(), shown)
        assert kind.closing_sign_offs()[0].signer_name == signoffs.name_of(kind.closer)


def overlap_requests(first_request, second_request, first_statement):
    """Observe actual request transactions. Resume the first when the second finishes or waits."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic, sleep

    from django.db import connection, connections

    reached, resume = Event(), Event()
    workers = {}

    def run(request, which):
        def observe(execute, sql, params, many, context):
            workers[which] = connection.connection.info.backend_pid
            result = execute(sql, params, many, context)
            if which == 1 and not reached.is_set() and first_statement(sql):
                assert connection.in_atomic_block
                reached.set()
                assert resume.wait(15)
            return result

        try:
            with connection.execute_wrapper(observe):
                return request()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_result = pool.submit(run, first_request, 1)
        try:
            if not reached.wait(8):
                if first_result.done():
                    first_result.result()
                pytest.fail("The first request did not reach its selected database statement.")
            second_result = pool.submit(run, second_request, 2)
            deadline = monotonic() + 7
            with connection.cursor() as cursor:
                while not second_result.done():
                    if 2 in workers:
                        cursor.execute(
                            "SELECT %s = ANY(pg_blocking_pids(%s))", [workers[1], workers[2]]
                        )
                        if cursor.fetchone()[0]:
                            break
                    assert monotonic() < deadline, (
                        "Second request neither finished nor waited on the first."
                    )
                    sleep(0.01)
        finally:
            resume.set()
        return first_result.result(timeout=10), second_result.result(timeout=10)


# Review round 4 found that a change refused because its session row ended mid-request flushes the
# browser's Django session, which a sign-in to the same account in the same browser has meanwhile
# taken over (accounts.sessions._sign_out). It predates signed closings and needs a sign-in
# completed in a browser that is already signed in: Django's login() called directly, or the
# sign-in page with ACCOUNT_AUTHENTICATED_LOGIN_REDIRECTS turned off (on by default, so a signed-in
# browser is sent on and cannot sign in again there). Kept as a strict expected failure; a fix
# belongs to the session code, not to this change.
SAME_BROWSER_SIGN_IN = pytest.mark.xfail(
    strict=True,
    reason="Pre-existing: a refused change flushes a Django session taken over by a sign-in in the "
    "same browser (accounts.sessions._sign_out); not reachable with the default sign-in settings.",
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "operation", ["sign in", "change password", "assign to self", "edit own account"]
)
@pytest.mark.parametrize("session", ["same session", "separate sessions"])
@pytest.mark.parametrize("leads", ["closing first", "other first"])
def test_signer_account_activity_during_interactive_closing(
    lis, kind, plain_ticket, operation, session, leads, request
):
    if (operation, session, leads) == ("sign in", "same session", "other first"):
        request.applymarker(SAME_BROWSER_SIGN_IN)
    from functools import partial

    from django.test import Client

    from accounts.models import AccountSession, User
    from accounts.sessions import SESSION_KEY, Ending
    from accounts.tests.test_deactivation import change_url
    from nonconformance.tests.conftest import PASSWORD
    from teams.models import TeamMembership
    from tests.test_review_deactivation import account_data
    from tests.test_session_limits import NEW_PASSWORD

    signer = kind.closer
    if operation == "edit own account":
        signer.is_staff = signer.is_superuser = True
        signer.save(update_fields=["is_staff", "is_superuser"])
    first_tab = browser_for(signer)
    original_session = first_tab.session[SESSION_KEY]
    if session == "same session":
        other = Client()
        other.cookies = deepcopy(first_tab.cookies)
    elif operation == "sign in":
        other = Client()
    else:
        other = browser_for(signer)
    preview = first_tab.get(kind.url())
    shown = preview.context["facts"]
    fields = first.signing_data(preview)
    close = partial(first_tab.post, kind.url(), fields)

    def held_person(sql):
        return f'FROM "{User._meta.db_table}"' in sql and "ORDER BY id FOR SHARE" in sql

    def held_for_edit(sql):
        return f'FROM "{User._meta.db_table}"' in sql and "FOR NO KEY UPDATE" in sql

    if operation == "change password":
        same_form = {"oldpassword": PASSWORD, "password1": NEW_PASSWORD, "password2": NEW_PASSWORD}
        other_work = partial(other.post, reverse("account_change_password"), same_form)

        def held_for_edit(sql):
            return sql.startswith(f'UPDATE "{User._meta.db_table}" SET "password"')
    elif operation == "sign in":
        # Django's completed sign-in emits the actual application signal, including
        # session replacement and the account-row write for last_login.
        if session == "same session":
            other_work = partial(other.login, username=signer.username, password=PASSWORD)
        else:
            other_work = partial(
                other.post,
                reverse("account_login"),
                {"login": signer.username, "password": PASSWORD},
            )
    elif operation == "edit own account":
        address = change_url(signer)
        data = account_data(other, signer, first_name="Evening reviewer")
        other_work = partial(other.post, address, data)
    else:
        ticket = fresh(plain_ticket)
        TeamMembership.objects.get_or_create(team=ticket.team, user=signer)
        address = reverse("desk:request-assign", args=[ticket.pk])
        data = {
            "expected_revision": ticket.revision,
            "reason": "Review on my shift.",
            "assign_to": f"{ticket.team_id}:{signer.pk}",
        }
        other_work = partial(other.post, address, data)

    if leads == "closing first":
        signed, changed = overlap_requests(close, other_work, held_person)
    else:
        changed, signed = overlap_requests(other_work, close, held_for_edit)
    if operation == "sign in":
        if session == "same session":
            assert changed is True
        else:
            assert changed.status_code == 302
        assert other.get(kind.detail_url()).status_code == 200, (
            "The new sign-in should still be usable."
        )
        assert AccountSession.objects.get(pk=other.session[SESSION_KEY]).ended_at is None
        if session == "same session":
            assert AccountSession.objects.get(pk=original_session).ending == Ending.SIGNED_IN_AGAIN
    else:
        assert changed.status_code == 302
        if operation == "assign to self":
            assert fresh(plain_ticket).assignee_id == signer.pk
        elif operation == "change password":
            assert fresh(signer).check_password(NEW_PASSWORD)
            if session == "separate sessions":
                assert AccountSession.objects.get(pk=original_session).ending == Ending.NEW_PASSWORD
        else:
            assert fresh(signer).first_name == "Evening reviewer"

    invalidated = leads == "other first" and (
        operation in {"change password", "edit own account"}
        or (operation == "sign in" and session == "same session")
    )
    if invalidated:
        assert signed.status_code in (200, 302) and not kind.closings()
        assert not AuditEvent.objects.filter(action=kind.event, object_id=str(kind.pk)).exists()
        current = other.get(kind.url())
        assert current.status_code == 200
        new_input = first.signing_data(
            current, password=NEW_PASSWORD if operation == "change password" else PASSWORD
        )
        assert other.post(kind.url(), new_input).status_code == 302
    else:
        assert signed.status_code == 302 and signed.url == kind.detail_url()
    [row] = kind.closings()
    stored = SignOff.objects.get(pk=row.sign_off_id)
    assert signing.closing_holds(row, stored, kind.record_type, kind.pk, kind.facts_key)
    assert signoffs.signed(stored)["record"] == {
        **shown,
        "closing": {"number": 1, "note": first.CLOSING_NOTE},
    }
    expected_name = (
        "Evening reviewer"
        if operation == "edit own account" and invalidated
        else signoffs.name_of(signer)
    )
    assert stored.signer_name == expected_name


@SAME_BROWSER_SIGN_IN
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("completion", ["completed sign-in", "repeat login page"])
def test_new_browser_session_survives_an_already_admitted_closing(lis, kind, settings, completion):
    from django.test import Client

    from accounts.models import AccountSession, User
    from accounts.sessions import SESSION_KEY, Ending
    from nonconformance.tests.conftest import PASSWORD

    signer = kind.closer
    original = browser_for(signer)
    old = original.session[SESSION_KEY]
    new = Client()
    new.cookies = deepcopy(original.cookies)
    fields = first.signing_data(original.get(kind.url()))
    if completion == "repeat login page":
        # The default login page redirects someone already signed in. Exercise the public
        # form too in its documented allauth mode that allows a repeat sign-in.
        settings.ACCOUNT_AUTHENTICATED_LOGIN_REDIRECTS = False

    def reenter():
        if completion == "repeat login page":
            reply = new.post(
                reverse("account_login"), {"login": signer.username, "password": PASSWORD}
            )
            assert reply.status_code == 302
        else:
            assert new.login(username=signer.username, password=PASSWORD)
        entry = new.session[SESSION_KEY]
        assert entry != old and new.get(kind.detail_url()).status_code == 200
        return entry

    def acting_account_read(sql):
        return f'FROM "{User._meta.db_table}"' in sql and "FOR KEY SHARE" in sql

    stale, replacement = overlap_requests(
        lambda: original.post(kind.url(), fields), reenter, acting_account_read
    )
    assert stale.status_code == 302 and not kind.closings()
    assert AccountSession.objects.get(pk=old).ending == Ending.SIGNED_IN_AGAIN
    assert AccountSession.objects.get(pk=replacement).ended_at is None
    assert new.get(kind.detail_url()).status_code == 200, (
        "The new session opened the record before the old closing returned; "
        "it must still open it afterwards."
    )
