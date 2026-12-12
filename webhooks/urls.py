from django.urls import path

from . import views

app_name = "webhooks"
urlpatterns = [
    path("<int:system_id>/", views.detail, name="detail"),
    path("<int:system_id>/<slug:destination>/", views.configure, name="configure"),
    path(
        "<int:system_id>/<slug:destination>/stop/",
        views.configure,
        {"stop": True},
        name="stop",
    ),
]
