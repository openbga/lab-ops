class ExportUnavailable(Exception):
    """A record could not be prepared. The message may be shown to the operator."""


class ConfirmationRequired(Exception):
    """The operator must confirm their identity before including protected details."""
