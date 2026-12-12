from django.urls import path

from . import views

app_name = "work_time"

urlpatterns = [
    path("<int:pk>/add/", views.time_entry, name="add"),
    path("<int:pk>/<int:record_id>/correct/", views.time_entry, name="correct"),
    path("settings/", views.settings, name="settings"),
]
