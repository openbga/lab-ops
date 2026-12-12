from django.urls import path

from . import views
from .follow_up import follow_up

app_name = "client_notices"
urlpatterns = [
    path("", views.notice_list, name="list"),
    path("new/", views.notice_create, name="create"),
    path("<int:pk>/", views.notice_detail, name="detail"),
    path("<int:pk>/withdraw/", views.notice_withdraw, name="withdraw"),
    path("recipients/<int:recipient_pk>/follow-up/", follow_up, name="follow-up"),
]
