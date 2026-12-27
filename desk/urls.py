from django.urls import path

from . import (
    duplicates,
    emergency_views,
    exports,
    follow_views,
    fulfilment_views,
    rating_views,
    report_views,
    views,
)
from .problem_reasons import views as reason_views
from .record import views as record_views
from .tagging import views as tag_views

app_name = "desk"
urlpatterns = [
    path("", views.request_list, name="request-list"),
    path("menu-workspace/", views.menu_workspace, name="menu-workspace"),
    path("export/", exports.ticket_export, name="ticket-export"),
    path("reports/", report_views.reports, name="reports"),
    path("reports/ratings/settings/", rating_views.settings, name="rating-settings"),
    path("reports/approvals/", report_views.approval_reports, name="approval-reports"),
    path(
        "reports/approvals/<slug:report>/export/",
        report_views.approval_report_export,
        name="approval-report-export",
    ),
    path("reports/<slug:report>/export/", report_views.report_export, name="report-export"),
    path("new/", views.request_create, name="request-create"),
    path("new/guidance/", views.category_guidance, name="category-guidance"),
    path("find/", views.request_find, name="request-find"),
    path("bulk/", views.request_bulk, name="request-bulk"),
    path("views/new/", views.view_create, name="view-create"),
    path("views/<int:pk>/", views.view_edit, name="view-edit"),
    path("views/<int:pk>/delete/", views.view_delete, name="view-delete"),
    path("views/<int:pk>/move/", views.view_move, name="view-move"),
    path("<int:pk>/", views.request_detail, name="request-detail"),
    path("<int:pk>/export/", record_views.request_export, name="request-export"),
    path("<int:pk>/duplicate/", duplicates.request_duplicate, name="request-duplicate"),
    path("<int:pk>/fulfilment/", fulfilment_views.request_fulfilment, name="request-fulfilment"),
    path("<int:pk>/tags/", tag_views.ticket_tags, name="request-tags"),
    path("<int:pk>/problem-reason/", reason_views.ticket_reason, name="request-problem-reason"),
    path("<int:pk>/follow/", follow_views.follow, name="request-follow"),
    path("<int:pk>/templates/", views.request_templates, name="request-templates"),
    path("<int:pk>/entries/", views.request_entry, name="request-entry"),
    path(
        "<int:pk>/entries/<int:entry_pk>/acknowledge/",
        views.handover_acknowledge,
        name="handover-acknowledge",
    ),
    path("<int:pk>/take/", views.request_take, name="request-take"),
    path("<int:pk>/assign/", views.request_assign, name="request-assign"),
    path("<int:pk>/status/", views.request_status, name="request-status"),
    path("<int:pk>/country/", views.request_country, name="request-country"),
    path("<int:pk>/details/", views.request_properties, name="request-properties"),
    path("<int:pk>/complaint/", views.request_complaint_mark, name="complaint-mark"),
    path("<int:pk>/complaint/decision/", views.complaint_decision, name="complaint-decision"),
    path("<int:pk>/complaint/record/", views.complaint_record, name="complaint-record"),
    path("<int:pk>/complaint/review/", views.complaint_review, name="complaint-review"),
    path(
        "<int:pk>/entries/<int:entry_pk>/withdraw/",
        views.entry_withdraw,
        name="entry-withdraw",
    ),
    path("<int:pk>/history/", views.request_history, name="request-history"),
    path("<int:pk>/access/", views.request_access, name="request-access"),
    path("<int:pk>/emergency/", emergency_views.request_emergency, name="request-emergency"),
    path(
        "<int:pk>/emergency/open/",
        emergency_views.request_emergency_open,
        name="request-emergency-open",
    ),
]
