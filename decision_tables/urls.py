from django.urls import path

from . import views

app_name = "decision_tables"
urlpatterns = [
    path("", views.table_list, name="table-list"),
    path("new/", views.upload, name="table-create"),
    path("csv-reference/", views.table_reference, name="table-reference"),
    path("csv-reference/<str:column>/", views.column_reference, name="column-reference"),
    path("<int:pk>/", views.table_detail, name="table-detail"),
    path("<int:pk>/import/", views.upload, name="table-import"),
    path("<int:pk>/versions/<int:number>/csv/", views.version_export, name="version-export"),
]
