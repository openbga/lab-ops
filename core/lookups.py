"""Remote option lookups for large or growing choice lists (the remote select).

The same pattern as Django admin's autocomplete: a `RemoteSelect` renders only the selected
option(s); static/js/controls.js loads the rest page by page from `lookup` as the user types.
Each registered `Lookup` builds its queryset from the request, so every read is authorized on
the server (AGENTS.md rule 4). The form's ModelChoiceField stays the validator: a lookup only
offers options, and a value the field's own queryset rejects is still rejected on submit.

Opt in per field: `forms.ModelChoiceField(queryset=…, widget=RemoteSelect("active-clients"))`.
Short configuration lists stay inline.
"""

from dataclasses import dataclass, field
from functools import reduce
from operator import or_

from django import forms
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET

from accounts.roles import require_staff

MAX_QUERY = 100  # characters of search text considered


@dataclass(frozen=True)
class Lookup:
    """One remote option list.

    queryset: callable(request) -> QuerySet of the records this user may choose from; it raises
        PermissionDenied for a user who may not read them.
    search_fields: ORM paths matched with icontains; every typed word must match one of them.
    label: callable(obj) -> option text (the model's str by default).
    """

    name: str
    queryset: object
    search_fields: tuple
    ordering: tuple
    label: object = str
    page_size: int = 20
    value: object = field(default=lambda obj: str(obj.pk))


LOOKUPS = {}


def register(lookup):
    if lookup.name in LOOKUPS:
        raise ValueError(f"Lookup {lookup.name!r} is already registered.")
    LOOKUPS[lookup.name] = lookup
    return lookup


def model(label):
    return apps.get_model(label)


def staff(build):
    """Staff-only lookup: client-portal, inactive and role-less users are refused."""

    def queryset(request):
        require_staff(request.user)
        return build(request)

    return queryset


def portal_client(build):
    """Client-portal lookup scoped to the signed-in user's own client; staff are refused."""

    def queryset(request):
        user = request.user
        if not user.is_active or user.client_id is None:
            raise PermissionDenied("Only client-portal users have client records here.")
        return build(request).filter(client_id=user.client_id)

    return queryset


def _portal_contacts(user):
    from clients.portal import portal_contacts

    return portal_contacts(user)


def staff_label(user):
    full_name = user.get_full_name()
    return f"{full_name} ({user.username})" if full_name else user.username


def _ticket_form_instructions(request):
    from request_forms.selectors import selectable_instructions
    from request_forms.services import require_setup

    require_setup(request.user)
    return selectable_instructions()


def _instruction_label(document):
    from request_forms.selectors import instruction_choice_label

    return instruction_choice_label(document)


register(
    Lookup(
        "ticket-form-instructions",
        _ticket_form_instructions,
        ("number", "title"),
        ("number", "pk"),
        label=_instruction_label,
    )
)


def _clients(request):
    from region_access.clients import staff_clients

    return staff_clients(request.user)


CLIENT_SEARCH = ("name", "account_number", "email", "city")

register(
    Lookup(
        "clients",
        _clients,
        CLIENT_SEARCH,
        ("name", "pk"),
    )
)
register(
    Lookup(
        "active-clients",
        lambda request: _clients(request).filter(is_active=True),
        CLIENT_SEARCH,
        ("name", "pk"),
    )
)
register(
    Lookup(
        "portal-contacts",
        # Site scope applies: clients.portal.portal_contacts (contacts serving the account's sites
        # or the whole organization); portal_client still narrows to the account's organization.
        portal_client(lambda request: _portal_contacts(request.user)),
        ("name", "role", "email"),
        ("name", "pk"),
        label=lambda contact: contact.name,
    )
)


def _active_staff():
    from accounts.directory import human_accounts

    return human_accounts(get_user_model().objects.filter(is_active=True, client__isnull=True))


register(
    Lookup(
        "staff",
        staff(lambda request: _active_staff()),
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


def role_holders():
    """Active laboratory accounts with a laboratory role."""
    from accounts.roles import ROLES

    return _active_staff().filter(groups__name__in=ROLES).distinct()


def _external_assessment_owners(request):
    from core.modules import require_enabled
    from internal_audits.assessment_services import can_manage

    require_enabled("internal_audits")
    if not can_manage(request.user):
        raise PermissionDenied("Only staff who can manage assessments choose finding owners.")
    return role_holders()


register(
    Lookup(
        "external-assessment-owners",
        _external_assessment_owners,
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


def _management_action_owners(request):
    from management_reviews import selectors

    selectors.require_manager(request.user)
    return selectors.owners()


register(
    Lookup(
        "management-action-owners",
        _management_action_owners,
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


def _indicator_owners(request):
    from nonconformance import indicators

    indicators.visible_indicators(request.user)
    return indicators.owners()


register(
    Lookup(
        "indicator-owners",
        _indicator_owners,
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


def _proficiency_choices(request, *, director):
    from core.modules import require_enabled
    from nonconformance import proficiency

    require_enabled("nonconformance")
    if not proficiency.can_manage(request.user):
        raise PermissionDenied("Only supervisors assign proficiency events.")
    return proficiency.directors() if director else proficiency.analysts()


for _role in ("analyst", "director"):
    register(
        Lookup(
            f"proficiency-{_role}s",
            lambda request, role=_role: _proficiency_choices(request, director=role == "director"),
            ("username", "first_name", "last_name", "email"),
            ("first_name", "last_name", "username"),
            label=staff_label,
        )
    )


def _role_holders(request):
    from core.ids import whole_number
    from region_access.clients import client_readers

    accounts = role_holders()
    if "reading_for" in request.GET:
        from documents import reading, selectors, services

        documents = selectors.staff_documents(request.user)
        if not services.may_manage(request.user):
            raise PermissionDenied(services.MANAGE_REFUSAL)
        document = documents.filter(pk=whole_number(request.GET["reading_for"])).first()
        if not document or "owner_for" in request.GET:
            raise Http404
        return reading.reader_choices(accounts, document)
    target = request.GET.get("owner_for")
    if target is None:
        return accounts
    client_id = None
    if target != "new":
        client_id = whole_number(target)
        if not _clients(request).filter(pk=client_id).exists():
            raise Http404
    return accounts.filter(client_readers(client_id, request.GET.get("country", "")))


register(
    Lookup(
        "role-holders",
        staff(_role_holders),
        ("username", "first_name", "last_name", "email"),
        ("first_name", "last_name", "username"),
        label=staff_label,
    )
)


def search(queryset, fields, text):
    for term in text.split():
        queryset = queryset.filter(reduce(or_, (Q(**{f"{f}__icontains": term}) for f in fields)))
    return queryset


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
@require_GET
def lookup(request, name):
    """JSON page of options: {"results": [{"value", "text"}], "more": bool}. The account and its
    access, the count and the options come from one reading, so `more` describes the options
    sent."""
    from core.concurrency import one_reading, reading_account

    entry = LOOKUPS.get(name)
    if entry is None:
        raise Http404("No such lookup.")
    with one_reading():
        reading_account(request)  # the account as it stands in the reading becomes request.user
        queryset = entry.queryset(request)
        queryset = search(queryset, entry.search_fields, request.GET.get("q", "")[:MAX_QUERY])
        paginator = Paginator(queryset.order_by(*entry.ordering), entry.page_size)
        try:
            page = paginator.page(request.GET.get("page") or 1)
        except EmptyPage:
            return JsonResponse({"results": [], "more": False})
        except ValueError, PageNotAnInteger:
            page = paginator.page(1)
        results = [{"value": entry.value(obj), "text": entry.label(obj)} for obj in page]
        more = page.has_next()
    return JsonResponse({"results": results, "more": more})


class RemoteSelect(forms.Select):
    """A select whose options load from a registered lookup as the user types.

    Renders the empty choice and the selected option(s) only, taken from the form field's own
    queryset, so an edit form shows its current value even when the lookup would no longer
    offer it (an inactive manager, a retired instrument).
    """

    def __init__(self, lookup, attrs=None):
        if lookup not in LOOKUPS:
            raise ValueError(f"Unknown lookup {lookup!r}.")
        super().__init__(attrs)
        self.lookup = lookup

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["data-vr-lookup"] = reverse("lookup", args=[self.lookup])
        return attrs

    def optgroups(self, name, value, attrs=None):
        field = self.choices.field
        selected = {str(v) for v in value if str(v) not in field.empty_values}
        options = []
        if not self.allow_multiple_selected and field.empty_label is not None:
            options.append(self.create_option(name, "", field.empty_label, not selected, 0))
        to_field = field.to_field_name or "pk"
        model = field.queryset.model
        key = model._meta.pk if to_field == "pk" else model._meta.get_field(to_field)
        readable = set()
        for item in selected:  # a value the field cannot read selects nothing; the form says why
            try:
                key.to_python(item)
            except TypeError, ValueError, ValidationError:
                continue
            readable.add(item)
        chosen = field.queryset.filter(**{f"{to_field}__in": readable}) if readable else []
        for obj in chosen:
            option_value = field.prepare_value(obj)
            options.append(
                self.create_option(
                    name, option_value, field.label_from_instance(obj), True, len(options)
                )
            )
        return [(None, options, 0)]


class RemoteSelectMultiple(RemoteSelect, forms.SelectMultiple):
    """Multiple choice from a lookup (ModelMultipleChoiceField)."""

    allow_multiple_selected = True
