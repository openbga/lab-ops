from . import history_urls, plan_urls, release_urls, testing_urls
from . import register_views as views
from .routes import SYSTEM, VERSION, path

app_name = "labeval"

urlpatterns = [
    path("", views.system_list, name="system-list"),
    path("new/", views.system_create, name="system-create"),
    path("risk/", views.risk_list, name="risk-list"),
    path("risk/new/", views.risk_add, name="risk-add"),
    path("risk/<int:pk>/retire/", views.risk_retire, name="risk-retire"),
    path(SYSTEM, views.system_detail, name="system-detail"),
    path(SYSTEM + "owner/", views.system_owner, name="system-owner"),
    path(SYSTEM + "versions/new/", views.version_add, name="version-add"),
    path(VERSION + "withdraw/", views.version_withdraw, name="version-withdraw"),
    *plan_urls.urlpatterns,
    *testing_urls.urlpatterns,
    *release_urls.urlpatterns,
    *history_urls.urlpatterns,
]
