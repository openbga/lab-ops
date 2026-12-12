"""Administrator changes, including the country and coverage lists, in one audited save."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import hold_actor
from accounts.roles import require_role
from core.addresses import PostalAddress
from core.audit import record_event
from core.countries import COUNTRIES

from .models import PerformingLaboratory, Region, RegionCountry, hold_locations

ADDRESS_FIELDS = tuple(field.name for field in PostalAddress._meta.fields)
COUNTRY_NAMES = dict(COUNTRIES)


def _begin(actor, model, pk, expected_revision, reason):
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied
    require_role(actor, "admin")
    hold_locations(exclusive=True)
    if pk is None:
        return actor, model(), ""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    current = model.objects.select_for_update(no_key=True).get(pk=pk)
    if expected_revision != current.revision:
        raise ValidationError("This record changed. Reload and review the current details.")
    return actor, current, reason


def _snapshot(obj):
    values = {f.attname: getattr(obj, f.attname) for f in obj._meta.fields}
    if isinstance(obj, Region):
        values["countries"] = list(obj.countries.values_list("country", flat=True))
    else:
        values["regions"] = list(obj.regions.order_by("pk").values_list("pk", flat=True))
    return values


def _record(actor, obj, before, reason):
    after = _snapshot(obj)
    if before:
        if before == after:
            raise ValidationError("Change at least one detail before saving.")
        obj.revision += 1
        obj.save(update_fields=["revision"])
        after["revision"] = obj.revision
    kind = "region" if isinstance(obj, Region) else "performing_laboratory"
    record_event(
        actor=actor,
        action=f"{kind}.{'updated' if before else 'created'}",
        obj=obj,
        before=before,
        after=after,
        reason=reason,
    )
    return obj


@transaction.atomic
def save_region(
    *, actor, name, countries, is_active=True, region_id=None, expected_revision=None, reason=""
):
    actor, region, reason = _begin(actor, Region, region_id, expected_revision, reason)
    before = _snapshot(region) if region.pk else {}
    region.name = name.strip()
    region.is_active = is_active
    region.full_clean()
    codes = set(countries)
    if codes - COUNTRY_NAMES.keys():
        raise ValidationError({"countries": "Choose countries from the list."})
    if not region.is_active:
        if codes:
            raise ValidationError({"countries": "Remove all countries to deactivate the region."})
        if region.pk:
            lab = region.laboratories.first()
            if lab:
                raise ValidationError(
                    {"is_active": f"Remove this region from {lab.name}’s selected regions first."}
                )
    conflict = (
        RegionCountry.objects.filter(country__in=codes)
        .exclude(region_id=region.pk)
        .select_related("region")
        .first()
    )
    if conflict:
        raise ValidationError(
            {"countries": f"Remove {conflict} from {conflict.region.name} first."}
        )
    region.save()
    region.countries.exclude(country__in=codes).delete()
    RegionCountry.objects.bulk_create(
        RegionCountry(region=region, country=code)
        for code in sorted(codes - set(before.get("countries", ())))
    )
    return _record(actor, region, before, reason)


@transaction.atomic
def save_laboratory(
    *,
    actor,
    name,
    code,
    all_regions,
    regions,
    is_active=True,
    laboratory_id=None,
    expected_revision=None,
    reason="",
    **details,
):
    actor, lab, reason = _begin(
        actor, PerformingLaboratory, laboratory_id, expected_revision, reason
    )
    before = _snapshot(lab) if lab.pk else {}
    lab.name, lab.code = name.strip(), code.strip()
    lab.is_active, lab.all_regions = is_active, all_regions
    for key in (*ADDRESS_FIELDS, "timezone"):
        if key in details:
            setattr(lab, key, details[key].strip())
    lab.full_clean()
    ids = {region.pk for region in regions}
    if lab.all_regions and ids:
        raise ValidationError({"regions": "Clear the selection to serve all regions."})
    if not lab.all_regions and not ids:
        raise ValidationError({"regions": "Choose at least one region or serve all regions."})
    if Region.objects.filter(pk__in=ids, is_active=True).count() != len(ids):
        raise ValidationError({"regions": "Choose active regions."})
    if not lab.is_active:
        if lab.pk:
            team = lab.teams.filter(is_active=True).first()
            if team:
                raise ValidationError(
                    {"is_active": f"Move or deactivate the active team {team.name} first."}
                )
        if not PerformingLaboratory.objects.exclude(pk=lab.pk).filter(is_active=True).exists():
            raise ValidationError({"is_active": "Keep at least one laboratory active."})
    lab.save()
    lab.regions.set(ids)
    return _record(actor, lab, before, reason)
