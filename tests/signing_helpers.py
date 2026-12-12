"""Current signing details for synthetic form submissions in application tests."""

from core.signing_policy import policy


def signing_data(user, password):
    return {
        "confirm_username": user.username,
        "confirm_password": password,
        "signing_policy_revision": policy().revision,
    }
