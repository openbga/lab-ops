from django.urls import path

from . import client_views

app_name = "client_approvals"
urlpatterns = [
    path("<int:pk>/decide/", client_views.decide, name="decide"),
    path(
        "<int:pk>/record-external/",
        client_views.staff_action,
        {"action": "record-external"},
        name="record-external",
    ),
    path(
        "tickets/<int:pk>/request-change/",
        client_views.staff_action,
        {"action": "request-change"},
        name="request-change",
    ),
]
