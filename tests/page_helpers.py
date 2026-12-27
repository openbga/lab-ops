"""Helpers for assertions on rendered staff pages."""


def table_body(html):
    """Read the list rows without matching labels in the menu, filters or Help."""
    start = html.index("<tbody", html.index("<main"))
    return html[start : html.index("</tbody>", start)]
