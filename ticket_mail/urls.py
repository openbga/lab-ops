from django.urls import path

from . import views

app_name = "ticket_mail"

urlpatterns = [
    path("", views.settings, name="settings"),
    path("edit/", views.edit, name="edit"),
    path("held/", views.held, name="held"),
    path("held/<int:pk>/", views.message, name="review"),
    path("held/<int:pk>/release/", views.decide, {"release": True}, name="release"),
    path("held/<int:pk>/dismiss/", views.decide, {"release": False}, name="dismiss"),
]
