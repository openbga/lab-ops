"""Reads of controlled documents. Every page, list and download of the module starts here: the
module must be on (404 otherwise, so its addresses do not exist while it is off) and the reader a
staff account with a laboratory role (403 otherwise).

Every staff role reads every document and the version in effect on it. The other versions (drafts,
versions in review, approved ones not yet in effect, withdrawn and retired ones) are read by
supervisors, who manage documents, and by the holders of the capability that approves the
document's type: what the laboratory no longer uses stays out of everyone else's way.
"""

from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from accounts.roles import ROLES, require_role
from core.modules import require_enabled

from . import services
from .models import Document, Version, VersionState

MODULE = services.MODULE


def staff_documents(user):
    require_role(user, *ROLES)
    require_enabled(MODULE)
    return Document.objects.all()


def in_effect(today):
    """Versions in effect on `today`: approved, effective from `today` or earlier, and not
    retired by then."""
    return Version.objects.filter(
        Q(retired_on__isnull=True) | Q(retired_on__gt=today),
        state=VersionState.APPROVED,
        effective_from__lte=today,
    )


def with_current(documents, today):
    """Annotate each document with its version in effect on `today` (current_id, current_label,
    current_from; None when there is none) and whether a version is in review
    (has_review)."""
    current = in_effect(today).filter(document=OuterRef("pk")).order_by("-effective_from", "-pk")
    return documents.annotate(
        current_id=Subquery(current.values("pk")[:1]),
        current_label=Subquery(current.values("label")[:1]),
        current_from=Subquery(current.values("effective_from")[:1]),
        has_review=Exists(
            Version.objects.filter(document=OuterRef("pk"), state=VersionState.IN_REVIEW)
        ),
    )


def not_retired(documents, today):
    return documents.filter(Q(retired_on__isnull=True) | Q(retired_on__gt=today))


def reads_every_version(user, document, types=None):
    """Whether `user` reads every version of `document`, not only the one in effect: a manager,
    or an approver of its type (`types`, services.approvable_types, when the caller has read
    them)."""
    if services.may_manage(user):
        return True
    types = services.approvable_types(user) if types is None else types
    return document.doc_type in types


def readable_version(user, version_id, today=None):
    """The version `user` may download, with its document, or Version.DoesNotExist (the view's
    404): the version in effect for every staff role, any version for those who read every
    version of its document."""
    today = today or timezone.localdate()
    documents = staff_documents(user)
    version = (
        Version.objects.select_related("document")
        .filter(pk=version_id, document__in=documents)
        .first()
    )
    if version is None:
        raise Version.DoesNotExist
    if version.status(today) == "effective" or reads_every_version(user, version.document):
        return version
    raise Version.DoesNotExist


def file_bytes(version):
    """The bytes of one version the caller has already authorized."""
    from .models import VersionFile

    data = VersionFile.objects.filter(version=version).values_list("data", flat=True).first()
    if data is None:
        raise Version.DoesNotExist
    return data
