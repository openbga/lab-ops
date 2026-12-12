from django.urls import path

from . import views

app_name = "retention"
urlpatterns = [
    path("review/", views.review, name="review"),
    path("period/<slug:category>/", views.period, name="period"),
    path("hold/<slug:source>/<str:record_id>/", views.hold, {"held": True}, name="hold"),
    path("release/<slug:source>/<str:record_id>/", views.hold, {"held": False}, name="release"),
]
