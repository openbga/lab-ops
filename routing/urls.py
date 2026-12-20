from django.urls import path

from . import placement_views, views

app_name = "routing"

urlpatterns = [
    path("placement/", placement_views.placement_list, name="placement-list"),
    path("placement/new/", placement_views.placement_create, name="placement-create"),
    path("placement/<int:pk>/edit/", placement_views.placement_change, name="placement-change"),
    path("placement/<int:pk>/retire/", placement_views.placement_retire, name="placement-retire"),
    path("placement/try/", placement_views.placement_try, name="placement-try"),
    path("placement/import/", placement_views.placement_import, name="placement-import"),
    path("", views.rule_list, name="rule-list"),
    path("new/", views.rule_create, name="rule-create"),
    path("check/", views.rule_check, name="rule-check"),
    path("try/", views.rule_try, name="rule-try"),
    path("<int:pk>/", views.rule_detail, name="rule-detail"),
    path("<int:pk>/edit/", views.rule_change, name="rule-change"),
    path("<int:pk>/move/", views.rule_move, name="rule-move"),
    path("<int:pk>/retire/", views.rule_retire, name="rule-retire"),
]
