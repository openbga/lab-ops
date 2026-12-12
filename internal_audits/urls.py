"""Pages of the internal audits module, mounted at audits/ (config/urls.py). While the module is off
every address is Not found, for every method, before the CSRF check or any sign-in and role check
(core.modules.ModuleAddressMiddleware), and each view checks the switch again
(core.modules.module_view)."""

from django.urls import path as django_path

from core.modules import module_view

from . import assessment_views, programme_views, summary_views, views

app_name = "internal_audits"
AUDIT = "<int:pk>/"
QUESTION = AUDIT + "questions/<int:question_pk>/"
FINDING = AUDIT + "findings/<int:finding_pk>/"
FILE = AUDIT + "files/<int:file_pk>/"
PROGRAMME = "programmes/<int:pk>/"
ITEM = PROGRAMME + "items/<int:item_pk>/"
ASSESSMENT = "assessments/<int:pk>/"
EXTERNAL_FINDING = ASSESSMENT + "findings/<int:finding_pk>/"


def path(route, view, name):
    """A module address: 404 for everyone while the module is off in the request's one reading of
    the switches (core.modules.ModuleAddressMiddleware reads them once per request, and
    module_view checks that reading), answered exactly as an unknown address; while it is on,
    never stored by the browser or a proxy, refusals included (record text and typed input)."""
    return django_path(route, module_view("internal_audits")(view), name=name)


urlpatterns = [
    path("", views.audit_list, name="list"),
    path("new/", views.audit_create, name="create"),
    path("findings/", views.finding_list, name="finding-list"),
    path("classes/", views.classes_page, name="classes"),
    path("summary/", summary_views.summary_page, name="summary"),
    path("assessments/", assessment_views.assessment_list, name="assessment-list"),
    path("assessments/new/", assessment_views.assessment_create, name="assessment-create"),
    path(ASSESSMENT, assessment_views.assessment_detail, name="assessment-detail"),
    path(ASSESSMENT + "edit/", assessment_views.assessment_edit, name="assessment-edit"),
    path(ASSESSMENT + "findings/new/", assessment_views.finding_add, name="external-finding-add"),
    path(EXTERNAL_FINDING + "edit/", assessment_views.finding_edit, name="external-finding-edit"),
    path(
        EXTERNAL_FINDING + "complete/",
        assessment_views.finding_complete,
        name="external-finding-complete",
    ),
    path(
        EXTERNAL_FINDING + "withdraw/",
        assessment_views.finding_withdraw,
        name="external-finding-withdraw",
    ),
    path(
        EXTERNAL_FINDING + "nonconformance/",
        assessment_views.finding_nonconformance,
        name="external-finding-nc",
    ),
    path(EXTERNAL_FINDING + "capa/", assessment_views.finding_capa, name="external-finding-capa"),
    path(
        EXTERNAL_FINDING + "links/<int:link_pk>/remove/",
        assessment_views.link_remove,
        name="external-link-remove",
    ),
    path(AUDIT, views.audit_detail, name="detail"),
    path(AUDIT + "plan/", views.audit_plan, name="plan"),
    path(AUDIT + "manager/", views.audit_manager, name="manager"),
    path(AUDIT + "statement/", views.audit_statement, name="statement"),
    path(AUDIT + "start/", views.audit_start, name="start"),
    path(AUDIT + "questions/new/", views.questions_add, name="questions-add"),
    path(QUESTION + "edit/", views.question_edit, name="question-edit"),
    path(QUESTION + "remove/", views.question_remove, name="question-remove"),
    path(QUESTION + "answer/", views.question_answer, name="question-answer"),
    path(AUDIT + "findings/new/", views.finding_add, name="finding-add"),
    path(FINDING + "edit/", views.finding_edit, name="finding-edit"),
    path(FINDING + "withdraw/", views.finding_withdraw, name="finding-withdraw"),
    path(FINDING + "link/", views.finding_link, name="finding-link"),
    path(FINDING + "links/<int:link_pk>/remove/", views.finding_unlink, name="finding-unlink"),
    path(FINDING + "nonconformance/", views.finding_nonconformance, name="finding-nc"),
    path(FINDING + "capa/", views.finding_capa, name="finding-capa"),
    path(FINDING + "close/", views.finding_close, name="finding-close"),
    path(AUDIT + "examined/new/", views.examined_add, name="examined-add"),
    path(AUDIT + "examined/record/", views.examined_record, name="examined-record"),
    path(AUDIT + "examined/<int:item_pk>/remove/", views.examined_remove, name="examined-remove"),
    path(AUDIT + "files/new/", views.files_add, name="files-add"),
    path(AUDIT + "files/downloads/", views.file_downloads, name="file-downloads"),
    path(FILE, views.file_download, name="file-download"),
    path(FILE + "withdraw/", views.file_withdraw, name="file-withdraw"),
    path(AUDIT + "report/prepare/", views.prepare_report, name="report-prepare"),
    path(AUDIT + "report/", views.audit_report, name="report"),
    path(AUDIT + "acknowledge/", views.audit_acknowledge, name="acknowledge"),
    path("programmes/", programme_views.programme_list, name="programme-list"),
    path("programmes/new/", programme_views.programme_create, name="programme-create"),
    path(PROGRAMME, programme_views.programme_detail, name="programme-detail"),
    path(PROGRAMME + "edit/", programme_views.programme_edit, name="programme-edit"),
    path(PROGRAMME + "items/new/", programme_views.item_add, name="programme-item-add"),
    path(ITEM + "edit/", programme_views.item_edit, name="programme-item-edit"),
    path(ITEM + "remove/", programme_views.item_remove, name="programme-item-remove"),
    path(PROGRAMME + "approve/", programme_views.programme_approve, name="programme-approve"),
    path(
        PROGRAMME + "revisions/<int:number>/",
        programme_views.programme_revision,
        name="programme-revision",
    ),
]
