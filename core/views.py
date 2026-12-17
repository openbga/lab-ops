from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers

from accounts.roles import has_role, require_staff
from region_access.scope import unrestricted_regions
from retention.views import schedule

from . import changelog, dashboard_settings, dashboards, preferences
from .concurrency import one_reading, reading_account
from .models import AuditEvent, Lab
from .modules import states_for
from .templatetags.navigation import ITEMS, ROUTE_ITEMS, visible_staff_items


@login_required
def dashboard(request):
    """The dashboard the account lands on, or the one `?dashboard=` names among those it sees
    (core.dashboards), counted in one reading on each visit and never stored."""
    if request.user.client_id:
        return redirect("portal:home")
    require_staff(request.user)
    with one_reading(), timezone.override(timezone.get_default_timezone()):
        user = reading_account(request, menu_all_regions=unrestricted_regions(request.user))
        require_staff(user)
        reading = dashboards.read(user, states_for(request))
        user.menu_all_regions = user.menu_all_regions and not reading.is_system
        boards = dashboards.visible(reading)
        chosen = request.GET.get("dashboard")
        board = (
            next((board for board in boards if board.key == chosen), None)
            if chosen
            else dashboards.landing(boards, reading)
        )
        if board is None:
            raise Http404("No such dashboard.")
        sections = dashboards.draw(board, reading)
        # From the roles read in this reading, as the rows are: the link and the page agree.
        can_change_settings = bool(reading.roles.intersection(dashboard_settings.MANAGER_ROLES))
        rows = [row for section in sections for row in section["rows"]]
        tabs = [
            {
                "label": other.title,
                "url": f"{reverse('dashboard')}?{urlencode({'dashboard': other.key})}",
                "current": other.key == board.key,
            }
            for other in boards
        ]
        details = dashboards.board_details(board, reading, request.GET)
        toc = []
        if board.key == "desk-oversight" and details:
            toc = [(f"{section['key']}-heading", section["title"]) for section in sections]
            toc.extend(details["toc"])
        response = render(
            request,
            "core/dashboard.html",
            {
                "page_title": "Dashboard",
                "board": board,
                "tabs": tabs if len(tabs) > 1 else [],
                "sections": sections,
                "queues": rows,
                "queues_clear": bool(rows) and all(row.count == 0 for row in rows),
                "details": details,
                "toc": toc,
                "counted_at": reading.now,
                "settings": reading.settings,
                "can_change_settings": can_change_settings,
            },
        )
    add_never_cache_headers(response)  # counted again on each visit, never stored
    return response


def health(request):
    return JsonResponse({"status": "ok"})


def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ready"})


@login_required
def record_retention(request):
    require_staff(request.user)
    lab = Lab.objects.first()
    return render(
        request,
        "core/record_retention.html",
        {
            "page_title": "Record retention",
            **schedule(request.user),
            "lab": lab,
            "statement": lab.record_retention_statement if lab else "",
            "can_manage_policy": request.user.is_staff
            and request.user.is_superuser
            and has_role(request.user, "admin"),
            "policy_events": AuditEvent.objects.filter(
                object_type="core.lab", object_id="1", action="lab.record_retention_changed"
            )
            .select_related("actor")
            .order_by("-occurred_at")[:20],
        },
    )


def _entry_link(entry, visible):
    """The page an entry points to, when it is a staff menu destination this user has."""
    key = ROUTE_ITEMS.get(entry.link)
    if not entry.link or key not in visible:
        return None
    try:
        return {"url": reverse(entry.link), "label": ITEMS[key].label}
    except NoReverseMatch:
        return None


def _whats_new_month(group, visible, new_ids):
    sections = [
        {
            "label": label,
            "entries": [
                {"entry": entry, "new": entry.id in new_ids, "link": _entry_link(entry, visible)}
                for entry in entries
            ],
        }
        for _, label, entries in group.sections
    ]
    rows = [row for section in sections for row in section["entries"]]
    # Ties retain the full list's impact and date order.
    rows.sort(key=lambda row: (row["new"], row["entry"].highlight), reverse=True)
    return {
        "key": group.start.strftime("%Y-%m"),
        "label": group.label,
        "sections": sections,
        "count": group.count,
        "new_count": sum(row["new"] for row in rows),
        "highlights": rows[:3],
    }


@login_required
def whats_new(request):
    """Every change in changelog.d/, grouped like CHANGELOG.md (core.changelog), for any staff
    account, with or without a lab role. Opening it marks every entry as seen for this user (the
    whats_new.seen preference), which clears the top bar's indicator. Entries that were unread
    when the user arrived are marked New on this visit; an account without a seen mark has
    nothing new (the top bar records one on its first page)."""
    if request.user.client_id is not None:
        raise PermissionDenied("What's new is part of the staff workspace.")
    entries = changelog.entries()
    marker = preferences.for_request(request).get(preferences.WHATS_NEW_KEY)
    new_ids = {entry.id for entry in changelog.unread(entries, marker)} if marker else set()
    seen = changelog.seen_marker(entries)
    if seen is not None and request.method != "HEAD":  # a HEAD response shows no entries
        try:
            # Combined with the mark as stored when saving, not as read: a visit in another tab,
            # or on a process of another release whose entries differ, keeps what it marked.
            preferences.save_combined(
                request,
                preferences.WHATS_NEW_KEY,
                lambda stored: changelog.combined_marker(stored, seen, entries),
            )
        except ValueError:
            pass  # too many saved preferences: the indicator stays, the list still shows
        except IntegrityError as error:
            # The account was removed while the page was drawn: nobody to record it for. Any
            # other failure, also of another reference, is raised. (Under ATOMIC_REQUESTS, not
            # used here, the reference is checked only when the request commits.)
            if not preferences.account_removed(error, request.user.pk):
                raise
    visible = visible_staff_items(request.user, request=request)
    return render(
        request,
        "core/whats_new.html",
        {
            "page_title": "What's new",
            "groups": [
                _whats_new_month(group, visible, new_ids)
                for group in changelog.group_entries(entries)
            ],
            "new_count": len(new_ids),
        },
    )


def csrf_failure(request, reason=""):
    """Use the normal error shell without echoing CSRF diagnostics or request values. Never
    stored: it answers a form post. A form from a page whose session ended by a limit, sent after
    the person signed in again in another tab (which renewed the CSRF secret), is kept first
    (accounts.kept), and the page says so."""
    from accounts.kept import keep_posted

    kept = keep_posted(request)
    response = render(request, "403.html", {"csrf_failure": True, "kept": kept}, status=403)
    add_never_cache_headers(response)
    return response
