from . import plan_views as views
from .routes import VERSION, path

PLANS = VERSION + "plans/"
PLAN = PLANS + "<int:plan_pk>/"
REQUIREMENT = PLAN + "requirements/<int:requirement_pk>/"

urlpatterns = [
    path(PLANS, views.plan_list, name="plan-list"),
    path(PLANS + "new/", views.plan_create, name="plan-create"),
    path(PLAN, views.plan_detail, name="plan-detail"),
    path(PLAN + "edit/", views.plan_edit, name="plan-edit"),
    path(PLAN + "approve/", views.plan_approve, name="plan-approve"),
    path(PLAN + "requirements/new/", views.requirement_add, name="requirement-add"),
    path(REQUIREMENT + "edit/", views.requirement_edit, name="requirement-edit"),
    path(REQUIREMENT + "remove/", views.requirement_remove, name="requirement-remove"),
    path(REQUIREMENT + "evidence/", views.requirement_evidence, name="requirement-evidence"),
]
