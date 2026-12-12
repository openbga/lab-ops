"""Checklists share one module switch. Follow-ups also check the target module."""

from django.urls import path

from core.modules import module_view

from . import views
from .followup_views import followup_urls

app_name = "checklists"
page = module_view(app_name)

urlpatterns = [
    path("", page(views.register), name="list"),
    path("templates/", page(views.templates), name="templates"),
    path("templates/new/", page(views.create), name="create"),
    path("templates/<int:pk>/", page(views.template), name="template"),
    path("templates/<int:pk>/retire/", page(views.retire), name="retire"),
    path("<int:pk>/", page(views.detail), name="detail"),
    path("<int:pk>/items/<int:position>/", page(views.result), name="result"),
    path("<int:pk>/sign/", page(views.sign), name="sign"),
    path("<int:pk>/cancel/", page(views.cancel), name="cancel"),
    *followup_urls,
]
