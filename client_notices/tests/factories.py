"""Post through the same review and publication services as the staff form."""

from client_notices import services
from client_notices.selectors import today


def post_notice(actor, *, client=None, site=None, **overrides):
    fields = {
        "title": "Office hours",
        "body": "The service desk opens at nine.",
        "starts_on": today(overrides.get("happened_at")),
        "requires_acknowledgement": True,
        **overrides,
    }
    if client:
        fields["client_ids"] = [client.pk]
    if site:
        fields["site_ids"] = [site.pk]
    review = services.preview(actor, **fields)
    return services.publish(actor, token=review.token, **fields)
