from . import testing_views as views
from .routes import VERSION, path

PLAN = VERSION + "plans/<int:plan_pk>/"
TEST = PLAN + "tests/<int:test_pk>/"
RUN = TEST + "runs/<int:run_pk>/"

urlpatterns = [
    path(PLAN + "coverage/", views.coverage, name="coverage"),
    path(PLAN + "tests/add/", views.testing_form, name="test-add"),
    path(TEST, views.test_detail, name="test-detail"),
    path(TEST + "runs/add/", views.testing_form, name="run-add"),
    path(RUN + "correct/", views.testing_form, name="run-correct"),
    path(RUN + "evidence/<int:evidence_pk>/", views.run_evidence, name="run-evidence"),
]
