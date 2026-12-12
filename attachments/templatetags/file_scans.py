"""Show only the scan status and the application's fixed explanation."""

from django import template
from django.utils.html import format_html

from attachments.scanning import state

register = template.Library()
register.simple_tag(state, name="file_scan")


@register.simple_tag
def scan_label(scan):
    # Keep the hold and its reason together, including in portable and print views.
    if not scan.available:
        return format_html("<strong>{}</strong>", scan.description)
    return scan.description
