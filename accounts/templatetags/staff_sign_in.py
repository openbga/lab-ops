"""Expose availability to the public entrance without exposing the provider configuration."""

from django import template

register = template.Library()


@register.simple_tag
def staff_sign_in_enabled():
    from accounts import oidc

    return oidc.provider() is not None
