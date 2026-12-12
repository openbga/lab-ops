"""The laboratory profile: the identity staff and clients see, its logo, its certificates and the
people it names as its security contact and its privacy contact.

Only admins edit profiles. Every change holds the actor, locks the laboratory and is audited
in the same transaction with the values before and after. Changes to contacts and edits or removals
of certificates, licences and accreditations also need a reason, kept with the audit event.

Certificates are listed as the laboratory recorded them, with their state on today's date.
Nothing is checked against a certificate and nothing here is a certification or accreditation
claim.
"""

import hashlib
import io
import os
import threading
from contextlib import contextmanager
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from PIL import Image, ImageFile, ImageOps

from accounts.acting import hold_actor, share_access
from accounts.roles import has_role, require_role, require_staff
from attachments import scanning
from attachments.downloads import checked_file_response
from locations.models import INITIAL_LABORATORY_ID, PerformingLaboratory

from .audit import record_event, snapshot
from .concurrency import check_original_state
from .lookups import role_holders
from .models import (
    MAX_LOGO_BYTES,
    AuditEvent,
    Lab,
    LabCertificate,
    LabCertificateFile,
    LabContact,
    LabLogo,
)

PROFILE_ROLES = ("admin",)
IDENTITY_FIELDS = (
    "address_line1",
    "address_line2",
    "country",
    "city",
    "state",
    "postal_code",
    "phone",
    "email",
    "website",
)
MAX_CERTIFICATES = 50
CERTIFICATE_END_WINDOW = timedelta(days=90)
# Pillow format name: stored content type. Other decoders are never tried.
LOGO_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg"}
LOGO_MODES = frozenset({"1", "L", "LA", "P", "RGB", "RGBA"})
MIN_LOGO_SIDE = 32
MAX_LOGO_SIDE = 2000
PROFILE_ACTIONS = (
    "lab.profile_changed",
    "lab.logo_changed",
    "lab.logo_removed",
    "lab.certificate_added",
    "lab.certificate_changed",
    "lab.certificate_removed",
    "lab.contact_changed",
)
CONTACT_FIELDS = ("name", "title", "email", "phone")
# state key: (label, status tone)
CERTIFICATE_STATES = {
    "current": ("Current", "success"),
    "not_yet_valid": ("Not yet valid", "info"),
    "expired": ("Expired", "warning"),
}


def can_manage(user):
    return has_role(user, *PROFILE_ROLES)


def _lock_lab(actor, laboratory_id):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_role(current, *PROFILE_ROLES)
    if not Lab.objects.exists():
        raise ValidationError("The laboratory is not set up yet. Run setup_lab first.")
    lab = (
        PerformingLaboratory.objects.select_for_update(no_key=True).filter(pk=laboratory_id).first()
    )
    if lab is None:
        raise ValidationError("This laboratory does not exist.")
    return current, lab


def _identity(lab):
    return {name: getattr(lab, name) for name in IDENTITY_FIELDS}


@transaction.atomic
def save_identity(*, actor, values, expected_state=None, laboratory_id=INITIAL_LABORATORY_ID):
    """Change the address and contact details. Returns (lab, changed)."""
    actor, lab = _lock_lab(actor, laboratory_id)
    check_original_state(lab, expected_state)
    before = _identity(lab)
    for name in IDENTITY_FIELDS:
        if name in values:
            setattr(lab, name, (values[name] or "").strip())
    after = _identity(lab)
    if after == before:
        return lab, False
    lab.full_clean()
    # The location editor can change the same address and checks this revision.
    lab.revision += 1
    lab.save(update_fields=[*IDENTITY_FIELDS, "revision"])
    record_event(actor=actor, action="lab.profile_changed", obj=lab, before=before, after=after)
    return lab, True


_STRICT_DECODING = threading.Lock()


@contextmanager
def _strict_decoding():
    """Have Pillow refuse truncated or damaged image data, whatever the process-wide setting.

    ImageFile.LOAD_TRUNCATED_IMAGES is process-wide and any library may set it, so the check
    pins it for the duration of one inspection.
    """
    with _STRICT_DECODING:
        tolerant = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        try:
            yield
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = tolerant


def inspect_logo(uploaded):
    """Field values for a LabLogo from an uploaded file. Raises ValidationError.

    The file is untrusted data: only the PNG and JPEG decoders are tried, the pixel size is
    bounded before decoding, and the image is decoded strictly and in full so a damaged file
    is refused here and not shown incomplete. It is then turned and converted the way a
    renderer would, so an image those steps reject is refused too. The stored content type comes
    from the decoded format, never from the upload's name or header. The bytes are kept as
    uploaded; the size recorded is the size as displayed, after any EXIF orientation.
    """
    name = os.path.basename(getattr(uploaded, "name", "") or "")[:255]
    if uploaded.size > MAX_LOGO_BYTES:
        raise ValidationError(f"The logo is larger than {MAX_LOGO_BYTES // 1024} KiB.")
    data = uploaded.read()
    if not data:
        raise ValidationError("The file is empty.")
    if len(data) > MAX_LOGO_BYTES:
        raise ValidationError(f"The logo is larger than {MAX_LOGO_BYTES // 1024} KiB.")
    try:
        with (
            _strict_decoding(),
            Image.open(io.BytesIO(data), formats=tuple(LOGO_FORMATS)) as image,
        ):
            image_format, mode = image.format, image.mode
            width, height = image.size
            sized = (
                MIN_LOGO_SIDE <= width <= MAX_LOGO_SIDE and MIN_LOGO_SIDE <= height <= MAX_LOGO_SIDE
            )
            if image_format in LOGO_FORMATS and sized and mode in LOGO_MODES:
                image.load()
                printed = ImageOps.exif_transpose(image) if "exif" in image.info else image
                printed.convert("RGBA")
                width, height = printed.size
    except Exception as exc:  # Pillow raises many types for damaged or oversized images
        raise ValidationError("Upload a PNG or JPEG image. This file could not be read.") from exc
    if image_format not in LOGO_FORMATS:  # for example a multi-picture JPEG
        raise ValidationError("Upload a PNG or JPEG image. This file could not be read.")
    if not sized:
        raise ValidationError(
            f"The logo is {width} × {height} pixels. Each side must be between "
            f"{MIN_LOGO_SIDE} and {MAX_LOGO_SIDE} pixels."
        )
    if mode not in LOGO_MODES:
        raise ValidationError("Save the logo as an RGB or greyscale image and upload it again.")
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "image": data,
        "content_type": LOGO_FORMATS[image_format],
        "width": width,
        "height": height,
        "size": len(data),
        "filename": name,
    }


def logo_facts(lab):
    """What identifies the laboratory's current logo, without its bytes; None when there is none."""
    if lab is None or lab.logo_id is None:
        return None
    return (
        LabLogo.objects.filter(pk=lab.logo_id)
        .values("sha256", "content_type", "width", "height")
        .first()
    )


def display_logo(lab):
    """Read the scan status with the image metadata, keeping it out of the audit facts."""
    if lab is None or lab.logo_id is None:
        return None
    return scanning.with_scan_state(LabLogo.objects.filter(pk=lab.logo_id)).first()


def logo_image(sha256):
    """Serve only available images that match their recorded size and hash."""
    logo = LabLogo.objects.with_image().filter(sha256=sha256).first()
    if logo is None:
        return None
    data = bytes(logo.image)
    try:
        scanning.require_available(logo, data)
    except scanning.IntegrityMismatch:
        return None
    return data, logo.content_type


@transaction.atomic
def set_logo(*, actor, uploaded, expected_state=None, laboratory_id=INITIAL_LABORATORY_ID):
    """Make an uploaded image the laboratory's logo. Returns (lab, changed).

    An image uploaded before is reused, so restoring an earlier logo adds no second copy.
    """
    actor, lab = _lock_lab(actor, laboratory_id)
    facts = inspect_logo(uploaded)
    check_original_state(lab, expected_state)
    # Different laboratories may upload the same file concurrently.
    logo, _ = LabLogo.objects.get_or_create(
        sha256=facts["sha256"], defaults={"uploaded_by": actor, **facts}
    )
    scanning.register(logo)
    if lab.logo_id == logo.pk:
        return lab, False
    before = logo_facts(lab) or {}
    lab.logo = logo
    lab.save(update_fields=["logo"])
    record_event(
        actor=actor, action="lab.logo_changed", obj=lab, before=before, after=logo_facts(lab)
    )
    return lab, True


@transaction.atomic
def remove_logo(*, actor, expected_state=None, laboratory_id=INITIAL_LABORATORY_ID):
    """Stop showing a logo. The image stays stored, so the profile history can still show it."""
    actor, lab = _lock_lab(actor, laboratory_id)
    check_original_state(lab, expected_state)
    if lab.logo_id is None:
        return lab, False
    before = logo_facts(lab)
    lab.logo = None
    lab.save(update_fields=["logo"])
    record_event(actor=actor, action="lab.logo_removed", obj=lab, before=before, after={})
    return lab, True


def certificate_owners():
    return role_holders()


def _file_facts(evidence):
    return {
        "size": evidence.size,
        "content_type": evidence.content_type,
        "sha256": evidence.sha256,
    }


def _certificate_facts(row):
    facts = snapshot(row)
    if row.evidence_id:
        facts["file"] = _file_facts(row.evidence)
    return facts


def _certificate_upload(files):
    from attachments.services import check_batch  # the client portal imports display_logo

    files = list(files)
    if len(files) > 1:
        raise ValidationError({"files": "Choose only one file."})
    try:
        # Reinspect the bytes under the current upload limits, even after form validation.
        return check_batch(files)[0] if files else None
    except ValidationError as exc:
        raise ValidationError({"files": exc.messages}) from exc


def _lock_certificate(lab, pk):
    row = lab.certificates.select_for_update().filter(pk=pk).first()
    if row is None:
        raise ValidationError("This certificate no longer exists.")
    return row


@transaction.atomic
def save_certificate(
    *,
    actor,
    instance,
    files=(),
    reason="",
    expected_state=None,
    laboratory_id=INITIAL_LABORATORY_ID,
):
    """Add or edit a certificate, licence or accreditation. Returns (certificate, changed)."""
    # Take both access gates in order before holding the actor or locking the laboratory.
    if instance.owner_id is not None:
        share_access([getattr(actor, "pk", None), instance.owner_id])
    actor, lab = _lock_lab(actor, laboratory_id)
    old = None
    if instance.pk is not None:
        old = _lock_certificate(lab, instance.pk)
        check_original_state(old, expected_state)
    else:
        check_original_state(lab, expected_state)
        if lab.certificates.count() >= MAX_CERTIFICATES:
            raise ValidationError(
                f"A laboratory can list at most {MAX_CERTIFICATES} certificates, licences "
                "and accreditations in total."
            )
    instance.laboratory = lab
    for name in ("authority", "program", "number"):
        setattr(instance, name, (getattr(instance, name) or "").strip())
    if instance.owner_id is not None and (not old or instance.owner_id != old.owner_id):
        owner = certificate_owners().filter(pk=instance.owner_id).first()
        if owner is None:
            raise ValidationError(
                {"owner": "Choose an active member of staff with a laboratory role."}
            )
        instance.owner = owner
    # An incoming instance cannot clear the evidence or reference a different stored file.
    instance.evidence = old.evidence if old else None
    instance.full_clean()
    upload = _certificate_upload(files)
    if upload and instance.evidence_id and upload.sha256 == instance.evidence.sha256:
        upload = None
    reason = (reason or "").strip()
    before = _certificate_facts(old) if old else {}
    if old:
        if not upload and _certificate_facts(instance) == before:
            return instance, False
        if not reason:
            raise ValidationError({"reason": "A reason is required."})
    if upload:
        instance.evidence = LabCertificateFile.objects.create(
            laboratory=lab,
            uploaded_by=actor,
            data=upload.data,
            extension=upload.extension,
            **_file_facts(upload),
        )
        scanning.register(instance.evidence)
    instance.save()
    record_event(
        actor=actor,
        action="lab.certificate_changed" if old else "lab.certificate_added",
        obj=instance,
        before=before,
        after=_certificate_facts(instance),
        reason=reason,
    )
    return instance, True


@transaction.atomic
def remove_certificate(
    *, actor, pk, reason="", expected_state=None, laboratory_id=INITIAL_LABORATORY_ID
):
    """Remove a certificate from the list and return what it held, which the audit event keeps."""
    actor, lab = _lock_lab(actor, laboratory_id)
    row = _lock_certificate(lab, pk)
    check_original_state(row, expected_state)
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    removed = _certificate_facts(row)
    record_event(
        actor=actor, action="lab.certificate_removed", obj=row, before=removed, reason=reason
    )
    row.delete()
    return removed


@transaction.atomic
def download_certificate(*, actor, laboratory_id, file_id):
    """Every staff role may read current and historical files on the selected profile."""
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_staff(actor)
    evidence = (
        LabCertificateFile.objects.defer(None)
        .filter(laboratory_id=laboratory_id, pk=file_id)
        .first()
    )
    if evidence is None:
        raise Http404("No such file.")
    response = checked_file_response(
        evidence,
        filename=f"laboratory-credential-{evidence.pk}.{evidence.extension}",
    )
    record_event(
        actor=actor,
        action="lab.certificate_file_downloaded",
        obj=evidence,
        after={"laboratory": evidence.laboratory_id, **_file_facts(evidence)},
    )
    return response


def certificate_state(certificate, on):
    """`current`, `not_yet_valid` or `expired` on a date. Both ends are inclusive and a date
    that is not recorded is no bound."""
    if certificate.valid_from and on < certificate.valid_from:
        return "not_yet_valid"
    if certificate.valid_until and on > certificate.valid_until:
        return "expired"
    return "current"


def certificate_end_condition(on, choice):
    """The Certificates panel's end-date filter, as of the laboratory day."""
    ending = Q(valid_until__lte=on + CERTIFICATE_END_WINDOW)
    if choice == "ending":
        return ending
    if choice == "expired":
        return Q(valid_until__lt=on)
    if choice == "ending-soon":
        return ending & Q(valid_until__gte=on)
    return Q()


def certificates_with_state(on, queryset=None, *, laboratory_id=INITIAL_LABORATORY_ID):
    """The certificates in list order, each with `state` on that date."""
    if queryset is None:
        queryset = LabCertificate.objects.all()
    rows = list(
        queryset.filter(laboratory_id=laboratory_id)
        .select_related("owner", "evidence")
        .defer("evidence__data")
    )
    for row in rows:
        row.state = certificate_state(row, on)
    return rows


def history(limit=20, *, laboratory_id=INITIAL_LABORATORY_ID):
    """Read ownership from the event itself, including when a certificate was removed."""
    laboratory = Q(object_type=PerformingLaboratory._meta.label_lower, object_id=str(laboratory_id))
    child = Q(before__laboratory=laboratory_id) | Q(after__laboratory=laboratory_id)
    if laboratory_id == INITIAL_LABORATORY_ID:
        # Events written before laboratory profiles always belonged to the starter.
        laboratory |= Q(object_type=Lab._meta.label_lower, object_id="1")
        child |= ~Q(before__has_key="laboratory") & ~Q(after__has_key="laboratory")
    records = Q(object_type__in=[LabContact._meta.label_lower, LabCertificate._meta.label_lower])
    return (
        AuditEvent.objects.filter(laboratory | (records & child), action__in=PROFILE_ACTIONS)
        .select_related("actor")
        .order_by("-occurred_at", "-id")[:limit]
    )


# The contacts Security settings and the profile list together; the laboratory director is listed
# on its own (director()).
CONTACT_KINDS = (LabContact.Kind.SECURITY, LabContact.Kind.PRIVACY)


def contacts(*, laboratory_id=INITIAL_LABORATORY_ID):
    """The security contact and the privacy contact, in that order. One never recorded is an
    unsaved LabContact with revision 0, whose fields are blank."""
    saved = LabContact.objects.filter(laboratory_id=laboratory_id, kind__in=CONTACT_KINDS)
    rows = {row.kind: row for row in saved}
    return [
        rows.get(kind) or LabContact(laboratory_id=laboratory_id, kind=kind)
        for kind in CONTACT_KINDS
    ]


def contact(kind, *, laboratory_id=INITIAL_LABORATORY_ID):
    """One contact, or an unsaved one with revision 0 and blank fields when never recorded."""
    keys = {"laboratory_id": laboratory_id, "kind": kind}
    return LabContact.objects.filter(**keys).first() or LabContact(**keys)


def director(*, laboratory_id=INITIAL_LABORATORY_ID):
    """The laboratory director the laboratory names (a contact like the others: the application
    checks nothing against it and it gives no account any right)."""
    return contact(LabContact.Kind.DIRECTOR, laboratory_id=laboratory_id)


def contact_values(contact):
    return {name: getattr(contact, name) for name in CONTACT_FIELDS}


@transaction.atomic
def save_contact(
    *,
    actor,
    kind,
    values,
    expected_revision,
    reason,
    laboratory_id=INITIAL_LABORATORY_ID,
    expected_state=None,
):
    """Record, change or clear one contact, with a reason. Returns (contact, changed).

    `expected_revision` is the contact's revision the form showed (0 for one never recorded): a
    change saved in between refuses this one. Blank fields clear the contact.
    """
    actor, lab = _lock_lab(actor, laboratory_id)
    if kind not in LabContact.Kind.values:
        raise ValueError(f"Unknown contact {kind!r}.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    contact = lab.contacts.select_for_update().filter(kind=kind).first()
    if contact is None:
        contact = LabContact(laboratory=lab, kind=kind)
    if expected_revision is None or contact.revision != expected_revision:
        raise ValidationError(
            f"The {contact.get_kind_display().lower()} was changed after you opened this form. "
            "Your input has been kept; reload and compare the current details before saving "
            "again."
        )
    check_original_state(contact, expected_state)
    before = contact_values(contact)
    for name in CONTACT_FIELDS:
        setattr(contact, name, " ".join((values.get(name) or "").split()))
    after = contact_values(contact)
    if after == before:
        return contact, False
    if not after["name"] and any(after.values()):
        raise ValidationError({"name": "Give the name of the person or office."})
    contact.full_clean(exclude=["revision"])
    contact.revision += 1
    contact.save()
    record_event(
        actor=actor,
        action="lab.contact_changed",
        obj=contact,
        before={"laboratory": lab.pk, "kind": kind, **before},
        after={"laboratory": lab.pk, "kind": kind, **after},
        reason=reason,
    )
    return contact, True
