"""Check the work identifier and its accessible description in the rendered Due row."""

from django.test.html import parse_html


def _elements(node, tag):
    for child in node.children:
        if not isinstance(child, str):
            if child.name == tag:
                yield child
            yield from _elements(child, tag)


def assert_work_link(response, url, number):
    for row in _elements(parse_html(response.text), "tr"):
        for link in _elements(row, "a"):
            attrs = dict(link.attributes)
            if attrs.get("href") != url or link.children != [number]:
                continue
            description = attrs.get("aria-describedby")
            assert description
            assert any(
                dict(cell.attributes).get("id") == description and cell.children
                for cell in _elements(row, "td")
            )
            return
    raise AssertionError(f"Missing link from {number} to {url} in the Due table")
