"""Pages of the controlled documents module, mounted at documents/ (config/urls.py). While the
module is off every address is Not found, for every method, before the CSRF check or any sign-in
and role check (core.modules.ModuleAddressMiddleware), and each view checks the switch again
(core.modules.module_view)."""

from django.urls import path as django_path

from core.modules import module_view

from . import views

app_name = "documents"
DOCUMENT = "<int:pk>/"
VERSION = DOCUMENT + "versions/<int:version_pk>/"


def path(route, view, name):
    """A module address: 404 for everyone while the module is off, and never stored by the
    browser or a proxy, refusals included."""
    return django_path(route, module_view("documents")(view), name=name)


urlpatterns = [
    path("", views.document_list, name="list"),
    path("new/", views.document_create, name="create"),
    path("master-list/", views.master_list, name="master-list"),
    path(DOCUMENT, views.document_detail, name="detail"),
    path(DOCUMENT + "edit/", views.document_edit, name="edit"),
    path(DOCUMENT + "retire/", views.document_retire, name="retire"),
    path(DOCUMENT + "review-period/", views.review_period, name="review-period"),
    path(DOCUMENT + "versions/new/", views.version_add, name="version-add"),
    path(VERSION + "send/", views.version_submit, name="version-submit"),
    path(VERSION + "approve/", views.version_approve, name="version-approve"),
    path(VERSION + "withdraw/", views.version_withdraw, name="version-withdraw"),
    path(VERSION + "effective/", views.version_schedule, name="version-schedule"),
    path(VERSION + "review/", views.version_review, name="version-review"),
    path(VERSION + "file/", views.version_file, name="version-file"),
]
