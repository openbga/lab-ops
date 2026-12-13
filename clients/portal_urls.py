from django.urls import path

from client_notices import portal as notice_views
from desk import portal_views
from documents import instruction_views

from . import portal

app_name = "portal"
urlpatterns = [
    path("", portal.home, name="home"),
    path("notices/", notice_views.notices, name="notices"),
    path("notices/<int:pk>/", notice_views.notice, name="notice"),
    path("instructions/", instruction_views.instructions, name="instructions"),
    path(
        "instructions/<int:pk>/file/", instruction_views.instruction_file, name="instruction-file"
    ),
    path("requests/", portal_views.request_list, name="request-list"),
    path("requests/new/", portal_views.request_create, name="request-create"),
    path("requests/<str:number>/", portal_views.request_detail, name="request-detail"),
    path(
        "requests/<str:number>/ratings/<int:resolution_id>/",
        portal_views.request_rate,
        name="request-rate",
    ),
    path("requests/<str:number>/reply/", portal_views.request_reply, name="request-reply"),
]
