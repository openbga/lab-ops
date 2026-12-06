"""Exercise the adopted route matrix with overlapping audit and programme sequences."""

import pytest
from django.urls import resolve

from internal_audits.tests import test_review_audits_round1_scoping as scoping
from internal_audits.tests.test_programme_services import write
from internal_audits.tests.test_review_audits_round1_access import addresses as addresses


@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_nested_route_matrix_with_independent_parent_sequences(
    modules_on, sup, client, make_audit, request
):
    # The address fixture writes three audits and one programme. Three programmes before
    # that fixture give the fourth audit and its programme the same ordinary numeric ID.
    for number in range(3):
        write(sup, title=f"Earlier programme {number + 1}")
    routes = request.getfixturevalue("addresses")
    another_audit = make_audit()
    assert another_audit.pk == resolve(routes["programme-detail"]).kwargs["pk"]
    scoping.test_nested_addresses_require_the_same_audit_and_finding(
        client, routes, sup, lambda: another_audit
    )
