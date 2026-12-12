"""Checklists share one module switch. Follow-ups also check the target module."""

from django.urls import path

from core.modules import module_view

from . import views
from .followup_views import followup_urls
from .onboarding import views as onboarding

app_name = "checklists"
page = module_view(app_name)

client = "onboarding/clients/<int:pk>/"
run = "onboarding/<int:pk>/"
step = run + "steps/<int:step_pk>/"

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
    path(client, page(onboarding.register), name="onboarding-list"),
    path(client + "start/", page(onboarding.start), name="onboarding-start"),
    path(run, page(onboarding.detail), name="onboarding-detail"),
    path(step + "assign/", page(onboarding.assign), name="onboarding-assign"),
    path(step + "record/", page(onboarding.record), name="onboarding-record"),
    path(run + "finish/", page(onboarding.finish), name="onboarding-finish"),
    path(run + "cancel/", page(onboarding.cancel), name="onboarding-cancel"),
]
