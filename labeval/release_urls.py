from . import release_views as views
from .routes import VERSION, path

RELEASE = VERSION + "release/"

urlpatterns = [
    path(RELEASE, views.release_detail, name="release-detail"),
    path(RELEASE + "exceptions/new/", views.exception_add, name="exception-add"),
    path(
        RELEASE + "exceptions/<int:exception_pk>/resolve/",
        views.exception_resolve,
        name="exception-resolve",
    ),
    path(RELEASE + "readiness/new/", views.readiness_add, name="readiness-add"),
    path(
        RELEASE + "readiness/<int:item_pk>/answer/", views.readiness_answer, name="readiness-answer"
    ),
    path(RELEASE + "sign/", views.release_sign, name="release-sign"),
    path(RELEASE + "<int:decision_pk>/confirm/", views.release_sign, name="release-confirm"),
]
