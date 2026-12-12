"""Assertions for the navigation and record panels on quality pages."""


def assert_counted_panel(response, heading_id, title, count):
    """The link in On this page and the panel it opens agree, including zero counts."""
    sidebar, content = response.content.decode().split("<main", 1)
    assert f'href="#{heading_id}">{title} ({count})</a>' in sidebar
    assert f'id="{heading_id}">{title}</h2><span class="vr-count">{count}</span>' in content
