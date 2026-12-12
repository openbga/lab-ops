from django.urls import path

from . import ticket_views, views

app_name = "pickups"

SITE = "clients/<int:client_id>/sites/<int:site_id>/"

urlpatterns = [
    path(SITE, views.site, name="site"),
    path(SITE + "new/", views.create, name="create"),
    path(SITE + "<int:schedule_id>/stop/", views.stop, name="stop"),
    path("tickets/<int:pk>/", ticket_views.outcome, name="outcome"),
]
