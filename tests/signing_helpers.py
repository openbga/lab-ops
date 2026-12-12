"""Current signing details for synthetic form submissions in application tests."""

from core.signing_policy import policy


def signing_data(user, password):
    return {
        "confirm_username": user.username,
        "confirm_password": password,
        "signing_policy_revision": policy().revision,
    }


def history_fields(actor, family, pk, *, kinds=None):
    """Submit the history the staff member reviewed with a synthetic signing reason."""
    from core.history import read_history

    return {
        "history_boundary": read_history(actor, family, pk, kinds=kinds).boundary,
        "reason": "Checked the recorded facts and supporting evidence.",
    }
