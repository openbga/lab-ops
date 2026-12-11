from django.urls import path

from . import views

app_name = "routing"

urlpatterns = [
    path("", views.rule_list, name="rule-list"),
    path("new/", views.rule_create, name="rule-create"),
    path("try/", views.rule_try, name="rule-try"),
    path("<int:pk>/", views.rule_detail, name="rule-detail"),
    path("<int:pk>/edit/", views.rule_change, name="rule-change"),
    path("<int:pk>/move/", views.rule_move, name="rule-move"),
    path("<int:pk>/retire/", views.rule_retire, name="rule-retire"),
]
