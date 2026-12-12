from functools import partial

from . import history_views as views
from .routes import SYSTEM, VERSION, path

CHANGES = SYSTEM + "changes/<int:change_pk>/"

urlpatterns = [
    path("reviews/", views.review_list, name="review-list"),
    path(SYSTEM + "history/", views.history_detail, name="history"),
    path(SYSTEM + "changes/new/", views.change_add, name="change-add"),
    path(CHANGES + "waive/", views.change_waive, name="change-waive"),
    path(CHANGES + "validate/", views.change_validate, name="change-validate"),
    path(SYSTEM + "records/new/", views.record_link, name="record-link"),
    path(SYSTEM + "records/<int:link_pk>/remove/", views.record_unlink, name="record-unlink"),
    path(SYSTEM + "reviews/interval/", views.review_interval, name="review-interval"),
    path(SYSTEM + "reviews/sign/", views.review_sign, name="review-sign"),
    path(SYSTEM + "reviews/<int:review_pk>/", views.review_detail, name="review-detail"),
    path(SYSTEM + "retire/", views.system_retire, name="system-retire"),
    path(VERSION + "package/print/", views.package, name="package-print"),
    path(
        VERSION + "package/archive/", partial(views.package, archive=True), name="package-archive"
    ),
]
