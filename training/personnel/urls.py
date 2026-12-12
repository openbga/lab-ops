from django.urls import path

from . import views

app_name = "personnel"
urlpatterns = [
    path("supervisor/", views.entry_form, {"name": "supervisor"}, name="supervisor"),
    path("position/", views.entry_form, {"name": "position"}, name="position"),
    path("credentials/new/", views.entry_form, {"name": "create"}, name="create"),
    path("credentials/<int:pk>/", views.detail, name="detail"),
    path("credentials/<int:pk>/correct/", views.entry_form, {"name": "edit"}, name="edit"),
    path("credentials/<int:pk>/withdraw/", views.entry_form, {"name": "withdraw"}, name="withdraw"),
    path("credentials/<int:pk>/files/<int:file_id>/", views.file, name="file"),
]
