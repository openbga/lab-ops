"""Independent round-two regressions for the planned CAPA effectiveness check."""

import inspect
import json
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from queue import Queue
from time import monotonic, sleep

import pytest
from django import forms
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from nonconformance import capa_forms, capa_selectors, capa_services, services, signing
from nonconformance import forms as nc_forms
from nonconformance.models import CapaClosing, CapaStatus, Status
from nonconformance.tests import test_capa_pages as pages
from nonconformance.tests import test_capa_planned_check as planned
from nonconformance.tests import test_capa_services as flow
from nonconformance.tests.test_kept_typing import drawn_revision, kept_then_signed_in
from tests import test_review_capa_planned_check as prior

pytestmark = pytest.mark.django_db
admin = prior.admin
agent = prior.agent
clinic = prior.clinic
ctx = prior.ctx
helper = prior.helper
lead = prior.lead
lead2 = prior.lead2
make_user = prior.make_user
module_on = prior.module_on
no_role = prior.no_role
plain_static_storage = prior.plain_static_storage
portal = prior.portal
quick_password_hasher = prior.quick_password_hasher
tech = prior.tech


@pytest.fixture(scope="session")
def previous_release(tmp_path_factory):
    """Run the actual last release in isolation, with its own models, UI-independent services
    and audit writers. Extract tracked source to pytest's temporary area only."""
    root = Path(__file__).resolve().parents[1]
    # A shallow clone (as continuous integration checks out) does not hold the release before.
    present = subprocess.run(
        ["git", "cat-file", "-e", "b70cca14f49307a7850c321b1653941ad04ffb79^{commit}"],
        cwd=root,
        capture_output=True,
    )
    if present.returncode != 0:
        pytest.skip("The release before (b70cca1) is not in this clone's history.")
    source = tmp_path_factory.mktemp("previous_capa_release")
    archive = source / "previous.tar"
    subprocess.run(
        ["git", "archive", "-o", str(archive), "b70cca14f49307a7850c321b1653941ad04ffb79"],
        cwd=root,
        check=True,
    )
    with tarfile.open(archive) as files:
        files.extractall(source, filter="data")
    return source


OLD_WORKER = """
import json, os, sys
from datetime import datetime
from unittest.mock import patch
from contextlib import nullcontext
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
import django
from django.conf import settings
data = json.loads(sys.argv[1])
settings.DATABASES['default']['NAME'] = data['database']
django.setup()
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from accounts.models import User
from nonconformance import capa_services
actor = User.objects.get(pk=data['actor'])
frozen = data.get('instant')
clock = nullcontext()
if frozen:
    clock = patch('django.utils.timezone.now', return_value=datetime.fromisoformat(frozen))
if data['identify']:
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_backend_pid()')
        print(cursor.fetchone()[0], flush=True)
with clock:
    try:
        with transaction.atomic():
            getattr(capa_services, data['operation'])(
                actor=actor, capa=data['capa'], expected_revision=data['revision'], **data['fields']
            )
            if data['hold']:
                print('saved', flush=True)
                if not sys.stdin.readline():
                    raise RuntimeError('Parent ended before commit')
        outcome = []
    except ValidationError as exc:
        outcome = exc.messages
print(json.dumps(outcome))
"""


def start_old(
    source, ctx, operation, actor, revision, *, instant=None, hold=False, identify=False, **fields
):
    database = connection.settings_dict["NAME"]
    assert database.startswith("test_")
    data = {
        "database": database,
        "actor": actor.pk,
        "capa": ctx.capa.pk,
        "revision": revision,
        "operation": operation,
        "instant": instant and instant.isoformat(),
        "hold": hold,
        "identify": identify,
        "fields": fields,
    }
    return subprocess.Popen(
        [sys.executable, "-c", OLD_WORKER, json.dumps(data)],
        cwd=source,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def finish_old(proc):
    try:
        output, errors = proc.communicate("\n", timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    assert proc.returncode == 0, errors
    return json.loads(output)


def old_call(source, ctx, operation, actor, **fields):
    proc = start_old(source, ctx, operation, actor, flow.rev(ctx), **fields)
    assert finish_old(proc) == []


@pytest.mark.xfail(
    strict=True,
    reason="Documented boundary (docs/architecture.md, migration 0008): while both releases run "
    "during an upgrade, the release before works by its own rules and what it writes is kept and "
    "read as written.",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("condition", ["before_planned_day", "failed_revision"])
def test_current_closing_requires_an_eligible_mixed_release_check(ctx, previous_release, condition):
    if condition == "before_planned_day":
        prior._review_plan(ctx, timezone.localdate() + timedelta(days=3), "Review three shifts.")
    flow.to_effectiveness(ctx)
    if condition == "failed_revision":
        old_call(
            previous_release,
            ctx,
            "record_effectiveness",
            ctx.agent,
            result="not_effective",
            note="A discrepancy remains.",
        )
        assert capa_services.failed_check(flow.cur(ctx))
    old_call(
        previous_release,
        ctx,
        "record_effectiveness",
        ctx.agent,
        result="effective",
        note="The shift is reconciled.",
    )
    latest = ctx.capa.checks.latest("number")
    if condition == "before_planned_day":
        assert timezone.localdate(latest.checked_at) < latest.planned_from
    else:
        assert list(ctx.capa.checks.values_list("plan_revision", flat=True)) == [1, 1]
    try:
        flow.close(ctx)
    except ValidationError:
        pass
    assert not CapaClosing.objects.filter(capa=ctx.capa).exists(), (
        condition,
        [(c.intact, c.signed["effectiveness"]) for c in capa_selectors.closings(ctx.capa)],
    )


@pytest.mark.django_db(transaction=True)
def test_observations_with_a_repeated_timestamp_are_all_in_the_closing(ctx, previous_release):
    flow.to_effectiveness(ctx)
    first = timezone.now()
    for note, instant in [
        ("Two trays.", first),
        ("Three trays.", first + timedelta(seconds=1)),
        ("Two trays.", first),
    ]:
        old_call(
            previous_release,
            ctx,
            "record_effectiveness",
            ctx.agent,
            result="effective",
            note=note,
            instant=instant,
        )
    assert (
        AuditEvent.objects.filter(
            object_id=str(ctx.capa.pk), action="capa.effectiveness_recorded"
        ).count()
        == 3
    )
    flow.close(ctx)
    [closing] = capa_selectors.closings(ctx.capa)
    assert closing.intact
    assert [c["note"] for c in closing.signed["earlier_checks"]] == ["Two trays.", "Three trays."]
    assert list(ctx.capa.checks.values_list("number", flat=True)) == [1, 2, 3]


@pytest.mark.xfail(
    strict=True,
    reason="Documented boundary (docs/architecture.md, migration 0008): while both releases run "
    "during an upgrade, the release before works by its own rules and what it writes is kept and "
    "read as written.",
)
@pytest.mark.django_db(transaction=True)
def test_check_attributed_to_an_approved_plan_was_signed_in_that_approval(ctx, previous_release):
    flow.to_plan_approval(ctx)
    old_call(previous_release, ctx, "approve_plan", ctx.lead)
    [approval] = capa_selectors.approvals(ctx.capa)
    assert approval.intact
    flow.finish(ctx)
    flow.verify(ctx)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    flow.check(ctx)
    check = ctx.capa.checks.get()
    approved = approval.signed["record"].get("effectiveness_check", {"what": "", "from": ""})
    assert (
        check.plan_revision,
        check.planned,
        check.planned_from and check.planned_from.isoformat(),
    ) == (approval.number, approved["what"], approved["from"] or None)


def wait_for_lock(pid, holder):
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT %s = ANY(pg_blocking_pids(%s))", [holder, pid])
            if cursor.fetchone()[0]:
                return
            sleep(0.02)
    pytest.fail("The losing worker never waited on the winning transaction.")


def backend_pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("current_operation", ["record_effectiveness", "close"])
@pytest.mark.parametrize("first", ["previous", "current"])
def test_record_and_closing_serialize_between_releases(
    ctx, previous_release, current_operation, first
):
    flow.to_checked(ctx)
    rev = flow.rev(ctx)
    old_fields = {"result": "effective", "note": "Second reading from the previous release."}

    def current(ready=None):
        try:
            if ready is not None:
                ready.put(backend_pid())
            if current_operation == "close":
                return capa_services.close(
                    actor=ctx.lead,
                    capa=ctx.capa,
                    expected_revision=rev,
                    note="Close after reading the observations.",
                )
            return capa_services.record_effectiveness(
                actor=ctx.agent,
                capa=ctx.capa,
                expected_revision=rev,
                result="effective",
                note="Second reading from the current release.",
            )
        finally:
            if ready is not None:
                connection.close()

    if first == "previous":
        proc = start_old(
            previous_release,
            ctx,
            "record_effectiveness",
            ctx.agent,
            rev,
            hold=True,
            identify=True,
            **old_fields,
        )
        try:
            holder = int(proc.stdout.readline())
            assert proc.stdout.readline().strip() == "saved"
            ready = Queue()
            with ThreadPoolExecutor(max_workers=1) as workers:
                loser = workers.submit(current, ready)
                try:
                    wait_for_lock(ready.get(timeout=10), holder)
                finally:
                    assert finish_old(proc) == []
                with pytest.raises(ValidationError) as refused:
                    loser.result(timeout=15)
            assert refused.value.messages == [capa_services.STALE]
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    else:
        with transaction.atomic():
            current()
            proc = start_old(
                previous_release,
                ctx,
                "record_effectiveness",
                ctx.agent,
                rev,
                identify=True,
                **old_fields,
            )
            wait_for_lock(int(proc.stdout.readline()), backend_pid())
        assert finish_old(proc) == [capa_services.STALE]
    won_closing = first == "current" and current_operation == "close"
    assert flow.rev(ctx) == rev + 1
    assert list(ctx.capa.checks.values_list("number", flat=True)) == (
        [1] if won_closing else [1, 2]
    )
    if not won_closing:
        flow.close(ctx)
    [closing] = capa_selectors.closings(ctx.capa)
    assert closing.intact
    assert closing.signed["effectiveness"]["note"] == ctx.capa.checks.latest("number").note
    assert len(closing.signed["earlier_checks"]) == (0 if won_closing else 1)


def test_every_textarea_normalizes_before_applying_its_own_length_and_required_rules():
    from core.change_reasons import ReasonField

    # The planned check and shared reason fields normalize line breaks. Existing editable
    # details keep what was submitted so older text still compares as unchanged.
    observed = set()
    for module in (nc_forms, capa_forms):
        for name, form_type in inspect.getmembers(module, inspect.isclass):
            if form_type.__module__ != module.__name__ or not issubclass(form_type, forms.Form):
                continue
            for field_name, field in form_type.base_fields.items():
                if not isinstance(field, (nc_forms.TextAreaField, ReasonField)):
                    continue
                if isinstance(field, nc_forms.TextAreaField) or name == "PlanCheckForm":
                    observed.add((module.__name__, name, field_name))
                prefix = "x" * (field.max_length - len("\na\nb\nc"))
                mixed = prefix + "\r\na\rb\nc"
                assert field.clean(mixed) == prefix + "\na\nb\nc", (name, field_name)
                with pytest.raises(ValidationError) as too_long:
                    field.clean(mixed + "d")
                assert too_long.value.error_list[0].code == "max_length"
                if field.required:
                    with pytest.raises(ValidationError):
                        field.clean("\r\n")
                else:
                    assert field.clean("\r\n") == ""
    assert observed == {
        ("nonconformance.capa_forms", "PlanCheckForm", "check_plan"),
        ("nonconformance.capa_forms", "PlanCheckForm", "reason"),  # round 3
    }


def post_same_action(client, address):
    drawn = client.get(address)
    assert drawn.status_code == 200
    data = {}
    for field in drawn.context["form"]:
        value = field.value()
        if field.name == "reason":
            value = "Reviewed at handover."
        elif field.name == "due_on":
            value = value.isoformat()
        data[field.name] = value
    return client.post(address, data)


def test_unchanged_legacy_action_keeps_approval_and_pending_extension(client, ctx):
    description = "Read the first tray.\r\nRead the second tray."
    flow.investigate(ctx)
    ctx.action = flow.add(ctx, description=description)
    flow.submit(ctx)
    flow.approve(ctx)
    [approval] = capa_selectors.approvals(ctx.capa)
    assert approval.signed["record"]["actions"][0]["description"] == description
    extension = capa_services.ask_extension(
        actor=ctx.tech,
        capa=ctx.capa,
        expected_revision=flow.rev(ctx),
        action=ctx.action,
        new_due_on=ctx.action.due_on + timedelta(days=2),
        reason="Await the second tray.",
    )
    revision = flow.rev(ctx)
    client.force_login(ctx.agent)
    url = reverse("nonconformance:capa-action-edit", args=[ctx.capa.pk, ctx.action.pk])
    response = post_same_action(client, url)
    ctx.action.refresh_from_db()
    extension.refresh_from_db()
    after = flow.cur(ctx)
    assert (
        ctx.action.state,
        ctx.action.approved_in,
        extension.state,
        after.plan_changed,
        after.revision,
    ) == ("open", 1, "asked", False, revision)
    assert response.status_code == 200
    assert "Change at least one detail" in str(response.context["form"].non_field_errors())


def test_unchanged_legacy_nc_action_keeps_recorded_effectiveness(client, ctx):
    nc = flow.make_nc(ctx)
    action = services.add_action(
        reason="Address the cause found in the review.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        description="Read the first tray.\r\nRead the second tray.",
        due_on=timezone.localdate() + timedelta(days=2),
        assignee=ctx.tech,
    )
    nc.refresh_from_db()
    nc = services.change_status(
        reason="Move to the next stage of the investigation.",
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        status=Status.VERIFICATION,
    )
    nc = services.record_effectiveness(
        actor=ctx.agent,
        nc=nc,
        expected_revision=nc.revision,
        result="not_effective",
        note="Second tray incomplete.",
    )
    revision = nc.revision
    client.force_login(ctx.agent)
    response = post_same_action(
        client, reverse("nonconformance:action-edit", args=[nc.pk, action.pk])
    )
    nc.refresh_from_db()
    assert (nc.effectiveness, nc.effectiveness_note, nc.revision) == (
        "not_effective",
        "Second tray incomplete.",
        revision,
    )
    assert response.status_code == 200
    assert "Change at least one detail" in str(response.context["form"].non_field_errors())


def test_restored_multiline_plan_is_the_plan_approved_checked_and_signed(ctx):
    url = prior.form_address(ctx, "check-plan")
    what = "x" * (capa_forms.PlanCheckForm.base_fields["check_plan"].max_length - 2) + "\ny"
    data = {"check_plan": what, "check_from": timezone.localdate().isoformat()}
    resumed, draft = kept_then_signed_in(ctx.agent, url, data)
    restored = resumed.get(url)
    assert restored.context["form"]["check_plan"].value() == what
    assert drawn_revision(restored) == draft["v"]
    response = resumed.post(
        url,
        {
            "reason": "Confirm the planned actions will work.",
            **data,
            "check_plan": what.replace("\n", "\r\n"),
            **pages.hidden_fields(restored),
        },
    )
    assert response.status_code == 302
    flow.to_effectiveness(ctx)
    [approval] = capa_selectors.approvals(ctx.capa)
    assert approval.intact and approval.signed["record"]["effectiveness_check"]["what"] == what
    for note in ("Two\r\ntrays.", "Three\rtrays."):
        prior.form_save(resumed, ctx, "effectiveness", result="effective", note=note)
    prior.form_save(
        prior.second_reader(ctx.lead2),
        ctx,
        "close",
        confirm_password=prior.PASSWORD,
        note="Review\r\ncomplete.",
    )
    [closing] = capa_selectors.closings(ctx.capa)
    assert closing.intact
    assert closing.signed["planned_check"]["what"] == what
    # These notes also give the reason for each change. What was signed is the saved text.
    assert closing.signed["earlier_checks"][0]["note"] == "Two\ntrays."
    assert closing.signed["effectiveness"]["note"] == "Three\ntrays."
    assert closing.signed["closing"]["note"] == "Review\ncomplete."


def test_current_and_previous_failure_gates_remain_distinct(client, ctx):
    planned.fail_first_check(ctx)
    failed = ctx.capa.checks.get()
    when = capa_services.check_day(failed)
    prior._review_plan(
        ctx, when + timedelta(days=2), "Review two handovers.", "Observe a later shift."
    )
    flow.submit(ctx)
    flow.approve(ctx)
    current = flow.cur(ctx)
    assert (
        capa_services.failed_check(current) is None
        and capa_services.latest_failure(current) == failed
    )
    client.force_login(ctx.agent)
    form = prior.form_read(client, ctx, "check-plan")
    assert f"A day after {when.isoformat()}." in form.context["form"].fields["check_from"].help_text
    assert "Check 1 found revision 1" in pages.main(form)
    flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
    with pytest.raises(ValidationError, match="can be done from"):
        flow.check(ctx)


def test_legacy_check_note_agrees_with_unverified_action_refusal(client, ctx):
    prior._review_migrated_result(ctx, "effective")
    client.force_login(ctx.agent)
    detail = prior.form_read(client, ctx, "detail")
    assert not detail.context["can_check"]
    content = pages.main(detail)
    assert "Its done actions are verified first." in content
    assert "its check can be recorded whenever it is in Effectiveness check" not in content


@pytest.mark.parametrize(
    ("numbers", "valid"),
    [
        ([1, 2], True),
        ([1, 1], False),
        ([2, 1], False),
        ([0, 1], False),
        ([2, 3], False),
        ([1, 3], False),
    ],
    ids=["complete", "duplicate", "descending", "zero", "missing_first", "gap"],
)
def test_closing_completeness_requires_all_earlier_check_numbers(ctx, numbers, valid):
    flow.to_checked(ctx)
    flow.check(ctx, note="Second handover.")
    flow.check(ctx, note="Third handover.")
    facts = capa_services.closing_facts(flow.cur(ctx))
    assert [row["number"] for row in facts["earlier_checks"]] == [1, 2]
    for row, number in zip(facts["earlier_checks"], numbers, strict=True):
        row["number"] = number
    assert signing._complete(facts, "capa") is valid


@pytest.mark.parametrize(
    "now",
    [
        datetime(2027, 3, 14, 4, 30, tzinfo=UTC),
        datetime(2027, 11, 7, 4, 30, tzinfo=UTC),
    ],
    ids=["spring_forward", "fall_back"],
)
def test_second_round_fixture_records_on_its_planned_local_day_across_dst(ctx, monkeypatch, now):
    with timezone.override("America/New_York"):
        monkeypatch.setattr(timezone, "now", lambda: now)
        planned.second_round(ctx, monkeypatch)
        second = ctx.capa.checks.get(number=2)
        assert timezone.localdate(second.checked_at) == second.planned_from


@pytest.mark.xfail(
    strict=True,
    reason="Documented boundary (docs/architecture.md, migration 0008): while both releases run "
    "during an upgrade, the release before works by its own rules and what it writes is kept and "
    "read as written.",
)
@pytest.mark.django_db(transaction=True)
def test_older_closer_signs_the_existing_numbered_checks_and_their_plan(ctx, previous_release):
    flow.to_checked(ctx)
    flow.check(ctx, note="Both receiving sheets agree.")
    expected = capa_services.closing_facts(flow.cur(ctx))
    assert expected["earlier_checks"][0]["number"] == 1
    assert expected["planned_check"]["what"]
    old_call(previous_release, ctx, "close", ctx.lead2, note="Handover complete.")
    [closing] = capa_selectors.closings(ctx.capa)
    assert closing.intact
    assert {field: closing.signed.get(field) for field in ("earlier_checks", "planned_check")} == {
        field: expected[field] for field in ("earlier_checks", "planned_check")
    }


@pytest.mark.xfail(
    strict=True,
    reason="Documented boundary (docs/architecture.md, migration 0008): while both releases run "
    "during an upgrade, the release before works by its own rules and what it writes is kept and "
    "read as written.",
)
@pytest.mark.django_db(transaction=True)
def test_a_current_recorder_waits_for_a_later_day_after_an_old_reapproval(ctx, previous_release):
    planned.fail_first_check(ctx)
    failed = ctx.capa.checks.get()
    action = flow.add(ctx, description="Include the second tray.")
    old_call(previous_release, ctx, "submit_plan", ctx.agent)
    old_call(previous_release, ctx, "approve_plan", ctx.lead)
    flow.finish(ctx, action=action)
    flow.verify(ctx, action=action)
    assert flow.cur(ctx).approved_revision == 2
    assert flow.cur(ctx).check_from == capa_services.check_day(failed)
    try:
        flow.status(ctx, CapaStatus.EFFECTIVENESS_CHECK)
        flow.check(ctx, note="Both trays were reviewed.")
    except ValidationError:
        pass
    assert list(ctx.capa.checks.values_list("number", "plan_revision")) == [(1, 1)]


@pytest.mark.django_db(transaction=True)
def test_reversal_waits_for_an_old_style_check_only_the_trigger_keeps(ctx):
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    old_model = prior.previous_capa_model()
    old = old_model.objects.get(pk=ctx.capa.pk)
    old.approved_revision = 1
    old.status = CapaStatus.EFFECTIVENESS_CHECK
    old.effectiveness = "effective"
    old.effectiveness_note = "First handover."
    old.effectiveness_checked_by_id = ctx.agent.pk
    old.effectiveness_checked_at = timezone.now()
    old.save()
    assert list(ctx.capa.checks.values_list("number", "planned")) == [(1, "")]
    # Later migrations (trends, 0009) are reversed first, so only 0008's reversal is raced below.
    MigrationExecutor(connection).migrate([("nonconformance", "0008_capa_planned_check")])
    ready = Queue()

    def reverse_migration():
        try:
            ready.put(backend_pid())
            MigrationExecutor(connection).migrate(prior.RECORDS_PREVIOUS)
        finally:
            connection.close()

    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            with transaction.atomic():
                old.effectiveness_note = "Second handover."
                old.effectiveness_checked_at = timezone.now()
                old.save()
                reversal = workers.submit(reverse_migration)
                wait_for_lock(ready.get(timeout=10), backend_pid())
            with pytest.raises(DatabaseError, match="0008 cannot be reversed"):
                reversal.result(timeout=20)
        assert list(ctx.capa.checks.values_list("number", "note")) == [
            (1, "First handover."),
            (2, "Second handover."),
        ]
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_rolled_back_parent_update_leaves_no_check_or_number_consumed(ctx):
    flow.to_checked(ctx)
    old = prior.previous_capa_model().objects.get(pk=ctx.capa.pk)

    class AbortHandover(Exception):
        pass

    with pytest.raises(AbortHandover), transaction.atomic():
        old.effectiveness_note = "Provisional count."
        old.effectiveness_checked_at = timezone.now()
        old.save()
        assert ctx.capa.checks.count() == 2
        raise AbortHandover
    assert ctx.capa.checks.count() == 1
    assert flow.cur(ctx).effectiveness_note != old.effectiveness_note
    flow.check(ctx, note="Final count.")
    assert list(ctx.capa.checks.values_list("number", "note")) == [
        (1, "Checked a month of samples."),
        (2, "Final count."),
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", ["submit", "approve"])
def test_help_for_refusing_a_date_accounts_for_a_failure_of_a_previous_revision(
    ctx, previous_release, settings, route
):
    planned.fail_first_check(ctx)
    failed = ctx.capa.checks.get()
    flow.add(ctx, description="Review the other receiving bench.")
    old_call(previous_release, ctx, "submit_plan", ctx.agent)
    old_call(previous_release, ctx, "approve_plan", ctx.lead)
    flow.add(ctx, description="Check the evening handover.")
    if route == "approve":
        old_call(previous_release, ctx, "submit_plan", ctx.agent)
    with pytest.raises(ValidationError) as refused:
        if route == "approve":
            flow.approve(ctx)
        else:
            flow.submit(ctx)
    assert "later day" in str(refused.value)
    guide = json.loads(
        (settings.BASE_DIR / f"docs/pages/nonconformance/capa-{route}.json").read_text()
    )
    item = next(
        item
        for section in guide["sections"]
        for item in section.get("items", [])
        if "later day" in item["label"] and "not effective" in item["label"]
    )
    assert failed.plan_revision == 1 and flow.cur(ctx).approved_revision == 2
    assert "last check found the approved revision not effective" not in item["description"]


@pytest.mark.xfail(
    strict=True,
    reason="Documented boundary (docs/architecture.md, migration 0008): while both releases run "
    "during an upgrade, the release before works by its own rules and what it writes is kept and "
    "read as written.",
)
@pytest.mark.django_db(transaction=True)
def test_history_identifies_each_check_kept_for_a_previous_worker(client, ctx, previous_release):
    flow.to_effectiveness(ctx)
    for note in ("First bench reviewed.", "Second bench reviewed."):
        old_call(
            previous_release, ctx, "record_effectiveness", ctx.agent, result="effective", note=note
        )
    assert list(ctx.capa.checks.values_list("number", flat=True)) == [1, 2]
    client.force_login(ctx.agent)
    response = prior.form_read(client, ctx, "detail")
    entries = [
        item["detail"]
        for item in response.context["history"]
        if item["title"] == "Effectiveness check recorded"
    ]
    assert entries == ["Check 1: Effective", "Check 2: Effective"]


def test_planning_history_shows_date_values_exactly_when_the_date_changes(client, ctx, settings):
    flow.to_implementing(ctx)
    client.force_login(ctx.agent)
    first_day = flow.cur(ctx).check_from
    second_day = first_day + timedelta(days=1)
    for when in (first_day, second_day):
        prior.form_save(
            client,
            ctx,
            "check-plan",
            check_plan="Compare both bench totals.",
            check_from=when,
            reason="Check both handovers.",
        )
        item = prior.form_read(client, ctx, "detail").context["history"][-1]
        assert item["title"] == "Effectiveness check planned"
        assert item["reason"] == "Check both handovers."
        changes = [change for change in item["changes"] if change[0] == "Check from"]
        expected = [("Check from", first_day.isoformat(), second_day.isoformat())]
        assert changes == (expected if when == second_day else [])
    path = settings.BASE_DIR / "docs/pages/nonconformance/capa-check-plan.json"
    guide = json.loads(path.read_text())
    save = next(
        item
        for section in guide["sections"]
        for item in section.get("items", [])
        if item["label"] == "Save planned check"
    )
    assert "Check from before and after when the day changed" in save["description"]
