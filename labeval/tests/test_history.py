"""Periodic software reviews, version packages and change decisions."""

import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import BytesIO
from threading import Barrier
from zipfile import ZipFile

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connections, transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from attachments import scan_job
from core import history as record_history
from core import signoffs
from core.audit import record_event
from core.models import AuditEvent, LabModule, RecordRevision, SigningPolicy
from labeval import exceptions, history, packages, register, testing
from labeval.models import ChangeDecision
from labeval.register_forms import version_initial
from nonconformance.services import raise_nonconformance
from tests.signing_helpers import history_fields, signing_data

from .history_setup import args, released
from .testing_setup import approve

pytestmark = pytest.mark.django_db


def person(name="owner", role="supervisor"):
    user = User.objects.create_user(
        name, f"{name}@example.invalid", password=secrets.token_urlsafe(24)
    )
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def system():
    return released(person())


def change(system, **extra):
    return history.add_change(
        **args(system),
        changes="Revised display",
        effect="Order of days",
        supplier_release=True,
        **({"reason": "Assess effects of the layout change."} | extra),
    )


def start(system, notice):
    return history.validate_change(
        **args(system),
        change_pk=notice.pk,
        reason="Changed columns",
        **(version_initial(system.approved) | {"label": "3.0"}),
    )


def sign(system, **extra):
    params = args(system)
    fields = {
        "password_hash": system.owner.password,
        "conclusion": "Continue using",
        "shown": history.signing_key(system.owner, history.review_facts(system)),
    }
    return history.sign_review(**params, **(fields | extra))


def retire(system):
    return history.retire_system(
        **args(system), reason="Calendar replaced", records_location="Read-only scheduling archive"
    )


def url(route, *items):
    return reverse(f"labeval:{route}", args=[item.pk for item in items])


def test_change_clones_requirements_and_offers_tests_without_results(system):
    before = system.approved
    notice = change(system)
    assert notice.supplier_release
    plan = start(system, notice)
    assert system.approved == before and system.candidate == plan.version
    assert notice.decision.version == plan.version and plan.version.changes == notice.changes
    original = before.plans.get()
    assert plan.source == original and plan.requirements.get().source == original.requirements.get()
    assert not plan.sign_off_id and not plan.tests.exists()
    approve(system.owner, plan)
    assert list(testing.available_tests(plan)) == list(original.tests.all())
    with pytest.raises(ValidationError, match="decision"):
        history.waive_change(**args(system), change_pk=notice.pk, reason="Too late")
    second = change(system)
    with pytest.raises(ValidationError, match="already under"):
        start(system, second)
    assert not hasattr(second, "decision")
    with pytest.raises(ValidationError):
        history.waive_change(**args(system), change_pk=second.pk, reason=" ")
    with pytest.raises(DatabaseError), transaction.atomic():
        system.notices.all().delete()


def test_review_includes_later_decisions_and_removals_even_if_module_off(system):
    LabModule.objects.create(key="nonconformance", is_enabled=True)
    nc = raise_nonconformance(
        actor=system.owner,
        title="Missing print",
        description="Day missing",
        source="other",
        severity="minor",
    )
    link = history.link_record(**args(system), number=nc.number, note="Calendar")
    with pytest.raises(ValidationError, match="already"):
        history.link_record(**args(system), number=nc.number, note="Calendar")
    notice = change(system)
    draft = start(system, change(system))
    issue = exceptions.raise_exception(
        **args(system),
        version_pk=draft.version_id,
        happened="Cutoff",
        effect="Footer",
        reason="Follow the cutoff as a separate exception.",
    )
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    with pytest.raises(Http404):
        history.unlink_record(**args(system), link_pk=link.pk, reason="Wrong calendar")
    first = sign(system)
    facts = history.signed_review(first)
    assert facts["links"][0]["number"] == nc.number
    assert len(facts["notices"]) == len(facts["exceptions"]) == 2
    assert signoffs.intact(first.sign_off)
    assert history.review_facts(system)["exceptions"] == []
    history.waive_change(**args(system), change_pk=notice.pk, reason="No impact")
    exceptions.resolve_exception(
        **args(system),
        version_pk=draft.version_id,
        exception_pk=issue.pk,
        outcome="accepted",
        reason="Nonessential",
    )
    LabModule.objects.filter(key="nonconformance").update(is_enabled=True)
    history.unlink_record(**args(system), link_pk=link.pk, reason="Wrong calendar")
    latest = history.signed_review(sign(system))
    assert latest["previous"] == first.sign_off_id
    assert len(latest["notices"]) == len(latest["exceptions"]) == 1
    assert latest["notices"][0]["decision"]["reason"] == "No impact"
    assert latest["links"][0]["removal"]["reason"] == "Wrong calendar"
    assert latest["exceptions"][0]["resolution"]["reason"] == "Nonessential"
    assert history.signed_review(first) == facts
    assert not any(history.review_facts(system)[k] for k in ("links", "notices", "exceptions"))
    with pytest.raises(DatabaseError), transaction.atomic():
        system.reviews.filter(pk=first.pk).delete()


def test_schedule_clamps_month_end_and_excludes_retirement(monkeypatch):
    monkeypatch.setattr("labeval.release.day_of", lambda moment: date(2024, 1, 31))
    system = released(person())
    assert history.review_due_on(system) is None
    for invalid in (0, -1, 32768, 1.1, True):
        with pytest.raises(ValidationError):
            history.set_interval(**args(system), review_months=invalid, reason="Check")
    history.set_interval(**args(system), review_months=1, reason="Policy")
    due = date(2024, 2, 29)
    assert history.review_due_on(system) == due
    assert history.review_schedule(system.owner, today=due, mine=True, due="soon").get() == system
    assert not history.review_schedule(system.owner, today=due, due="overdue").exists()
    assert (
        history.review_schedule(system.owner, today=due + timedelta(days=1), due="overdue").get()
        == system
    )
    sign(system)
    assert history.review_due_on(system) > history.lab_day()
    retired = retire(system)
    assert retired.records_location == "Read-only scheduling archive"
    assert history.review_due_on(system) is None
    assert retired.versions.get().status == "retired"
    with pytest.raises(ValidationError, match="retired"):
        change(system)
    with pytest.raises(DatabaseError), transaction.atomic():
        type(system).objects.filter(pk=system.pk).update(records_location="Changed")


def test_stale_and_ineligible_actions(system):
    with pytest.raises(ValidationError, match="password changed"):
        sign(system, password_hash="old")
    with pytest.raises(ValidationError, match="shown"):
        sign(system, shown="wrong")
    assert not system.reviews.exists()
    stale = args(system)
    change(system)
    with pytest.raises(ValidationError, match="changed"):
        history.set_interval(**stale, review_months=1, reason="Routine")
    staff = person("other", "technical")
    with pytest.raises(PermissionDenied):
        history.retire_system(**args(system, actor=staff), reason="Stop", records_location="Desk")
    with pytest.raises(PermissionDenied):
        history.add_change(**args(system, actor=staff), changes="New", effect="None")
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    with pytest.raises(Http404):
        history.review_schedule(system.owner)
    with pytest.raises(Http404):
        change(system)


def test_package_archive_and_print_audited_after_retirement(system, client):
    version = system.approved
    decision = version.decisions.get()
    history.set_interval(**args(system), review_months=6, reason="Annual plan")
    retired = retire(system)
    reader = person("reader", "technical")
    client.force_login(reader)
    for route, output_format in (("package-archive", "zip"), ("package-print", "html")):
        response = client.get(url(route, system, version))
        assert response.status_code == 200
        assert "attachment" in response["Content-Disposition"]
        assert "no-store" in response["Cache-Control"]
        data = b"".join(response.streaming_content)
        event = AuditEvent.objects.get(
            action="labeval.package_exported", request_ref=response["X-Request-ID"]
        )
        assert event.actor == reader
        assert event.after["format"] == output_format
        assert event.after["sha256"] == hashlib.sha256(data).hexdigest()
        assert event.after["files"] == 2
        if output_format == "zip":
            with ZipFile(BytesIO(data)) as bundle:
                manifest = bundle.read("SHA256SUMS").decode().splitlines()
                assert len(manifest) == len(bundle.namelist()) - 1
                for line in manifest:
                    checksum, name = line.split("  ")
                    assert hashlib.sha256(bundle.read(name)).hexdigest() == checksum
                assert sorted(
                    bundle.read(p) for p in bundle.namelist() if p.startswith("files/")
                ) == [b"five", b"seven"]
                signature = decision.owner_sign_off
                assert bundle.read(f"signatures/{signature.pk}.json") == signature.content.encode()
                data = bundle.read("report.html")
        assert b"private-name" not in data
        for signature in (decision.owner_sign_off, decision.quality_sign_off):
            assert f"Approved by {signature.signer_name}".encode() in data
            moment = timezone.localtime(signature.signed_at)
            assert moment.strftime("%Y-%m-%d %H:%M:%S %Z %z").encode() in data
        for value in (
            "Seven columns",
            "Five columns",
            "Preview clipped",
            "Retired",
            "Includes weekends",
            "Recorded the other calendar",
            "Printing only",
        ):
            assert value in data.decode()
    assert AuditEvent.objects.filter(action="labeval.package_exported").count() == 2
    page = client.get(url("system-detail", system)).content.decode()
    assert "Review interval (months)" in page
    assert "Version 2.0 · HTML · Evidence files checked 2" in page
    assert "Version 2.0 · ZIP · Evidence files checked 2" in page
    system.refresh_from_db()
    assert system.revision == retired.revision


def test_unavailable_superseded_file_blocks_zip_but_keeps_signed_report(
    system, client, settings, monkeypatch
):
    version = system.approved
    signature = version.decisions.get().owner_sign_off
    client.force_login(system.owner)
    archive = url("package-archive", system, version)
    report = url("package-print", system, version)
    history_page = url("history", system)
    initial = client.get(history_page).content
    assert archive.encode() in initial and b"Not scanned" in initial
    settings.ATTACHMENT_SCANNER_SOCKET = "/tmp/example-scanner.sock"
    assert client.get(archive).status_code == 403
    monkeypatch.setattr("attachments.clamd.scan", lambda data: data != b"five")
    scan_job.run(timezone.now())
    page = client.get(history_page).content
    assert b"ZIP unavailable" in page and b"Quarantined" in page and b"Scanned (clean)" in page
    assert archive.encode() not in page and report.encode() in page
    assert client.get(archive).status_code == 403
    assert not AuditEvent.objects.filter(action="labeval.package_exported").exists()
    data = b"".join(client.get(report).streaming_content)
    assert b"Quarantined" in data and b"The scanner detected a threat." in data
    assert hashlib.sha256(b"five").hexdigest()[:32].encode() in data
    assert b"private-name" not in data
    event = AuditEvent.objects.get(action="labeval.package_exported")
    assert event.after["format"] == "html" and event.after["files"] == 2
    signature.refresh_from_db()
    assert signoffs.intact(signature)


def test_no_partial_or_unauthorized_exports(system, monkeypatch):
    def export(user):
        packages.export_package(
            BytesIO(), actor=user, pk=system.pk, version_pk=system.approved.pk, archive=True
        )

    with pytest.raises(PermissionDenied):
        export(person("outside", ""))
    with monkeypatch.context() as patches:
        patches.setattr("core.signoffs.intact", lambda signature: False)
        with pytest.raises(ValidationError):
            export(system.owner)
    from labeval.models import ValidationEvidence, ValidationEvidenceBlob

    monkeypatch.setattr(
        ValidationEvidence,
        "blob",
        property(lambda self: ValidationEvidenceBlob(data=b"incomplete")),
    )
    with pytest.raises(ValidationError, match="checksum"):
        export(system.owner)
    assert not AuditEvent.objects.filter(action="labeval.package_exported").exists()


@pytest.mark.django_db(transaction=True)
def test_simultaneous_change_decisions():
    system = released(person())
    notice = change(system)
    data = args(system)
    barrier = Barrier(2)

    def decide(reason):
        try:
            barrier.wait(timeout=15)
            history.waive_change(**data, change_pk=notice.pk, reason=reason)
            return "saved"
        except ValidationError:
            return "refused"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(decide, ["Already tested", "Unused"])) == ["refused", "saved"]
    assert ChangeDecision.objects.count() == 1
    assert AuditEvent.objects.filter(action="labeval.no_validation_needed").count() == 1


def test_history_pages_observe_visibility_and_signed_record_boundaries(system, client):
    client.force_login(system.owner)
    notice = change(system)
    history.set_interval(**args(system), review_months=6, reason="Routine")
    overview = url("history", system)
    content = client.get(overview).content.decode()
    assert "Supplier release" in content and url("change-validate", system, notice) in content
    assert url("record-link", system) not in content
    assert client.get(url("record-link", system)).status_code == 404
    for route in ("change-add", "review-interval", "system-retire", "review-sign"):
        assert client.get(url(route, system)).status_code == 200
    for route in ("change-waive", "change-validate"):
        assert client.get(url(route, system, notice)).status_code == 200
    schedule = client.get(url("review-list"), {"mine": "1"})
    assert schedule.status_code == 200 and overview in schedule.content.decode()
    LabModule.objects.create(key="nonconformance", is_enabled=True)
    record = raise_nonconformance(
        actor=system.owner,
        title="Calendar issue",
        description="No column",
        source="other",
        severity="minor",
    )
    link = history.link_record(**args(system), number=record.number, note="Printing")
    assert client.get(url("record-link", system)).status_code == 200
    assert client.get(url("record-unlink", system, link)).status_code == 200
    assert url("record-unlink", system, link) in client.get(overview).content.decode()
    LabModule.objects.filter(key="nonconformance").update(is_enabled=False)
    content = client.get(overview).content.decode()
    assert (
        record.number in content
        and reverse("nonconformance:detail", args=[record.pk]) not in content
    )
    assert url("record-unlink", system, link) not in content
    review = sign(system)
    client.force_login(person("reader", "technical"))
    content = client.get(overview).content.decode()
    assert url("change-validate", system, notice) not in content
    assert url("review-sign", system) not in content
    assert url("package-print", system, system.approved) in content
    assert "Continue using" in content
    assert client.get(url("review-sign", system)).status_code == 403
    assert client.post(url("change-waive", system, notice)).status_code == 403
    assert b"Continue using" in client.get(url("review-detail", system, review)).content
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    for route in (overview, url("package-print", system, system.approved), url("review-list")):
        assert client.get(route).status_code == 404


def test_review_signing_requires_current_policy_and_independent_work(system, client):
    password = secrets.token_urlsafe(24)
    reviewer = person("reviewer")
    reviewer.set_password(password)
    reviewer.save(update_fields=["password"])
    client.force_login(reviewer)
    page = url("review-sign", system)
    shown = client.get(page).context["form"]
    fields = shown.initial | {
        "conclusion": "Continue use",
        "history_boundary": history_fields(reviewer, "eval", system.pk)["history_boundary"],
    }
    old_form = client.post(page, fields | {"confirm_password": password})
    assert "confirm_username" in old_form.context["form"].errors
    assert password.encode() not in old_form.content
    before_policy = signing_data(reviewer, password)
    SigningPolicy.objects.create(pk=1, revision=1, independent_kinds=["eval_review"])
    stale = client.post(page, fields | before_policy)
    assert "signing_policy_revision" in stale.context["form"].errors
    assert not system.reviews.exists()
    assert AuditEvent.objects.filter(action="signing.refused", actor=reviewer).count() == 2
    with pytest.raises(ValidationError, match="did not work"):
        sign(system)
    response = client.post(page, fields | signing_data(reviewer, password))
    review = system.reviews.get()
    assert response.url == url("review-detail", system, review)
    signature = review.sign_off
    assert signature.kind == "eval_review" and signature.origin == "web"
    assert signature.record_revision == fields["expected_revision"]
    assert signature.policy_revision == 1
    assert signature.signed_by == reviewer and signature.meaning == "reviewed"
    assert history.signed_review(review)["conclusion"] == "Continue use"


def test_system_revisions_show_field_changes_and_signatures_without_rewriting_packages(
    system, client
):
    owner = system.owner
    version = system.approved
    decision = version.decisions.get()
    before = record_history.read_history(owner, "eval", system.pk, kinds=("eval_release",))
    assert [s.id for s in before.signatures if s.kind == "eval_release"] == sorted(
        (decision.owner_sign_off_id, decision.quality_sign_off_id)
    )
    assert all(s.intact for s in before.signatures)
    assert before.signed_boundary and not before.since
    assert not before.incomplete

    n = before.revisions[-1].number
    history.set_interval(**args(system), review_months=6, reason="Check twice a year.")
    retire(system)
    result = record_history.read_history(owner, "eval", system.pk, kinds=("eval_release",))
    assert [entry.number for entry in result.since] == [n + 1, n + 2]
    assert result.since[0].reason == "Check twice a year."
    assert result.since[0].event_ids == (
        str(AuditEvent.objects.get(action="labeval.review_interval_changed").pk),
    )
    fields = {change.field: (change.before, change.after) for change in result.compare(n, n + 2)}
    assert fields["Review interval (months)"] == ("", "6")
    assert fields[f"Version {version.pk} · Status"] == ("Approved for use", "Retired")
    assert fields["Records location"] == ("", "Read-only scheduling archive")

    reader = person("history_exporter", "technical")
    client.force_login(reader)
    response = client.post(reverse("record_history:csv", args=["eval", system.pk]))
    assert response.status_code == 200
    csv = b"".join(response.streaming_content)
    assert b"Check twice a year." in csv
    assert b"private-name.txt" not in csv
    event = AuditEvent.objects.get(action="record_history.exported")
    assert event.actor == reader and event.after["sha256"] == hashlib.sha256(csv).hexdigest()
    assert record_history.read_history(reader, "eval", system.pk).boundary == result.boundary

    archive = client.get(url("package-archive", system, version))
    data = b"".join(archive.streaming_content)
    with ZipFile(BytesIO(data)) as bundle:
        for signature in (decision.owner_sign_off, decision.quality_sign_off):
            assert bundle.read(f"signatures/{signature.pk}.json") == signature.content.encode()
    assert record_history.read_history(reader, "eval", system.pk).boundary == result.boundary


def test_existing_system_requires_reason_and_append_with_the_action(system):
    old = record_history.read_history(system.owner, "eval", system.pk)
    with pytest.raises(ValidationError) as error:
        change(system, reason=" ")
    assert "reason" in error.value.message_dict
    assert not system.notices.exists()
    assert record_history.read_history(system.owner, "eval", system.pk).boundary == old.boundary

    notice = change(system, reason="Compare date headings.")
    result = record_history.read_history(system.owner, "eval", system.pk)
    entry = result.revisions[-1]
    assert entry.number == old.revisions[-1].number + 1
    assert entry.reason == "Compare date headings."
    assert entry.reason == AuditEvent.objects.get(pk=entry.event_ids[0]).reason
    assert (
        next(
            c for c in entry.changes if c.field == f"Change notice {notice.pk} · Effect on use"
        ).after
        == "Order of days"
    )


def test_risk_history_follows_current_register_access(system, client):
    level = system.approved.risk_level
    register.retire_risk_level(
        actor=system.owner, pk=level.pk, reason="Use the revised definitions."
    )
    reader = person("risk_reader", "technical")
    detail = reverse("record_history:detail", args=["eval-risk", level.pk])
    client.force_login(reader)
    assert detail.encode() in client.get(url("risk-list")).content
    assert b"Use the revised definitions." in client.get(detail).content
    past = record_history.read_history(reader, "eval-risk", level.pk)
    status = next(c for c in past.compare(1, 2) if c.field == "Status")
    assert (status.before, status.after) == ("Active", "Retired")
    assert RecordRevision.objects.filter(family="eval-risk", record_id=level.pk).count() == 2

    reader.groups.clear()
    with pytest.raises(PermissionDenied):
        record_history.read_history(reader, "eval-risk", level.pk)
    assert client.get(detail).status_code == 403
    client.force_login(system.owner)
    LabModule.objects.filter(key="labeval").update(is_enabled=False)
    assert client.get(detail).status_code == 404


def test_legacy_requirement_change_shows_only_the_values_recorded(system):
    owner = system.owner
    plan = system.approved.plans.get()
    requirement = plan.requirements.get()
    with transaction.atomic():
        event = record_event(
            actor=owner,
            action="labeval.requirement_edited",
            obj=system,
            before={
                "plan_id": plan.pk,
                "requirement": {"id": requirement.pk, "description": "List weekdays"},
            },
            after={
                "plan_id": plan.pk,
                "requirement": {
                    "id": requirement.pk,
                    "description": "Include weekends",
                    "unrelated": "Discard this key",
                },
            },
            reason="The duty rota spans all seven days.",
        )
    past = record_history.read_history(owner, "eval", system.pk, kinds=("eval_plan",))
    earlier = next(entry for entry in past.entries if entry.event_ids == (str(event.pk),))
    assert earlier.number is None and earlier.partial and past.incomplete
    assert earlier in past.since
    assert earlier.reason == event.reason
    assert earlier.changes == (
        record_history.Change(
            f"Requirement {requirement.pk} · Description", "List weekdays", "Include weekends"
        ),
    )


def test_owner_history_keeps_account_identity_when_a_username_is_reused(system):
    owner = system.owner
    old_name = owner.username
    old = record_history.read_history(owner, "eval", system.pk)
    owner.username = "renamed_owner"
    owner.save(update_fields=["username"])
    assert record_history.read_history(owner, "eval", system.pk).boundary == old.boundary

    replacement = person("replacement_owner", "technical")
    replacement.username = old_name
    replacement.save(update_fields=["username"])
    register.change_owner(**args(system), owner=replacement, reason="Transfer the duty schedule.")
    past = record_history.read_history(owner, "eval", system.pk)
    change = next(c for c in past.revisions[-1].changes if c.field == "Owner")
    assert change.before == f"{old_name} · Account {owner.pk}"
    assert change.after == f"{old_name} · Account {replacement.pk}"
