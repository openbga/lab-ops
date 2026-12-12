"""Open every registered form in the state and role required by its action."""

import pytest
from accessibility import Audit
from test_form_dialog import form_examples

from core.form_surfaces import FORM_SURFACES

pytestmark = pytest.mark.django_db(transaction=True)


def test_form_dialog_accessibility(page, view, demo, settings, monkeypatch):
    audit = Audit(page, view)
    for username, examples in form_examples(settings, monkeypatch).items():
        audit.sign_in(username, demo.password)
        for route, url in examples.items():
            audit.visit(route, url)
    audit.finish(FORM_SURFACES)
