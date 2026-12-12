"""All meeting and action pages share the module switch."""

from django.urls import path

from core.modules import module_view

from . import views

app_name = "management_reviews"
page = module_view(app_name)
action = "actions/<int:pk>/"

urlpatterns = [
    path("", page(views.register), name="list"),
    path("actions/", page(views.register), {"personal": True}, name="my-actions"),
    path("new/", page(views.create), name="create"),
    path("<int:pk>/", page(views.detail), name="detail"),
    path("<int:pk>/edit/", page(views.edit), name="edit"),
    path("<int:pk>/actions/new/", page(views.action_add), name="action-add"),
    path(action, page(views.action_detail), name="action-detail"),
    path(action + "edit/", page(views.action_edit), name="action-edit"),
    path(action + "complete/", page(views.action_complete), name="action-complete"),
    path(action + "withdraw/", page(views.action_withdraw), name="action-withdraw"),
]
