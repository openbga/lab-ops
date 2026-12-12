from django.urls import include, path

from core.modules import module_view

from . import views

app_name = "privacy"
private = module_view("privacy")

urlpatterns = [
    path("incidents/", include("privacy.incident_urls")),
    path("disclosures/", include("privacy.disclosure_urls")),
    path("requests/", private(views.request_list), name="request-list"),
    path("requests/<int:pk>/", private(views.request_detail), name="request-detail"),
    path("requests/<int:pk>/register/", private(views.request_register), name="request-register"),
    path(
        "requests/<int:pk>/extend/",
        private(views.request_action),
        {"action": "extend"},
        name="request-extend",
    ),
    path(
        "requests/<int:pk>/decide/",
        private(views.request_action),
        {"action": "decide"},
        name="request-decide",
    ),
    path(
        "requests/<int:pk>/notify/",
        private(views.request_action),
        {"action": "notify"},
        name="request-notify",
    ),
    path(
        "requests/<int:pk>/correct/",
        private(views.request_action),
        {"action": "correct"},
        name="request-correct",
    ),
    path("requests/<int:pk>/checks/record/", private(views.check_record), name="check-record"),
    path(
        "requests/<int:pk>/checks/<int:check_pk>/correct/",
        private(views.check_record),
        name="check-correct",
    ),
    path("settings/", private(views.privacy_settings), name="settings"),
    path("settings/periods/<slug:kind>/edit/", private(views.period_edit), name="period-edit"),
    path("settings/methods/add/", private(views.method_add), name="method-add"),
    path(
        "settings/methods/<int:pk>/retire/",
        private(views.method_active),
        {"active": False},
        name="method-retire",
    ),
    path(
        "settings/methods/<int:pk>/restore/",
        private(views.method_active),
        {"active": True},
        name="method-restore",
    ),
]
