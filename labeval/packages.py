"""Portable validation records. Export the signed release, including superseded evidence."""

from collections import defaultdict
from hashlib import file_digest, sha256
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.utils import timezone

from attachments import scanning
from attachments.inspection import KINDS
from core import signoffs
from core.audit import record_event

from . import release
from .common import lock_actor, lock_version
from .models import Requirement, SoftwareSystem, TestRun, ValidationEvidence


def package_versions(system):
    """Check all retained evidence, including corrected results, without loading blobs."""
    versions = list(system.versions.filter(approved_on__isnull=False))
    requirements = Requirement.objects.filter(
        plan__version__in=versions, evidence__isnull=False
    ).values_list("plan__version_id", "evidence_id")
    runs = TestRun.objects.filter(
        test__plan__version__in=versions, evidence__isnull=False
    ).values_list("test__plan__version_id", "evidence__pk")
    by_file = defaultdict(set)
    for version_id, file_id in requirements.union(runs):
        by_file[file_id].add(version_id)
    scans = defaultdict(list)
    files = ValidationEvidence.objects.filter(pk__in=by_file).only("pk")
    for file in scanning.with_scan_state(files):
        scan = scanning.state(file)
        for version_id in by_file[file.pk]:
            if scan not in scans[version_id]:
                scans[version_id].append(scan)
    for version in versions:
        version.file_scans = scans[version.pk]
        version.archive_available = all(scan.available for scan in version.file_scans)
    return versions


def _signatures(version, record):
    """The final decision and each plan have already been compared to the live record.
    Include superseded decisions, labelled separately, without substituting today's facts.
    """
    signatures = []
    by_id = {plan.sign_off_id: plan.sign_off for plan in version.plans.select_related("sign_off")}
    for plan in record["plans"]:
        signature = by_id[plan["sign_off"]]
        signatures.append((f"Plan revision {plan['number']}", signature))
    for decision in release.decisions(version):
        if not release.decision_holds(decision):
            raise ValidationError("A release signature could not be verified.")
        for role, signature in (
            ("System owner", decision.owner_sign_off),
            ("Quality", decision.quality_sign_off),
        ):
            if not signature:
                continue
            label = f"Decision {decision.pk} · {role} · {decision.get_outcome_display()}"
            if not decision.complete:
                label += " (incomplete)"
            signatures.append((label, signature))
    return signatures


def _prepare(record):
    """Cross-references in the printable report are derived exclusively from the signed facts."""
    actors = set()
    for plan in record["plans"]:
        tests = plan["testing"]["tests"]
        for req in plan["requirements"]:
            req["method_label"] = Requirement.Method(req["method"]).label
            req["tests"] = [t["id"] for t in tests if req["id"] in t["requirements"]]
        for test in tests:
            actors.add(test["created_by"])
            corrections = {r["corrects"]: r["id"] for r in test["runs"] if r["corrects"]}
            for run in test["runs"]:
                actors.add(run["ran_by"])
                run["corrected_by"] = corrections.get(run["id"])
    for issue in record["exceptions"]:
        actors.add(issue["created_by"])
        if issue["resolution"]:
            actors.add(issue["resolution"]["created_by"])
    for item in record["readiness"]:
        actors.add(item["created_by"])
        actors.update(a["created_by"] for a in item["answers"])
    return get_user_model().objects.filter(pk__in=actors).order_by("pk")


def _write(version, decision, output, archive=None):
    record = signoffs.signed(decision.owner_sign_off)["record"]
    signatures = _signatures(version, record)
    evidence = []
    manifest = []

    def add(path, data):
        archive.writestr(path, data)
        manifest.append(f"{sha256(data).hexdigest()}  {path}\n")

    for file, data in release.checked_files(record, report_only=archive is None):
        if file.extension not in KINDS or KINDS[file.extension].content_type != file.content_type:
            raise ValidationError("The evidence file type could not be verified.")
        path = f"files/{file.download_name}"
        evidence.append((file.pk, path, file.size, file.sha256, scanning.state(file)))
        if archive:
            add(path, data)
    report = render_to_string(
        "labeval/package.html",
        {
            "version": record["version"],
            "record": record,
            "decision": decision,
            "approved_on": version.approved_on,
            "retired_on": version.retired_on,
            "signatures": signatures,
            "files": evidence,
            "accounts": _prepare(record),
            "exported": timezone.now().isoformat(),
        },
    ).encode()
    if archive:
        add("report.html", report)
        for _, signature in signatures:
            add(f"signatures/{signature.pk}.json", signature.content.encode())
        archive.writestr("SHA256SUMS", "".join(manifest))
    else:
        output.write(report)
    return len(evidence)


@transaction.atomic
def export_package(output, *, actor, pk, version_pk, archive):
    """Write to a private temporary file, then audit its checksum before sending a byte.
    An export does not revise the system or invalidate a pending release signature.
    """
    actor = lock_actor(actor)
    system = get_object_or_404(SoftwareSystem.objects.select_for_update(), pk=pk)
    version = lock_version(system, version_pk)
    decision = release.approved_decision(version)
    if archive:
        with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=1) as bundle:
            count = _write(version, decision, output, bundle)
    else:
        count = _write(version, decision, output)
    output.seek(0)
    checksum = file_digest(output, "sha256").hexdigest()
    output.seek(0)
    record_event(
        actor=actor,
        obj=system,
        action="labeval.package_exported",
        after={
            "version_id": version.pk,
            "decision_id": decision.pk,
            "format": "zip" if archive else "html",
            "sha256": checksum,
            "files": count,
        },
    )
