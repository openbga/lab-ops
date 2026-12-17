"""Announcements showing now for whoever is looking at the page.

  {% load announcements %}{% announcements %}
  {% announcements placement="aside" %}   sign-in page, beside the form

Used on the sign-in page, the staff dashboard and the client portal home page. The audience is
taken from the request's account in core.announcements, not from the page that renders the tag.
The `announcement_text` filter renders a message: plain text, with **bold** as its only mark and
web addresses as links.
"""

import re

from django import template
from django.template.defaultfilters import linebreaksbr
from django.utils.html import urlize
from django.utils.safestring import mark_safe

from core.announcements import announcements_for

register = template.Library()

# **words** on one line, with no space just inside the marks.
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")


@register.filter
def announcement_text(value):
    """An announcement's message as HTML: **words** wrapped as <strong>, web and email addresses
    linked (opening in the same tab) and line breaks kept. No other markup; marks without a pair
    stay as typed.

    The bold marks split the text, and Django's urlize escapes every part of it as it links the
    addresses (autoescape), so a <strong> tag is never written inside a link's address; an
    address containing a pair of marks ends at the first. urlize is given the text unescaped so
    that it sees the quotes and angle brackets around an address."""
    # Plain, bold, plain, ...: the odd parts were inside marks.
    parts = [urlize(part, autoescape=True) for part in BOLD.split(str(value))]
    html = "".join(f"<strong>{part}</strong>" if i % 2 else part for i, part in enumerate(parts))
    return linebreaksbr(mark_safe(html))


@register.inclusion_tag("includes/announcements.html", takes_context=True)
def announcements(context, placement=""):
    """placement="aside": the sign-in page's box beside the form, which keeps the form's height and
    scrolls inside (layouts/entrance.html, entrance_aside)."""
    user = getattr(context.get("request"), "user", None)
    return {
        "announcements": list(announcements_for(user)) if user is not None else [],
        "placement": placement,
    }
