"""Pages of the nonconformance module, mounted at quality/ (config/urls.py). While the module is off
every address is Not found, for every method, before the CSRF check or any sign-in and role check
(core.modules.ModuleAddressMiddleware), and each view checks the switch again
(core.modules.module_view)."""

from django.urls import path as django_path

from core.modules import module_view

from . import (
    capa_views,
    indicator_views,
    proficiency_views,
    recurrence_views,
    risk_views,
    summary_views,
    trend_views,
    views,
)

app_name = "nonconformance"
RECORD = "nonconformances/<int:pk>/"
CAPA = "capas/<int:pk>/"
INDICATOR = "indicators/<int:pk>/"
RISK = "service-risks/<int:pk>/"
PROFICIENCY = "proficiency/<int:pk>/"
TREND = "trends/<int:pk>/"
RULE = "trends/rules/<int:pk>/"


def path(route, view, name):
    """A module address: 404 for everyone while the module is off (also when it is switched off
    between resolving the address and running the view), and never stored by the browser or a
    proxy, refusals included (record text and typed input)."""
    return django_path(route, module_view("nonconformance")(view), name=name)


urlpatterns = [
    path("nonconformances/", views.nonconformance_list, name="list"),
    path("nonconformances/new/", views.nonconformance_create, name="create"),
    path("nonconformances/from-ticket/<int:pk>/", views.from_ticket, name="from-ticket"),
    path(RECORD, views.nonconformance_detail, name="detail"),
    path(RECORD + "edit/", views.nonconformance_edit, name="edit"),
    path(RECORD + "owner/", views.nonconformance_owner, name="owner"),
    path(RECORD + "status/", views.nonconformance_status, name="status"),
    path(RECORD + "investigation/", views.nonconformance_investigation, name="investigation"),
    path(RECORD + "impact/", views.nonconformance_impact, name="impact"),
    path(RECORD + "effectiveness/", views.nonconformance_effectiveness, name="effectiveness"),
    path(RECORD + "close/", views.nonconformance_close, name="close"),
    path(RECORD + "reopen/", views.nonconformance_reopen, name="reopen"),
    path(RECORD + "actions/new/", views.action_add, name="action-add"),
    path(RECORD + "actions/<int:action_pk>/edit/", views.action_edit, name="action-edit"),
    path(RECORD + "actions/<int:action_pk>/done/", views.action_done, name="action-done"),
    path(RECORD + "actions/<int:action_pk>/cancel/", views.action_cancel, name="action-cancel"),
    path(RECORD + "tickets/new/", views.ticket_link, name="ticket-link"),
    path(RECORD + "tickets/<int:link_pk>/remove/", views.ticket_unlink, name="ticket-unlink"),
    path(RECORD + "records/new/", views.record_link, name="record-link"),
    path(RECORD + "records/<int:link_pk>/remove/", views.record_unlink, name="record-unlink"),
    path(RECORD + "related/new/", views.relation_add, name="relation-add"),
    path(
        RECORD + "related/<int:relation_pk>/remove/",
        views.relation_remove,
        name="relation-remove",
    ),
    path(RECORD + "files/new/", views.files_add, name="files-add"),
    path(RECORD + "files/downloads/", views.file_downloads, name="file-downloads"),
    path(RECORD + "files/<int:file_pk>/", views.file_download, name="file-download"),
    path(RECORD + "files/<int:file_pk>/withdraw/", views.file_withdraw, name="file-withdraw"),
    path(RECORD + "capa/new/", capa_views.capa_from_nonconformance, name="capa-from-nc"),
    path(RECORD + "capa/decision/", capa_views.capa_decision, name="capa-decision"),
    path("actions/", views.action_list, name="action-list"),
    path("summary/", summary_views.summary_page, name="summary"),
    path("indicators/", indicator_views.indicator_list, name="indicator-list"),
    path("indicators/new/", indicator_views.indicator_create, name="indicator-create"),
    path(INDICATOR, indicator_views.indicator_detail, name="indicator-detail"),
    path(INDICATOR + "edit/", indicator_views.indicator_edit, name="indicator-edit"),
    path(INDICATOR + "retire/", indicator_views.indicator_retire, name="indicator-retire"),
    path(
        INDICATOR + "values/<str:month>/", indicator_views.indicator_value, name="indicator-value"
    ),
    path(
        INDICATOR + "reviews/<str:month>/",
        indicator_views.indicator_review,
        name="indicator-review",
    ),
    path("service-risks/", risk_views.risk_list, name="risk-list"),
    path("service-risks/new/", risk_views.risk_create, name="risk-create"),
    path(RISK, risk_views.risk_detail, name="risk-detail"),
    path(RISK + "review/", risk_views.risk_review, name="risk-review"),
    path("proficiency/", proficiency_views.proficiency_list, name="proficiency-list"),
    path("proficiency/new/", proficiency_views.proficiency_create, name="proficiency-create"),
    path(PROFICIENCY, proficiency_views.proficiency_detail, name="proficiency-detail"),
    path(PROFICIENCY + "edit/", proficiency_views.proficiency_edit, name="proficiency-edit"),
    path(
        PROFICIENCY + "analyst/", proficiency_views.proficiency_analyst, name="proficiency-analyst"
    ),
    path(
        PROFICIENCY + "director/",
        proficiency_views.proficiency_director,
        name="proficiency-director",
    ),
    path(
        PROFICIENCY + "evaluate/",
        proficiency_views.proficiency_evaluate,
        name="proficiency-evaluate",
    ),
    # CAPAs (corrective and preventive actions)
    path("capas/", capa_views.capa_list, name="capa-list"),
    path("capas/new/", capa_views.capa_create, name="capa-create"),
    path("capas/actions/", capa_views.capa_action_list, name="capa-action-list"),
    path("capas/lists/", capa_views.capa_settings, name="capa-settings"),
    path(CAPA, capa_views.capa_detail, name="capa-detail"),
    path(CAPA + "edit/", capa_views.capa_edit, name="capa-edit"),
    path(CAPA + "owner/", capa_views.capa_owner, name="capa-owner"),
    path(CAPA + "status/", capa_views.capa_status, name="capa-status"),
    path(CAPA + "investigation/", capa_views.capa_investigation, name="capa-investigation"),
    path(CAPA + "nonconformances/new/", capa_views.capa_link, name="capa-link"),
    path(
        CAPA + "nonconformances/<int:link_pk>/remove/",
        capa_views.capa_unlink,
        name="capa-unlink",
    ),
    path(CAPA + "actions/new/", capa_views.capa_action_add, name="capa-action-add"),
    path(
        CAPA + "actions/<int:action_pk>/edit/",
        capa_views.capa_action_edit,
        name="capa-action-edit",
    ),
    path(
        CAPA + "actions/<int:action_pk>/remove/",
        capa_views.capa_action_remove,
        name="capa-action-remove",
    ),
    path(
        CAPA + "actions/<int:action_pk>/done/",
        capa_views.capa_action_done,
        name="capa-action-done",
    ),
    path(
        CAPA + "actions/<int:action_pk>/verify/",
        capa_views.capa_action_verify,
        name="capa-action-verify",
    ),
    path(
        CAPA + "actions/<int:action_pk>/more-time/",
        capa_views.capa_action_extend,
        name="capa-action-extend",
    ),
    path(
        CAPA + "actions/<int:action_pk>/evidence/files/new/",
        capa_views.capa_evidence_add,
        name="capa-evidence-add",
    ),
    path(
        CAPA + "actions/<int:action_pk>/evidence/records/new/",
        capa_views.capa_evidence_link,
        name="capa-evidence-link",
    ),
    path(
        CAPA + "evidence/records/<int:link_pk>/remove/",
        capa_views.capa_evidence_unlink,
        name="capa-evidence-unlink",
    ),
    path(
        CAPA + "evidence/files/<int:file_pk>/",
        capa_views.capa_evidence_download,
        name="capa-evidence-download",
    ),
    path(
        CAPA + "evidence/files/<int:file_pk>/withdraw/",
        capa_views.capa_evidence_withdraw,
        name="capa-evidence-withdraw",
    ),
    path(
        CAPA + "evidence/downloads/",
        capa_views.capa_evidence_downloads,
        name="capa-evidence-downloads",
    ),
    path(
        CAPA + "more-time/<int:extension_pk>/decide/",
        capa_views.capa_extension_decide,
        name="capa-extension-decide",
    ),
    path(CAPA + "plan/submit/", capa_views.capa_submit, name="capa-submit"),
    path(CAPA + "plan/return/", capa_views.capa_return, name="capa-return"),
    path(CAPA + "plan/reject/", capa_views.capa_reject, name="capa-reject"),
    path(CAPA + "plan/approve/", capa_views.capa_approve, name="capa-approve"),
    path(CAPA + "check/plan/", capa_views.capa_check_plan, name="capa-check-plan"),
    path(CAPA + "effectiveness/", capa_views.capa_effectiveness, name="capa-effectiveness"),
    path(CAPA + "close/", capa_views.capa_close, name="capa-close"),
    path(CAPA + "reopen/", capa_views.capa_reopen, name="capa-reopen"),
    # Trends: the rules supervisors write and the trends they reach
    path("trends/", trend_views.trend_list, name="trend-list"),
    path("trends/rules/", trend_views.trend_rules, name="trend-rules"),
    path("trends/rules/new/", trend_views.trend_rule_create, name="trend-rule-create"),
    path(RULE + "edit/", trend_views.trend_rule_edit, name="trend-rule-edit"),
    path(RULE + "retire/", trend_views.trend_rule_retire, name="trend-rule-retire"),
    path(TREND, trend_views.trend_detail, name="trend-detail"),
    path(TREND + "capa/new/", trend_views.trend_capa, name="trend-capa"),
    path(TREND + "decision/", trend_views.trend_decision, name="trend-decision"),
    # Possible recurrences: nonconformances raised during a closed CAPA's recurrence watch
    path("recurrences/", recurrence_views.recurrence_list, name="recurrence-list"),
    path(
        "recurrences/<int:pk>/decision/",
        recurrence_views.recurrence_decision,
        name="recurrence-decision",
    ),
]
