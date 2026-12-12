from django.urls import path

from . import admin_views

app_name = "inbound_admin"

urlpatterns = [
    path("", admin_views.index, name="index"),
    path("<int:system_id>/connect/", admin_views.connect, name="connect"),
    path("<int:system_id>/", admin_views.detail, name="detail"),
    path("<int:system_id>/policy/", admin_views.policy, name="policy"),
    path("<int:system_id>/tokens/issue/", admin_views.issue, name="issue"),
    path("<int:system_id>/tokens/<uuid:token_id>/revoke/", admin_views.revoke, name="revoke"),
]
