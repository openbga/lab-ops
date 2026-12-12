from django.urls import path

from . import record_history_views

app_name = "record_history"

urlpatterns = [
    path("<slug:family>/<int:pk>/", record_history_views.detail, name="detail"),
    path("<slug:family>/<int:pk>/print/", record_history_views.printable, name="print"),
    path("<slug:family>/<int:pk>/csv/", record_history_views.csv_download, name="csv"),
]
