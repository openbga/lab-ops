from django.urls import path

from . import views

app_name = "declarations"
urlpatterns = [
    path("", views.register, name="list"),
    path("assign/", views.assign, name="assign"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/sign/", views.sign, name="sign"),
    path("<int:pk>/stop/", views.manage, name="stop"),
    path("<int:pk>/review/<int:response_id>/", views.manage, name="review"),
]
