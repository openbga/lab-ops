"""The presentation website (website/, built by tools/website/build.py and published to GitHub
Pages): it builds from this branch, its roadmap page is docs/roadmap.md, and what it promises
visitors matches the repository."""

import html
import importlib.util
import json
import re
from base64 import b64encode
from pathlib import Path

import pytest

from tools.website import inventory_demo

ROOT = Path(__file__).resolve().parents[1]
SITE_URL = "https://openbga.github.io/lab-ops/"


def _builder():
    spec = importlib.util.spec_from_file_location("website_build", ROOT / "tools/website/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _builder()
FRAME = (ROOT / "website/roadmap/index.html").read_text()
OVERVIEW = (ROOT / "website/index.html").read_text()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return builder.build(tmp_path_factory.mktemp("website") / "site")


def test_site_builds_with_every_link_resolved(site):
    """build() checks each local address and fragment; a broken one fails the build."""
    assert (site / "index.html").is_file() and (site / "roadmap" / "index.html").is_file()
    assert "plausible" not in (site / "index.html").read_text()


def test_inventory_guide_comes_from_the_operator_documentation(site):
    landing = (site / "inventory/index.html").read_text()
    assert 'href="guide.html"' in landing
    assert 'href="guide.html#try-the-demonstration"' in landing
    guide = (site / "inventory/guide.html").read_text()
    assert "<!-- inventory:" not in guide
    source = ROOT / "docs/inventory.md"
    intro, sections = builder.parse_sections(source.read_text(), source.name)
    assert builder.render_blocks(intro, "Inventory") in guide
    assert len(sections) >= 4
    for section in sections:
        assert f'href="#{section.slug}"' in guide
        for part in (section, *section.items):
            assert f'id="{part.slug}"' in guide
            assert builder.render_blocks(part.blocks, builder.plain(part.title)) in guide
    assert "WP-031" in guide and "GL-042" in guide and "demo_supervisor" in guide


def test_offline_inventory_demo_embeds_every_step_at_both_sizes_and_themes(site, tmp_path):
    views = ("1366-light", "1366-dark", "390-light", "390-dark")
    screens = []
    for view in views:
        folder = tmp_path / "inventory" / view
        folder.mkdir(parents=True)
        for name, *_ in inventory_demo.STEPS:
            content = f"{view}/{name}".encode()
            (folder / f"{name}.png").write_bytes(content)
            screens.append(b64encode(content).decode("ascii"))
    page = inventory_demo.render(tmp_path, site / "assets")
    assert page.count("<picture") == page.count("data-description=") == 12
    assert all(f'data:image/png;base64,{screen}"' in page for screen in screens)
    assert "data:font/woff2;base64," in page and "SIL OPEN FONT LICENSE" in page
    assert "data:image/svg+xml;base64," in page
    assert not re.search(r'(?:srcset|src|href)="(?!data:)', page)
    assert "GL-042" in page and "WP-031" in page
    # An incomplete capture must fail the build, even if only one phone screen is missing.
    (folder / "received.png").unlink()
    with pytest.raises(FileNotFoundError, match="received.png"):
        inventory_demo.render(tmp_path, site / "assets")


def test_roadmap_page_shows_the_roadmap_of_this_branch(site):
    """Each section, planned item and table row of docs/roadmap.md is on the page."""
    _, sections = builder.parse_roadmap((ROOT / "docs/roadmap.md").read_text())
    page = (site / "roadmap" / "index.html").read_text()
    # What a visitor reads: a name can carry a link or code, which the page marks up.
    words = html.unescape(re.sub(r"<[^>]+>", "", page))
    assert {"built", "next", "later"} <= {section.slug for section in sections}
    for section in sections:
        assert f'id="{section.slug}"' in page
        names = [item.title for item in section.items]
        for part in [section, *section.items]:
            names += [row[0] for kind, *rest in part.blocks if kind == "table" for row in rest[1]]
        for name in names:
            assert builder.plain(name) in words, name
    assert "<!-- roadmap:" not in page


ITEMS = """# Roadmap

Planned work, without dates. See the [product scope](product.md).

## Built

| Area | What is in place |
| --- | --- |
| Desk | Tickets & replies |

## Next

### Email channel: replies out

- **Delivers:** replies by email, set with `EMAIL_HOST`.
- **Depends on:** [scheduled jobs](#scheduled-jobs).
- **Leaves out:** text messages.

### Scheduled jobs

- **Delivers:** retries.
  Continued on a second line.

## Exploring

Not ready to build. Each waits for evidence.

- A rating after a ticket is resolved.
- A shift handover log.
"""


def test_roadmap_items_render_as_cards_with_their_fields():
    page = builder.render_roadmap(FRAME, ITEMS)
    assert '<li id="email-channel-replies-out">' in page
    assert "<dt>Delivers</dt><dd>replies by email, set with <code>EMAIL_HOST</code>.</dd>" in page
    assert '<dd><a href="#scheduled-jobs">scheduled jobs</a>.</dd>' in page
    assert "<dd>retries. Continued on a second line.</dd>" in page
    assert "<li>A shift handover log.</li>" in page
    assert "Tickets &amp; replies" in page
    # Links to other documents lead to the file on the main branch.
    assert 'href="https://github.com/openbga/lab-ops/blob/main/docs/product.md"' in page


def test_roadmap_summary_names_each_stage_and_counts_the_rest():
    many = "## Next\n\n" + "\n\n".join(f"### Item {n}\n\n- **Delivers:** x." for n in range(9))
    page = builder.render_roadmap(FRAME, ITEMS.split("## Next")[0] + many)
    board = page.split('aria-label="Roadmap at a glance">')[1].split("</nav>")[0]
    assert "<li>Desk</li>" in board  # a stage without items lists its table's first column
    assert '<li><a href="#item-5">Item 5</a></li>' in board and "Item 6" not in board
    assert '<li class="more">and 3 more</li>' in board
    # A stage with neither shows its opening sentence.
    assert "<p>Not ready to build.</p>" in builder.render_roadmap(FRAME, ITEMS)


def test_stacked_tables_repeat_column_labels_only_for_multiple_values():
    table = """## Built

| Area | Owner & contact | **Stage** |
| --- | --- | --- |
| Team | Pat | Active |
"""
    page = builder.render_roadmap(FRAME, table)
    assert '<span class="cell-label" aria-hidden="true">Owner &amp; contact</span>Pat' in page
    assert '<span class="cell-label" aria-hidden="true">Stage</span>Active' in page
    assert 'class="cell-label"' not in builder.render_roadmap(FRAME, ITEMS)


def test_industry_comparison_keeps_its_column_labels_on_phones(site):
    """The overview writes its own phone labels, unlike the generated roadmap tables."""
    page = (site / "index.html").read_text()
    assert 'href="#industries"' in page
    table = page.split('id="industries"', 1)[1].split("</table>", 1)[0]
    headings = re.findall(r'<th scope="col">([^<]+)</th>', table)
    assert len(headings) == 3
    rows = re.findall(r'<th scope="row">([^<]+)</th>(.*?)</tr>', table, re.S)
    assert {"Clinical laboratories", "Quality management (QM)"} <= {name for name, _ in rows}
    for name, cells in rows:
        labels = re.findall(r'<span class="cell-label" aria-hidden="true">([^<]+)</span>', cells)
        assert labels == headings[1:], name


def test_feature_index_links_every_built_topic_beyond_the_board_preview():
    topics = "\n\n".join(f"### Topic & {n}\n\nDescription." for n in range(8))
    page = builder.render_roadmap(FRAME, f"## Built\n\n{topics}")
    board = page.split('aria-label="Roadmap at a glance">')[1].split("</nav>")[0]
    assert '<a href="#built">All 8 topics</a>' in board and "Topic &amp; 7" not in board
    index = page.split('<nav class="feature-index"', 1)[1].split("</nav>", 1)[0]
    for n in range(8):
        assert f'<a href="#topic--{n}">Topic &amp; {n}</a>' in index
        assert f'<li id="topic--{n}">' in page


@pytest.mark.parametrize(
    "markdown, message",
    [
        ("## Next\n\n#### Too deep\n", "use ## for a section"),
        ("## Next\n\n- one\n  - nested\n", "keep lists flat"),
        ("## Next\n\n| A | B |\n| --- | --- |\n| only one |\n", "same number of cells"),
        ("## Next\n\nSee [the plan](missing.md).\n", "not a file in this project"),
        ("## Notes\n\nNothing staged.\n", "none of the sections"),
    ],
)
def test_roadmap_the_page_cannot_show_is_refused(markdown, message):
    with pytest.raises(builder.SiteError, match=message):
        builder.render_roadmap(FRAME, markdown)


def test_broken_local_links_fail_the_check(tmp_path):
    (tmp_path / "index.html").write_text(
        '<a href="missing/">x</a><a href="#nowhere">y</a><img src="https://example.invalid/a.png">'
    )
    with pytest.raises(builder.SiteError) as error:
        builder.check_site(tmp_path)
    assert "missing/ leads to no file" in str(error.value)
    assert "#nowhere names an id" in str(error.value)
    assert "example.invalid" not in str(error.value)


def test_only_the_published_copy_counts_visits(tmp_path):
    published = builder.build(tmp_path / "published", analytics=True)
    for page in published.rglob("*.html"):
        assert page.read_text().count("plausible.io/js/") == 1
    assert "plausible" not in OVERVIEW + FRAME


def test_workflow_guides_are_reachable_and_have_distinct_search_previews(site):
    readme = (ROOT / "README.md").read_text()
    titles, descriptions = set(), set()
    guides = ("help-desk/", "client-portal/", "client-records/", "complaints/", "inventory/")
    for slug in ("", *guides):
        page = (site / slug / "index.html").read_text()
        if slug:
            assert f'href="{slug}"' in OVERVIEW
            assert 'href="../"' in page
            assert 'href="https://openbga-lab-ops.onrender.com/"' in page
            for destination in guides:
                assert f'href="../{destination}"' in page
            assert f'href="../{slug}" aria-current="page"' in page
        assert f'<link rel="canonical" href="{SITE_URL}{slug}">' in page
        assert page.count("<h1 ") == 1
        assert "plausible.io/js/" not in page
        title = re.search(r"<title>(.+?)</title>", page)[1]
        description = re.search(r'<meta name="description" content="([^"]+)">', page)[1]
        assert title not in titles and description not in descriptions
        titles.add(title)
        descriptions.add(description)
        for account in re.findall(r"<code>(demo_\w+)</code>", page):
            assert f"`{account}`" in readme, account


def test_guides_keep_shared_screenshot_descriptions_in_sync(site):
    """A refreshed demo screenshot can change the counts described on both pages."""
    shot = re.compile(r'<img\b[^>]*src="(?:\.\./)?assets/shots/([^"]+)"[^>]*alt="([^"]+)"')
    overview = dict(shot.findall(OVERVIEW))
    for guide in site.glob("*/index.html"):
        for filename, description in shot.findall(guide.read_text()):
            if filename in overview:
                assert description == overview[filename], guide.parent.name


def test_structured_data_says_the_software_is_free_and_agpl(site):
    block = re.search(r'<script type="application/ld\+json">(.*?)</script>', OVERVIEW, re.S)
    data = json.loads(block[1])
    assert data["@type"] == "SoftwareApplication" and data["name"] == "OpenBGA Lab Ops"
    assert data["isAccessibleForFree"] is True
    assert data["offers"] == {"@type": "Offer", "price": "0", "priceCurrency": "USD"}
    assert data["license"] == "https://spdx.org/licenses/AGPL-3.0-only.html"
    assert 'license = "AGPL-3.0-only"' in (ROOT / "pyproject.toml").read_text()
    assert data["url"] == SITE_URL
    for key in ("image", "screenshot"):
        assert data[key].startswith(SITE_URL)
        assert (site / data[key].removeprefix(SITE_URL)).is_file(), data[key]


def test_trial_commands_are_the_readme_commands():
    """The overview repeats the Docker trial from the README; the two must not drift apart."""
    block = re.search(r"<pre><code>(.*?)</code></pre>", OVERVIEW, re.S)[1]
    commands = html.unescape(re.sub(r"<[^>]+>", "", block)).replace("\\\n  ", "")
    readme = (ROOT / "README.md").read_text()
    for line in commands.splitlines():
        assert line in readme, line
    for account in re.findall(r"<code>(demo_\w+)</code>", OVERVIEW):
        assert f"`{account}`" in readme, account
