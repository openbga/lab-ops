from django.urls import path

from core.modules import module_view

from . import incident_views as views

private = module_view("privacy")
urlpatterns = [
    path("", private(views.incident_list), name="incident-list"),
    path("new/", private(views.incident_form), name="incident-create"),
    path("<int:pk>/", private(views.incident_detail), name="incident-detail"),
    path("<int:pk>/update/", private(views.incident_form), name="incident-update"),
]
