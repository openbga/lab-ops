"""Changes to request forms.

Setup (admin role): templates, their fields, catalogs and their items. Each change locks the row,
rechecks its revision, requires a reason on an edit, and records an attributed audit event in the
same transaction (the worked example is clients.services).

Requests: `create_request_with_form` raises a request with a template's values in one
transaction; `correct_values` lets staff fill or correct them later. Values are checked here,
at the boundary, against the template's current fields and the actor: a portal account may
give only client fields, staff without `view_patient_information` no patient-information
field, and nobody a field of another template. Audit payloads and timeline events carry
template and field keys and value row ids, never values.
"""

import json
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, transaction
from django.db.models import F, Max
from django.forms.models import model_to_dict
from django.utils import timezone

from accounts.acting import acting_change, hold_actor
from accounts.roles import require_role, require_staff
from clients.models import Client, OrganizationType
from clients.portal import current_access
from core.audit import record_event, snapshot
from core.change_reasons import resolve_reason
from core.ids import whole_number
from core.models import AuditEvent
from core.modules import ModuleOff, lock_enabled
from documents.models import Document, DocumentType
from documents.services import MODULE as DOCUMENTS_MODULE
from jobs.locks import share_lock
from locations.models import hold_locations
from region_access.clients import staff_clients
from region_access.models import region_access_enabled

from . import definition, kinds
from .models import (
    CHOICE_KINDS,
    CLIENT_SEES,
    NO_VALUE_KINDS,
    Catalog,
    CatalogItem,
    FieldKind,
    FieldValue,
    FilledForm,
    PatientReason,
    RequestTemplate,
    TemplateField,
)
from .selectors import (
    is_portal_account,
    may_see_patient_information,
    offered_templates,
    reporting_fields,
)

SETUP_ROLE = "admin"
DETAILS_IN_FORM = "Details are in the form “{label}”."
STALE = "This changed after you opened it. Reload and review the current record."
TEMPLATE_FIELDS = (
    "name",
    "client_label",
    "description",
    "instructions",
    "icon",
    "category",
    "reporting_field",
    "offered_in_portal",
    "organization_types",
    "featured",
    "is_active",
)
FIELD_FIELDS = (
    "label",
    "help_text",
    "kind",
    "required",
    "choices",
    "whole_number",
    "min_value",
    "max_value",
    "catalog",
    "audience",
    "holds_patient_information",
    "copy_on_repeat",
    "is_active",
)
CATALOG_FIELDS = ("name", "description", "is_active")
ITEM_FIELDS = ("code", "name", "unit", "search_words", "max_quantity", "is_active")
_KEEP_INSTRUCTION = object()


def require_setup(user):
    require_role(user, SETUP_ROLE)


def _reason(reason):
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason


def _strip(obj, names):
    for name in names:
        value = getattr(obj, name)
        if isinstance(value, str):
            setattr(obj, name, value.strip())


def _save(obj, *, unique_message):
    try:
        with transaction.atomic():
            obj.full_clean(exclude=["revision", "position"], validate_constraints=True)
            obj.save()
    except IntegrityError:
        raise ValidationError(unique_message) from None


def _locked(model, pk, expected_revision):
    obj = model.objects.select_for_update().get(pk=pk)
    if expected_revision is not None and obj.revision != expected_revision:
        raise ValidationError(STALE)
    return obj


def _template_changed(template_id):
    """A field was added or changed: the template's revision moves on, so a request form opened
    before (portal or staff intake) is refused at submission rather than read under the new
    fields. Called with the template locked."""
    RequestTemplate.objects.filter(pk=template_id).update(revision=F("revision") + 1)


def _next_position(queryset):
    return (queryset.aggregate(top=Max("position"))["top"] or 0) + 10


def _move(actor, model, obj, siblings, direction, action):
    if direction not in ("up", "down"):
        raise ValidationError("Move it up or down.")
    # Among the rows of the same state: a list that hides inactive rows moves visibly.
    siblings = list(
        siblings.filter(is_active=obj.is_active).select_for_update().order_by("position", "pk")
    )
    index = next(i for i, sibling in enumerate(siblings) if sibling.pk == obj.pk)
    other = index - 1 if direction == "up" else index + 1
    if not 0 <= other < len(siblings):
        raise ValidationError(f"This is already the {'first' if direction == 'up' else 'last'}.")
    siblings[index], siblings[other] = siblings[other], siblings[index]
    for position, sibling in enumerate(siblings, start=1):
        if sibling.position != position * 10:
            model.objects.filter(pk=sibling.pk).update(position=position * 10)
    record_event(
        actor=actor,
        action=action,
        obj=obj,
        after={"direction": direction, "order": [sibling.pk for sibling in siblings]},
    )


# Templates -----------------------------------------------------------------------------------


def _organization_types(types):
    if not isinstance(types, (list, tuple)) or any(
        code not in OrganizationType.values for code in types
    ):
        raise ValidationError({"organization_types": "Choose valid organization types."})
    return sorted(set(types))


def _check_template(obj, *, previous=None):
    from taxonomy.models import RequestCategory

    obj.organization_types = _organization_types(obj.organization_types)
    category = RequestCategory.objects.get(pk=obj.category_id)
    if previous and previous.pk != category.pk and "privacy" in (previous.preset, category.preset):
        raise ValidationError({"category": "A form cannot move into or out of a privacy category."})
    if category.preset == "privacy" and obj.offered_in_portal:
        raise ValidationError({"offered_in_portal": "Privacy forms are for staff only."})
    if obj.reporting_field_id is not None and (
        category.preset == "privacy"
        or not reporting_fields(obj.pk).filter(pk=obj.reporting_field_id).exists()
    ):
        raise ValidationError(
            {
                "reporting_field": "Choose an active number field on this form that "
                "does not hold patient information."
            }
        )
    if category.parent_id is None:
        raise ValidationError({"category": "Choose a category, not a group."})
    if obj.is_active and not category.is_active:
        raise ValidationError({"category": "This category is inactive; choose an active one."})
    if obj.featured and not obj.offered_in_portal:
        raise ValidationError(
            {"featured": "Only a form offered in the portal can be on the portal menu."}
        )
    if obj.offered_in_portal and not category.client_may_raise:
        raise ValidationError(
            {
                "offered_in_portal": "Clients may not raise tickets in this category. Allow it "
                "in the category's setup, or keep this form for staff."
            }
        )


def template_state(obj, client_ids=None):
    """A template's audit snapshot: its own fields and the ids of the organizations it is
    offered to (model_to_dict cannot serialize the many-to-many)."""
    data = json.loads(json.dumps(model_to_dict(obj, exclude=["clients"]), cls=DjangoJSONEncoder))
    if client_ids is None:
        client_ids = obj.clients.values_list("pk", flat=True) if obj.pk else []
    data["clients"] = sorted(client_ids)
    return data


def _client_ids(actor, clients, previous=()):
    """Check both additions and removals of named organizations."""
    chosen = {getattr(client, "pk", client) for client in clients or ()}
    needed = chosen.union(previous)
    if needed and staff_clients(actor).filter(pk__in=needed).count() != len(needed):
        raise ValidationError({"clients": "Choose only organizations you can open."})
    return sorted(chosen)


def _template_admin(actor):
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    require_setup(current)
    return current


def _instruction_id(instruction, *, allow_dormant=False):
    if instruction is None:
        return None
    document_id = getattr(instruction, "pk", instruction)
    # Setup holds the template (if any) first. Document writers hold the switch before the
    # document and never lock templates, so a retirement or module switch is ordered here.
    try:
        lock_enabled(DOCUMENTS_MODULE)
    except ModuleOff:
        if allow_dormant:
            return None
        raise ValidationError({"instruction": "The controlled documents module is off."}) from None
    chosen = (
        Document.objects.select_for_update(no_key=True)
        .filter(pk=document_id, doc_type=DocumentType.CLIENT_INSTRUCTION, retired_on__isnull=True)
        .values_list("pk", flat=True)
        .first()
    )
    if chosen is None and not allow_dormant:
        raise ValidationError(
            {"instruction": "Choose a client instruction without a retirement date."}
        )
    return chosen


@transaction.atomic
def create_template(*, actor, key, reason="", clients=(), instruction=None, **data):
    actor = _template_admin(actor)
    obj = RequestTemplate(
        key=key,
        instruction_id=_instruction_id(instruction),
        **{k: v for k, v in data.items() if k in TEMPLATE_FIELDS},
    )
    _strip(obj, ("name", "client_label", "description", "instructions"))
    _check_template(obj)
    obj.position = _next_position(RequestTemplate.objects.all())
    _save(obj, unique_message={"key": "A form with this key or name exists."})
    obj.clients.set(_client_ids(actor, clients))
    record_event(
        actor=actor,
        action="request_form.created",
        obj=obj,
        after=template_state(obj),
        reason=(reason or "").strip(),
    )
    return obj


@transaction.atomic
def update_template(
    *,
    actor,
    template_id,
    expected_revision,
    reason,
    clients=None,
    instruction=_KEEP_INSTRUCTION,
    **data,
):
    """Omit either audience list to keep it, or pass [] to clear it. Both lists empty
    means everyone. Omit `instruction` to preserve it or pass None to clear it."""
    actor = _template_admin(actor)
    reason = _reason(reason)
    obj = _locked(RequestTemplate, template_id, expected_revision)
    before = template_state(obj)
    previous = obj.category
    for name in TEMPLATE_FIELDS:
        if name in data:
            setattr(obj, name, data[name])
    if (
        instruction is not _KEEP_INSTRUCTION
        and getattr(instruction, "pk", instruction) != obj.instruction_id
    ):
        obj.instruction_id = _instruction_id(instruction)
    _strip(obj, ("name", "client_label", "description", "instructions"))
    _check_template(obj, previous=previous)
    client_ids = (
        before["clients"] if clients is None else _client_ids(actor, clients, before["clients"])
    )
    if template_state(obj, client_ids) == before:
        raise ValidationError("Nothing changed.")
    obj.revision += 1
    _save(obj, unique_message={"name": "A form with this name exists."})
    obj.clients.set(client_ids)
    record_event(
        actor=actor,
        action="request_form.updated",
        obj=obj,
        before=before,
        after=template_state(obj),
        reason=reason,
    )
    return obj


@transaction.atomic
def clone_template(*, actor, template_id, key, name, reason="", instruction=_KEEP_INSTRUCTION):
    """Copy a form with all its fields (inactive ones too, keys kept) under a new key and name.
    The copy is active and offered like the original, but not on the service menu; its requests
    and history are its own. If omitted, the instruction is copied only if still selectable."""
    actor = _template_admin(actor)
    source = RequestTemplate.objects.select_for_update().get(pk=template_id)
    if instruction is _KEEP_INSTRUCTION:
        instruction_id = _instruction_id(source.instruction_id, allow_dormant=True)
    else:
        instruction_id = _instruction_id(instruction)
    copy = RequestTemplate(
        key=key,
        name=(name or "").strip(),
        client_label="",
        description=source.description,
        instructions=source.instructions,
        instruction_id=instruction_id,
        icon=source.icon,
        category=source.category,
        offered_in_portal=source.offered_in_portal and source.category.client_may_raise,
        organization_types=_organization_types(source.organization_types),
        featured=False,
        position=_next_position(RequestTemplate.objects.all()),
    )
    _save(copy, unique_message={"key": "A form with this key or name exists."})
    copy.clients.set(_client_ids(actor, source.clients.values_list("pk", flat=True)))
    for field in source.fields.order_by("position", "pk"):
        field.pk = None
        field.template = copy
        field.revision = 1
        field.save(force_insert=True)
        record_event(
            actor=actor,
            action="request_form_field.created",
            obj=field,
            after=snapshot(field),
            reason=f"Copied with the form “{source.name}”.",
        )
    record_event(
        actor=actor,
        action="request_form.created",
        obj=copy,
        after={**template_state(copy), "copied_from": source.key},
        reason=(reason or "").strip() or f"Copied from “{source.name}”.",
    )
    return copy


@transaction.atomic
def move_template(*, actor, template_id, direction):
    require_setup(actor)
    obj = RequestTemplate.objects.select_for_update().get(pk=template_id)
    _move(
        actor,
        RequestTemplate,
        obj,
        RequestTemplate.objects.all(),
        direction,
        "request_form.reordered",
    )
    return obj


# Fields --------------------------------------------------------------------------------------


def _clean_choices(choices):
    out, seen = [], set()
    for choice in choices or []:
        choice = (choice or "").strip()
        if choice and choice.casefold() not in seen:
            seen.add(choice.casefold())
            out.append(choice)
    return out


def _check_field(obj):
    kind = obj.kind
    if kind in NO_VALUE_KINDS:  # a heading asks nothing
        obj.required = obj.holds_patient_information = obj.copy_on_repeat = False
    obj.choices = _clean_choices(obj.choices) if kind in CHOICE_KINDS else []
    if kind == FieldKind.CHOICE and len(obj.choices) < 2:
        raise ValidationError({"choices": "Give at least two options, one per line."})
    if kind == FieldKind.MULTIPLE_CHOICE and not obj.choices:
        raise ValidationError({"choices": "Give the options, one per line."})
    if any(len(choice) > 120 for choice in obj.choices):
        raise ValidationError({"choices": "Keep each option to 120 characters."})
    if kind == FieldKind.ITEMS:
        if obj.catalog is None:
            raise ValidationError({"catalog": "Choose the catalog clients pick items from."})
        if obj.is_active and not obj.catalog.is_active:
            raise ValidationError({"catalog": "This catalog is inactive."})
    else:
        obj.catalog = None
    if kind != FieldKind.NUMBER:
        obj.min_value = obj.max_value = None
        obj.whole_number = True
    if kind == FieldKind.CONFIRMATION:
        obj.required = True  # a confirmation exists to be ticked
    if obj.min_value is not None and obj.max_value is not None and obj.min_value > obj.max_value:
        raise ValidationError({"max_value": "The highest value must not be below the lowest."})


def _check_approval_fields(obj, template):
    from approvals.models import Step

    incompatible = {
        "is_active": not obj.is_active,
        "kind": obj.kind != FieldKind.NUMBER,
        "holds_patient_information": obj.holds_patient_information,
    }
    if template.reporting_field_id == obj.pk and any(incompatible.values()):
        raise ValidationError(
            {
                name: "First edit the ticket form and choose No totals or another number field "
                "for approval totals."
                for name, invalid in incompatible.items()
                if invalid
            }
        )
    incompatible["audience"] = obj.audience not in CLIENT_SEES
    errors = {
        name: "First remove this amount field from the active client approval step."
        for name, invalid in incompatible.items()
        if invalid
    }
    if errors and Step.objects.filter(active=True, client_approval=True, amount_field=obj).exists():
        raise ValidationError(errors)


@transaction.atomic
def create_field(*, actor, template_id, key, reason="", **data):
    require_setup(actor)
    template = RequestTemplate.objects.select_for_update().get(pk=template_id)
    obj = TemplateField(
        template=template, key=key, **{k: v for k, v in data.items() if k in FIELD_FIELDS}
    )
    _strip(obj, ("label", "help_text"))
    _check_field(obj)
    obj.position = _next_position(template.fields.all())
    _save(obj, unique_message={"key": "This form already has a field with this key."})
    _template_changed(template.pk)
    record_event(
        actor=actor,
        action="request_form_field.created",
        obj=obj,
        after=snapshot(obj),
        reason=(reason or "").strip(),
    )
    return obj


@transaction.atomic
def update_field(*, actor, field_id, expected_revision, reason, **data):
    require_setup(actor)
    reason = _reason(reason)
    template_id = TemplateField.objects.values_list("template_id", flat=True).get(pk=field_id)
    template = RequestTemplate.objects.select_for_update().get(pk=template_id)
    obj = _locked(TemplateField, field_id, expected_revision)
    before = snapshot(obj)
    old_kind = obj.kind
    for name in FIELD_FIELDS:
        if name in data:
            setattr(obj, name, data[name])
    _strip(obj, ("label", "help_text"))
    if obj.kind != old_kind and obj.values.exists():
        raise ValidationError(
            {
                "kind": "Tickets already hold values of this field, so its type stays. Add a "
                "new field and make this one inactive."
            }
        )
    if (
        before["holds_patient_information"]
        and not obj.holds_patient_information
        and obj.values.exists()
    ):
        raise ValidationError(
            {
                "holds_patient_information": "Tickets already hold values of this field as "
                "patient information, so the mark stays. Add a new field if the laboratory "
                "decided it no longer needs patient information."
            }
        )
    _check_field(obj)
    _check_approval_fields(obj, template)
    after = snapshot(obj)
    if after == before:
        raise ValidationError("Nothing changed.")
    obj.revision += 1
    _save(obj, unique_message="This form already has a field with this key.")
    _template_changed(template_id)
    record_event(
        actor=actor,
        action="request_form_field.updated",
        obj=obj,
        before=before,
        after=snapshot(obj),
        reason=reason,
    )
    return obj


@transaction.atomic
def move_field(*, actor, field_id, direction):
    require_setup(actor)
    obj = TemplateField.objects.select_for_update().get(pk=field_id)
    _move(
        actor,
        TemplateField,
        obj,
        TemplateField.objects.filter(template_id=obj.template_id),
        direction,
        "request_form_field.reordered",
    )
    return obj


# Catalogs ------------------------------------------------------------------------------------


def _catalog_state(catalog, client_ids):
    return {**model_to_dict(catalog, exclude=["clients"]), "clients": client_ids}


def _catalog_client_ids(actor, clients, previous=()):
    invalid = ValidationError({"clients": "Choose active organizations you can open."})
    if isinstance(clients, (str, bytes, dict)):
        raise invalid
    try:
        chosen = {whole_number(getattr(client, "pk", client)) for client in clients}
    except TypeError:
        raise invalid from None
    if any(pk is None or not 0 < pk < 2**63 for pk in chosen):
        raise invalid
    needed = chosen.union(previous)
    if not needed:
        return []
    if region_access_enabled():
        hold_locations()
    scope = staff_clients(actor).filter(pk__in=needed)
    if scope.count() != len(needed):
        raise invalid
    # Catalog, then client rows, as in form intake. Recheck active status and directory scope
    # after waiting for an organization or any of its sites to finish changing.
    share_lock(Client, needed)
    available = dict(scope.values_list("pk", "is_active"))
    if available.keys() != needed or any(not available[pk] for pk in chosen.difference(previous)):
        raise invalid
    return sorted(chosen)


@transaction.atomic
def create_catalog(*, actor, key, reason="", clients=(), **data):
    actor = _template_admin(actor)
    client_ids = _catalog_client_ids(actor, clients)
    obj = Catalog(key=key, **{k: v for k, v in data.items() if k in CATALOG_FIELDS})
    _strip(obj, ("name", "description"))
    _save(obj, unique_message={"key": "A catalog with this key or name exists."})
    obj.clients.set(client_ids)
    record_event(
        actor=actor,
        action="catalog.created",
        obj=obj,
        after=_catalog_state(obj, client_ids),
        reason=(reason or "").strip(),
    )
    return obj


@transaction.atomic
def update_catalog(*, actor, catalog_id, expected_revision, reason, clients=None, **data):
    """Keep the organization list when omitted. An empty list opens it to everyone."""
    actor = _template_admin(actor)
    reason = _reason(reason)
    if expected_revision is None:
        raise ValidationError(STALE)
    obj = _locked(Catalog, catalog_id, expected_revision)
    previous_clients = sorted(obj.clients.values_list("pk", flat=True))
    before = _catalog_state(obj, previous_clients)
    client_ids = (
        previous_clients
        if clients is None
        else _catalog_client_ids(actor, clients, previous_clients)
    )
    for name in CATALOG_FIELDS:
        if name in data:
            setattr(obj, name, data[name])
    _strip(obj, ("name", "description"))
    after = _catalog_state(obj, client_ids)
    if after == before:
        raise ValidationError("Nothing changed.")
    obj.revision += 1
    _save(obj, unique_message={"name": "A catalog with this name exists."})
    if client_ids != previous_clients:
        obj.clients.set(client_ids)
    after["revision"] = obj.revision
    record_event(
        actor=actor,
        action="catalog.updated",
        obj=obj,
        before=before,
        after=after,
        reason=reason,
    )
    return obj


@transaction.atomic
def create_item(*, actor, catalog_id, reason="", **data):
    require_setup(actor)
    catalog = Catalog.objects.select_for_update().get(pk=catalog_id)
    obj = CatalogItem(catalog=catalog, **{k: v for k, v in data.items() if k in ITEM_FIELDS})
    _strip(obj, ("code", "name", "unit", "search_words"))
    obj.position = _next_position(catalog.items.all())
    _save(obj, unique_message={"code": "This catalog already has an item with this code."})
    record_event(
        actor=actor,
        action="catalog_item.created",
        obj=obj,
        after=snapshot(obj),
        reason=(reason or "").strip(),
    )
    return obj


@transaction.atomic
def update_item(*, actor, item_id, expected_revision, reason, **data):
    require_setup(actor)
    reason = _reason(reason)
    catalog_id = CatalogItem.objects.values_list("catalog_id", flat=True).get(pk=item_id)
    Catalog.objects.select_for_update().get(pk=catalog_id)  # catalog, then item (definition.lock)
    obj = _locked(CatalogItem, item_id, expected_revision)
    before = snapshot(obj)
    for name in ITEM_FIELDS:
        if name in data:
            setattr(obj, name, data[name])
    _strip(obj, ("code", "name", "unit", "search_words"))
    if snapshot(obj) == before:
        raise ValidationError("Nothing changed.")
    obj.revision += 1
    _save(obj, unique_message={"code": "This catalog already has an item with this code."})
    record_event(
        actor=actor,
        action="catalog_item.updated",
        obj=obj,
        before=before,
        after=snapshot(obj),
        reason=reason,
    )
    return obj


@transaction.atomic
def move_item(*, actor, item_id, direction):
    require_setup(actor)
    obj = CatalogItem.objects.select_for_update().get(pk=item_id)
    _move(
        actor,
        CatalogItem,
        obj,
        CatalogItem.objects.filter(catalog_id=obj.catalog_id),
        direction,
        "catalog_item.reordered",
    )
    return obj


# Values on requests --------------------------------------------------------------------------


def _check_keys(values, allowed, defn):
    """Refuse a key the actor may not fill on this form. Says which key, never its value."""
    unknown = sorted(set(values) - set(allowed))
    if not unknown:
        return
    if set(unknown) <= {template_field.key for template_field in defn.fields}:
        raise PermissionDenied("A field of this form is not yours to fill.")
    raise ValidationError(f"This form has no field {unknown[0]!r}.")


RETIRED_CATALOG = "This list takes no new orders: its catalog is retired."


def _refuse_retired_catalogs(defn, values):
    """An item list whose catalog is retired is not on new requests: an order through it is
    refused (an empty one is ignored), whoever sends it."""
    for key in defn.retired_catalog_keys() & set(values):
        if values.pop(key):
            raise ValidationError({key: RETIRED_CATALOG})


HIDDEN_REQUIRED = (
    "This form has a required field for patient information, which only staff with “Can view "
    "patient information” fill. Tick “Some required details are not known yet”: the ticket "
    "page then shows it as still needed."
)


def validate_values(
    defn, actor, values, *, enforce_required=True, new_request=True, current=None, client_id=None
):
    """Check `values` (field key -> cleaned value) against the fields of the definition `defn`
    (request_forms.definition.read) this actor may fill. Returns [(field, JSON value or None)]
    in field order, and the keys of required fields left empty. Raises ValidationError keyed by
    field key. The fields returned are the definition's own objects, so what is stored is what
    was compared.

    On a new request, a required patient-information field that this staff account cannot fill
    counts as left empty: refused unless required details may stay unknown. On a correction
    `current` holds the ticket's locked answers by field id."""
    if is_portal_account(actor):
        client_id = actor.client_id
    if new_request and not defn.catalogs_offered_to(client_id):
        raise ValidationError(NOT_OFFERED, code="not_offered")
    fields = defn.fillable(actor, new_request=new_request)
    by_key = {template_field.key: template_field for template_field in fields}
    values = dict(values or {})
    if new_request:
        _refuse_retired_catalogs(defn, values)
    _check_keys(values, by_key, defn)
    errors, out, missing = {}, [], []
    for template_field in fields:
        items = None
        if template_field.kind == FieldKind.ITEMS:
            choices = (
                defn.orderable_items(template_field)
                if new_request
                else defn.correction_items(
                    template_field, client_id, (current or {}).get(template_field.pk)
                )
            )
            items = {item.pk: item for item in choices}
        try:
            stored = kinds.normalize(
                template_field,
                values.get(template_field.key),
                items=items,
            )
            # Distinct keys such as 1 and "1" must not bypass a retained quantity limit.
            if items and stored and len(kinds.item_ids(stored)) != len(stored):
                raise ValidationError("Give one quantity per item.")
        except ValidationError as exc:
            errors[template_field.key] = exc.messages
            continue
        if stored is None and template_field.required:
            if enforce_required:
                errors[template_field.key] = (
                    ["Tick the box to confirm."]
                    if template_field.kind == FieldKind.CONFIRMATION
                    else ["This field is required."]
                )
                continue
            missing.append(template_field.key)
        out.append((template_field, stored))
    if new_request:
        hidden = [template_field.key for template_field in defn.hidden_required(actor)]
        if hidden and enforce_required:
            errors["details_not_known"] = [HIDDEN_REQUIRED]
        missing.extend(hidden)
    if errors:
        raise ValidationError(errors)
    return out, missing


def _copy(template_field):
    return {
        "field": template_field,
        "key": template_field.key,
        "label": template_field.label,
        "kind": template_field.kind,
        "audience": template_field.audience,
        "holds_patient_information": template_field.holds_patient_information,
        "position": template_field.position,
    }


FORM_RETIRED = "This form is no longer used, so nothing was saved. Choose a form again."
FORM_CHANGED = (
    "This form changed after the page was opened, so nothing was saved. Check the form as it is "
    "now and send it again."
)


NOT_OFFERED = (
    "This form is offered only to selected organizations, and the ticket's organization is not "
    "one of them, so nothing was saved. Choose another form, or the organization the form is for."
)


class OfferWithdrawn(PermissionDenied):
    """The portal account no longer has access to the requested form."""


def offered_to(template, client):
    """Check the current audience and organization type, even for old model instances."""
    return offered_templates(getattr(client, "pk", client)).filter(pk=template.pk).exists()


def offered_in(defn, client):
    """Match the signed audience against the organization's current directory record."""
    from .selectors import ANY_ORGANIZATION

    client_id = getattr(client, "pk", client)
    if not defn.catalogs_offered_to(client_id):
        return False
    if client is ANY_ORGANIZATION or (not defn.client_ids and not defn.organization_types):
        return True
    if not client_id:
        return False
    if client_id in defn.client_ids:
        return True
    return Client.objects.filter(
        pk=client_id, organization_type__in=defn.organization_types
    ).exists()


def offered_in_portal(defn, user):
    """selectors.portal_templates for one form, from a definition: a portal page checks it on
    the reading it draws, so it never shows a form the account is no longer offered."""
    template, category = defn.template, defn.category
    return bool(
        is_portal_account(user)
        and user.is_active
        and template.is_active
        and category.preset != "privacy"
        and template.offered_in_portal
        and category.is_active
        and category.client_may_raise
        and category.parent_id
        and category.parent.is_active
        and offered_in(defn, user.client_id)
    )


def _correction_definition(filled, expected_definition, kept_rows):
    """The definition of a correction of `filled`, read once and locked for the caller's
    transaction (definition.read_for_correction, with the item rows the page drew), if it is the
    one the page was drawn from (`expected_definition`); FORM_CHANGED otherwise (reviews 5 to
    8). The comparison, the validation and the values written all use this one object."""
    defn = definition.read_for_correction(filled, rows=kept_rows, for_write=True)
    if not defn.matches(expected_definition):
        raise ValidationError(FORM_CHANGED, code="form_changed")
    return defn


def is_form_changed(exc):
    """Whether a ValidationError is the refusal of a form changed or retired since the page was
    drawn. The page then draws a fresh form from a new reading, with nothing that was typed,
    after checking the form is still offered to the account (reviews 6 and 7)."""
    return any(
        getattr(error, "code", None) in {"form_changed", "form_retired"}
        for error in getattr(exc, "error_list", None) or [exc]
    )


def _usable_definition(actor, template, details_not_known, expected_definition, locked=None):
    """The definition, locked, if this actor may raise a request with the form and it is still
    the one the page was drawn from: a retired or changed form is refused, never read under
    other fields, catalogs or category settings (reviews 3, 5 and 6). A portal account may use
    only the forms offered to it; staff, only for a request of an organization the form is
    offered to (`_check_offer`, once the request has its organization). `locked`: the reading
    staff intake took for writing before the request was created (lock_for_intake), used as it
    is: the locks it holds keep it current to the commit, so the form is read once."""
    portal = is_portal_account(actor)
    if portal and details_not_known:
        raise PermissionDenied("Clients fill every required field.")
    if not portal:
        require_staff(actor)
    if locked is None:
        defn = definition.read(template, for_write=True)
    elif locked.for_write and locked.template.pk == getattr(template, "pk", template):
        defn = locked
    else:
        raise RuntimeError("Values are stored from the form's definition read for writing.")
    if defn.category.preset == "privacy":
        from privacy.permissions import lock_worker

        lock_worker(actor)
    if not defn.template.is_active:
        raise ValidationError(FORM_RETIRED, code="form_retired")
    if not defn.matches(expected_definition):
        raise ValidationError(FORM_CHANGED, code="form_changed")
    if portal and not offered_in_portal(defn, actor):
        raise OfferWithdrawn("This form is not offered to your organization.")
    return defn


def _check_offer(defn, request):
    """Recheck after desk intake locks the ticket's organization. Its type may have
    changed since the picker or even the first portal check."""
    if not offered_in(defn, request.client_id):
        raise ValidationError(NOT_OFFERED, code="not_offered")


def _record_answers(*, actor, obj, action, **data):
    # The audit event binds all immutable values written in this one revision.
    event = record_event(actor=actor, obj=obj, action=action, **data)
    if (
        not event
        or not AuditEvent.objects.filter(
            pk=event.pk,
            actor=actor,
            action=action,
            object_type=obj._meta.label_lower,
            object_id=str(obj.pk),
        ).exists()
    ):
        raise RuntimeError("Form answers require a change event.")


def _store(actor, request, defn, rows, missing, details_not_known):
    template = defn.template
    if request.category_id != template.category_id:
        raise ValidationError({"category": "This form belongs to another category."})
    # Pin the choice even for an unanswered field. Staff can fill it before a decision.
    reporting_field = next(
        (
            field
            for field in defn.fields
            if field.pk == template.reporting_field_id
            and field.is_active
            and field.kind == FieldKind.NUMBER
            and not field.holds_patient_information
            and defn.category.preset != "privacy"
        ),
        None,
    )
    filled = FilledForm.objects.create(
        request=request,
        template=template,
        reporting_field=reporting_field,
        template_key=template.key,
        template_name=template.name,
        template_client_label=template.portal_label,
        created_by=actor,
    )
    stored = [
        FieldValue(filled_form=filled, value=value, entered_by=actor, **_copy(template_field))
        for template_field, value in rows
        if value is not None
    ]
    FieldValue.objects.bulk_create(stored)
    _record_answers(
        actor=actor,
        action="request_form.filled",
        obj=filled,
        after={
            "request_id": request.pk,
            "template": template.key,
            "reporting_field": reporting_field.key if reporting_field else None,
            "fields": [row.key for row in stored],
            "missing": missing,
            "details_not_known": bool(details_not_known),
        },
    )
    return filled


def lock_for_intake(template):
    """Read the form's definition for writing, taking its locks (form, catalogs, category) before
    the desk creates the request, so staff intake locks in the same order as every other capture
    (request_forms.definition); the reading, which attach_values then uses as it is."""
    return definition.read(template, for_write=True)


def attach_values(
    *,
    actor,
    request,
    template,
    expected_definition,
    values,
    details_not_known=False,
    locked=None,
):
    """Store a form's values on a request being created, inside its transaction: the
    `on_created` of desk.services.create_request for staff intake. Checks the form (still
    active, its definition still `expected_definition`, the one the page was drawn from, offered
    to the request's organization) and the values for the actor again, from one locked read of
    the definition, and that the form files under the request's category; raises
    ValidationError keyed by field key, which undoes the creation. Call `lock_for_intake` before
    the creation, in the same transaction, and pass its reading as `locked` (read once)."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Form values are stored with the ticket, in its transaction.")
    defn = _usable_definition(actor, template, details_not_known, expected_definition, locked)
    _check_offer(defn, request)
    rows, missing = validate_values(
        defn, actor, values, enforce_required=not details_not_known, client_id=request.client_id
    )
    return _store(actor, request, defn, rows, missing, details_not_known)


def assistant_fields(defn, actor):
    """After the portal offer check, restrict the same reading to menu forms and
    ordinary answers. None means the client must complete this form in the portal."""
    if current_access(actor) is None or not defn.template.featured or defn.category.is_restricted:
        raise OfferWithdrawn
    fields = defn.fillable(actor)
    if any(field.required and field.holds_patient_information for field in fields):
        return None
    return {field.key: field for field in fields if not field.holds_patient_information}


# The browser already parses these with its widgets. Accept only the corresponding
# JSON strings, with no exponent expansion, time zone conversion or lost seconds.
_ANSWER_PATTERNS = {
    FieldKind.NUMBER: r"-?[0-9]+(?:\.[0-9]+)?",
    FieldKind.DATE: r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
    FieldKind.TIME: r"[0-9]{2}:[0-9]{2}",
    FieldKind.DATETIME: r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}",
}


def _assistant_answer(field, value):
    """Check JSON types before coercion. validate_values still checks the choices,
    catalog items, per-item limits and required fields from the locked definition."""
    kind = field.kind
    if kind in kinds.TEXT_LIMITS:
        if isinstance(value, str) and len(value) <= kinds.TEXT_LIMITS[kind]:
            return kinds.form_field(field).clean(value)
    elif kind in _ANSWER_PATTERNS:
        if (
            isinstance(value, str)
            and len(value) <= 16
            and re.fullmatch(_ANSWER_PATTERNS[kind], value)
        ):
            return kinds.form_field(field).clean(value)
    elif kind == FieldKind.CHOICE:
        if isinstance(value, str) and value in field.choices:
            return value
    elif kind == FieldKind.MULTIPLE_CHOICE:
        if (
            isinstance(value, list)
            and len(value) <= len(field.choices)
            and all(isinstance(choice, str) for choice in value)
            and len(set(value)) == len(value)
        ):
            return value
    elif kind in (FieldKind.YES_NO, FieldKind.CONFIRMATION):
        if isinstance(value, bool):
            return value
    elif kind == FieldKind.ITEMS:
        if isinstance(value, dict) and all(
            isinstance(key, str)
            and re.fullmatch(r"[1-9][0-9]{0,18}", key)
            and type(quantity) is int
            and 1 <= quantity <= kinds.MAX_ITEM_QUANTITY
            for key, quantity in value.items()
        ):
            return value
    raise ValidationError("Check the answer format.")


def _assistant_rows(defn, actor, values):
    fields = assistant_fields(defn, actor)
    if fields is None:
        raise ValidationError("Complete this form in the portal.", code="portal_required")
    try:
        if not isinstance(values, dict) or not values.keys() <= fields.keys():
            raise ValidationError("Choose only the offered fields.")
        cleaned = {key: _assistant_answer(fields[key], value) for key, value in values.items()}
        return validate_values(defn, actor, cleaned)
    except ValidationError:
        raise ValidationError("Check the answers.", code="invalid_answers") from None


@acting_change
def create_request_with_form(
    *,
    actor,
    template,
    expected_definition,
    values,
    details_not_known=False,
    subject="",
    first_entry_body="",
    assistant_connection_id=None,
    **create_request_kwargs,
):
    """Raise a request with `template` and its values in one transaction; return the request.

    For an assistant connection, accept JSON answers only on an unrestricted portal menu
    form and return the ticket and its opening entry for the receipt. Other callers supply
    cleaned values (ValuesForm.values()) and receive just the ticket. `expected_definition` is the
    token of the definition the page was drawn from (ValuesForm.posted_definition): a form
    retired or changed since (its fields, catalogs, items and category included) is refused and
    nothing is saved, as is a form not offered to the request's organization. The definition is
    read once, locked, and used for the comparison, the validation and the values stored. A
    portal account must fill every required client field and may not set `details_not_known`.
    Staff may tick `details_not_known` to log a request (a phone call, say) while required
    details are still unknown; the request page then lists what is missing. A blank subject
    becomes the form's client label; a blank first entry a fixed sentence. Everything else is
    passed to desk.services.create_request, which checks it; the values are stored through its
    `on_created`, so a refusal there undoes the whole creation.
    """
    from desk.services import create_request, hold_intake_assignee

    # A named assignee's rows before the form's locks (desk.services.hold_intake_assignee).
    held = hold_intake_assignee(
        team=create_request_kwargs.get("team"),
        assignee=create_request_kwargs.get("assignee"),
        category=template.category,
    )
    defn = _usable_definition(actor, template, details_not_known, expected_definition)
    if assistant_connection_id is not None:
        create_request_kwargs["assistant_connection_id"] = assistant_connection_id

    def store(request):
        # Validate quantities only after the desk has authorized and locked the organization.
        # A limit error can name an item.
        _check_offer(defn, request)
        if assistant_connection_id is not None:
            rows, missing = _assistant_rows(defn, actor, values)
        else:
            rows, missing = validate_values(
                defn,
                actor,
                values,
                enforce_required=not details_not_known,
                client_id=request.client_id,
            )
        return _store(actor, request, defn, rows, missing, details_not_known)

    label = defn.template.portal_label
    return create_request(
        actor=actor,
        category=defn.category,
        subject=(subject or "").strip() or label[:120],
        first_entry_body=(first_entry_body or "").strip() or DETAILS_IN_FORM.format(label=label),
        on_created=store,
        held_assignee=held,
        **create_request_kwargs,
    )


CLOSED_MESSAGE = "This ticket is closed, so its form details can no longer change."
CORRECTION_AUDIT_REASON = "Form details corrected; each value records its own reason."


def _same(kind, old, new):
    """Whether a stored value and a normalized one say the same. An item list compares items and
    quantities, not the names copied at capture (an item renamed since is not a change)."""
    if kind == FieldKind.ITEMS:

        def lines(value):
            return sorted((row["item"], row["quantity"]) for row in value or [])

        return lines(old) == lines(new)
    return old == new


@acting_change
def correct_values(
    *,
    actor,
    request,
    expected_definition,
    values,
    reason,
    expected,
    reason_code="",
    patient_note="",
    kept_rows=None,
):
    """Fill or correct values of a request's form (staff). Returns the keys changed.

    `values` maps field keys to cleaned values; a key left out is not touched, an empty value
    clears the field. `expected` maps each key in `values` to the id of the value row the
    person saw, or None: a different current row means someone else changed it (stale), checked
    after the request is locked. `expected_definition` is the token of the form's definition the
    page was drawn from (request_forms.definition): any change since (a field's patient flag,
    audience, kind or choices, a catalog or item) refuses the whole correction, so a value is
    never stored under a definition other than the one the person saw. A closed
    request's values are frozen.

    Every change after intake, even adding a missing value, needs a reason. Use `reason`
    (typed or chosen from the laboratory’s list) for ordinary fields. For patient information use
    a code from PatientReason (`reason_code`). `patient_note`, optional, is kept on the
    patient-information rows that change, read behind the capability. The code and the note
    apply only to patient-information values that actually change; when none does they are
    discarded, never stored or audited. The audit event and the timeline entry carry keys, row
    ids and the code, never typed text (each value row keeps its own reason). The request's
    revision moves on, so a dialog or bulk selection opened before is refused.

    `kept_rows`: the ids of the item-list value rows the page drew its kept items from
    (CorrectionForm.kept_rows); None, for a caller without a page, the current ones. The
    definition compared is read with the items on them (definition.read_for_correction).
    """
    from desk.models import EntryKind, RequestEntry, ServiceRequest, Status
    from desk.selectors import locked_in_scope, staff_requests
    from desk.services import settle
    from routing import actions as rule_actions
    from routing.models import Event

    require_staff(actor)
    try:
        locked = locked_in_scope(staff_requests(actor), request.pk)
    except ServiceRequest.DoesNotExist:
        raise ServiceRequest.DoesNotExist("No such ticket.") from None
    # Who asks is answered before anything about the ticket, and again after the last lock below.
    actor = settle(actor, locked)
    if locked.status == Status.CLOSED:
        raise ValidationError(CLOSED_MESSAGE, code="closed")
    filled = FilledForm.objects.filter(request=locked).select_related("template").first()
    if filled is None:
        raise ValidationError("This ticket was not raised with a form.")
    # The items on the value rows the page drew are part of the definition it signed (reviews 7
    # and 8); only a holder of the ticket's lock writes values, so they are read first.
    current = {
        row.field_id: row
        for row in FieldValue.objects.select_for_update().filter(
            filled_form=filled, superseded_at__isnull=True
        )
    }
    defn = _correction_definition(filled, expected_definition, kept_rows)
    # The acting account read again after the change's last lock (the definition's, its
    # category's among them); every check below uses this reading.
    actor = settle(actor, locked)
    for template_field in defn.fillable(actor, new_request=False):
        if template_field.key in values:
            old = current.get(template_field.pk)
            if (expected or {}).get(template_field.key) != (old.pk if old else None):
                raise ValidationError(STALE)
    rows, _missing = validate_values(
        defn,
        actor,
        values,
        enforce_required=False,
        new_request=False,
        current=current,
        client_id=locked.client_id,
    )
    changes = []
    for template_field, value in rows:
        if template_field.key not in values:
            continue
        old = current.get(template_field.pk)
        patient = template_field.holds_patient_information or bool(
            old and old.holds_patient_information
        )
        if patient and not may_see_patient_information(actor):
            raise PermissionDenied("This value holds patient information.")
        if not _same(template_field.kind, old.value if old else None, value):
            changes.append((template_field, old, value, patient))
    if not changes:
        raise ValidationError("Nothing changed.")

    ordinary = [change for change in changes if not change[3]]
    patient_changes = [change for change in changes if change[3]]
    if ordinary:
        reason = resolve_reason(reason)
    if patient_changes:
        if reason_code and reason_code not in PatientReason.values:
            raise ValidationError({"reason_code": "Choose a reason from the list."})
        if not reason_code:
            raise ValidationError({"reason_code": "Choose why the patient information changed."})
        patient_note = (patient_note or "").strip()
    else:
        reason_code, patient_note = "", ""  # nothing of patient information changed
    events = [Event.ANSWER]
    pending = rule_actions.before_change(locked, events)
    now = timezone.now()
    changed, before_ids, after_ids = [], [], []
    for template_field, old, value, patient in changes:
        if old is not None:
            FieldValue.objects.filter(pk=old.pk).update(superseded_at=now)
            before_ids.append(old.pk)
        new = FieldValue.objects.create(
            filled_form=filled,
            value=value,
            entered_by=actor,
            replaces=old,
            # The note only on patient-information rows, read behind the capability.
            reason=patient_note if patient else reason,
            reason_code=reason_code if patient else "",
            **_copy(template_field),
        )
        after_ids.append(new.pk)
        changed.append(template_field.key)
    locked.revision += 1
    locked.save(update_fields=["revision", "updated_at"])
    RequestEntry.objects.create(
        request=locked,
        kind=EntryKind.EVENT,
        author=actor,
        event_action="form_values_changed",
        event_data={"fields": changed},
    )
    _record_answers(
        actor=actor,
        action="request_form.values_changed",
        obj=filled,
        before={"value_ids": before_ids},
        after={
            "request_id": locked.pk,
            "fields": changed,
            "value_ids": after_ids,
            "reason_code": reason_code,
        },
        reason=CORRECTION_AUDIT_REASON,
    )
    from approvals import hooks, workflow

    previous = {"priority": locked.priority}
    rule_actions.after_change(
        request=locked, actor=actor, pending=pending, events=events, clock_pending=True
    )
    workflow.corrected(locked, actor, {field.pk for field, *_ in changes})
    hooks.wait_changed(locked, actor, previous=previous)
    return changed


@acting_change
def reveal_value(*, actor, value_id):
    """A patient-information value for a staff account holding the capability, or emergency
    access in force on the request (desk.emergency), on a request it may open (one it may read, or
    a restricted ticket it opened with emergency access). Audited; the event
    names the request, the field and the value row, never the value, and the emergency access use
    when one gave it (`emergency`). Raises FieldValue.DoesNotExist for anything else. The row's
    `emergency_opening` names the use by which the actor opened a restricted ticket, when that is
    how it may open it (request_forms.selectors.revealable), for the access record."""
    from desk.emergency import emergency_marker
    from desk.services import current_staff

    from .selectors import revealable

    require_staff(actor)
    actor = current_staff(actor)  # the account as held (accounts.acting), not the request's copy
    row, grant = revealable(actor, value_id)
    if row is None:
        raise FieldValue.DoesNotExist("No such value.")
    record_event(
        actor=actor,
        action="request_form.value_revealed",
        obj=row.filled_form,
        after={
            "request_id": row.filled_form.request_id,
            "field": row.key,
            "value_id": row.pk,
            **emergency_marker(grant),
        },
    )
    return row
