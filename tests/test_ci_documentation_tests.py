"""For a change to documentation alone, CI runs the unit tests that tools/ci/documentation_tests.py
lists in place of the whole suite. These pin what counts as naming a documentation file, that
the listing agrees with tools/ci/plan.py about which files are documentation, how a test is
traced to the documents it reads, and that tests known to read documents are listed."""

import textwrap

import pytest

from tools.ci import documentation_tests, plan
from tools.ci.documentation_tests import ROOT, names_documentation


@pytest.mark.parametrize(
    "text",
    [
        "docs",
        "docs/product.md",
        "{}/docs/architecture.md",
        "website",
        "website/roadmap/index.html",
        "tools/website/build.py",
        "README.md",
        "product.md",
        "*.md",
    ],
)
def test_a_documentation_file_or_directory_is_named(text):
    assert names_documentation(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "docs/pages",
        "docs/pages/desk/queue.json",
        "CHANGELOG.md",
        "changelog.d/2026-12-01-controlled-documents.md",
        "static/vendor/README.md",
        ".local/review-history/round-1.md",
        "By design (docs/architecture.md, CAPA).",
        "website_build",
        "**/desk/tickets/**",  # an address pattern of a browser journey
        "desk/views.py",
    ],
)
def test_application_files_and_sentences_do_not_name_documentation(text):
    assert not names_documentation(text)


def test_the_listing_and_the_plan_agree_on_which_files_are_documentation():
    """A test that reads a file by its path is listed exactly when a change to that file alone
    runs the listed tests."""
    folders = [ROOT / "docs", ROOT / "website"]
    files = [*ROOT.glob("*.md"), *(path for folder in folders for path in folder.rglob("*"))]
    paths = [path.relative_to(ROOT).as_posix() for path in files if path.is_file()]
    assert {"README.md", "CHANGELOG.md", "docs/roadmap.md", "website/index.html"} <= set(paths)
    assert any(path.startswith("docs/pages/") for path in paths)
    differ = [path for path in paths if names_documentation(path) != plan.is_documentation(path)]
    assert not differ


# ------------------------------------------------------------------- tracing, on a small suite

SUITE = {
    "tests/conftest.py": """
        import pytest

        @pytest.fixture
        def site(tmp_path):
            return load(ROOT / "tools/website/build.py").build(tmp_path)

        @pytest.fixture
        def staff():
            return "staff"
    """,
    "tests/test_guides.py": '''
        """Documented in docs/architecture.md."""
        import pytest

        FRAME = (ROOT / "website/index.html").read_text()
        HELP = ROOT / "docs" / "pages"

        def guide():
            return (ROOT / "docs/safeguards.md").read_text()

        def first():
            return second()

        def second():
            return first() + guide()

        def test_reads_a_guide():
            assert "kept" in (ROOT / "docs/product.md").read_text()

        def test_reads_a_path_joined_from_segments():
            assert (ROOT / "docs" / "roadmap.md").exists()

        def test_reads_a_name_written_in_an_f_string(name):
            assert open(f"{ROOT}/docs/{name}.md")

        def test_uses_a_helper():
            assert guide()

        def test_uses_helpers_that_use_each_other():
            assert first()

        def test_uses_a_constant():
            assert "<html" in FRAME

        def test_uses_a_fixture_of_the_conftest(site):
            assert site

        @pytest.mark.parametrize("name", ["product.md", "architecture.md"])
        def test_is_given_the_names(name):
            assert name

        class TestNotices:
            def test_notices(self):
                assert (ROOT / "THIRD_PARTY_NOTICES.md").exists()

        def pages():
            return ROOT.rglob("*.html")

        def test_walks_the_repository():
            assert not [page for page in pages() if "<select" in page.read_text()]

        def test_lists_one_folder():
            assert list((ROOT / "desk").glob("*.html"))

        def test_reads_page_help():
            assert (ROOT / "docs" / "pages" / "desk" / "queue.json").exists() and HELP

        def test_reads_the_changelog():
            assert (ROOT / "CHANGELOG.md").exists() and ROOT / "changelog.d" / "2026-12-01-a.md"

        def test_mentions_a_guide_in_its_docstring():
            """docs/architecture.md says so."""
            assert True

        @pytest.mark.xfail(reason="By design (docs/architecture.md, CAPA).")
        def test_mentions_a_guide_in_a_sentence(staff):
            assert staff

        class TestPlain:
            def test_plain(self):
                assert True
    ''',
    "desk/tests/test_tickets.py": """
        from .. import models
        from tests.test_guides import guide, test_reads_page_help

        def test_uses_an_imported_helper():
            assert guide()

        def test_uses_an_imported_name_that_reads_no_document():
            assert test_reads_page_help
    """,
    "desk/tests/test_at_import.py": """
        import pytest

        pytest.importorskip("docs/product.md")

        def test_anything():
            assert True
    """,
    "e2e/test_site.py": """
        from test_shared import picture

        def test_uses_a_helper_of_the_journey_beside_it(page):
            page.goto(picture().as_uri())

        def test_opens_a_page(page):
            page.goto("/")
    """,
    "e2e/test_shared.py": """
        def picture():
            return ROOT / "website" / "index.html"
    """,
}


def test_a_test_is_traced_to_the_documents_it_reads(tmp_path, monkeypatch):
    for name, source in SUITE.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source))
    monkeypatch.setattr(documentation_tests, "ROOT", tmp_path)
    files = sorted(name for name in SUITE if not name.endswith("conftest.py"))

    assert documentation_tests.documentation_tests(files) == [
        "desk/tests/test_at_import.py::test_anything",
        "desk/tests/test_tickets.py::test_uses_an_imported_helper",
        "e2e/test_site.py::test_uses_a_helper_of_the_journey_beside_it",
        "tests/test_guides.py::test_reads_a_guide",
        "tests/test_guides.py::test_reads_a_path_joined_from_segments",
        "tests/test_guides.py::test_reads_a_name_written_in_an_f_string",
        "tests/test_guides.py::test_uses_a_helper",
        "tests/test_guides.py::test_uses_helpers_that_use_each_other",
        "tests/test_guides.py::test_uses_a_constant",
        "tests/test_guides.py::test_uses_a_fixture_of_the_conftest",
        "tests/test_guides.py::test_is_given_the_names",
        "tests/test_guides.py::TestNotices",
        "tests/test_guides.py::test_walks_the_repository",
    ]


# ------------------------------------------------------------------------------ the real suite


def test_tests_known_to_read_documents_are_listed():
    listed = set(documentation_tests.documentation_tests())
    assert {
        # The roadmap: this failed on a pull request that changed only the website and the roadmap.
        "desk/tests/test_review_jobs_account_and_drawn_page_confirm3.py"
        "::test_ticket_help_and_roadmap_state_the_form_details_exception",
        # The build of the website, through a fixture.
        "tests/test_website.py::test_site_builds_with_every_link_resolved",
        # docs/safeguards.md, through a helper imported from another test module.
        "tests/test_review_security_round1_confirm5.py"
        "::test_record_distinguishes_expired_authenticator_and_emailed_codes",
        # Every HTML file of the repository, the website's pages among them.
        "tests/test_controls.py::test_no_native_control_outside_its_widget",
    } <= listed
    assert all((ROOT / node.split("::")[0]).is_file() for node in listed)


def test_browser_journeys_that_open_the_website_are_listed():
    journeys = documentation_tests.browser_journey_files()
    assert "e2e/test_demo_story.py" in journeys and "e2e/conftest.py" not in journeys
    # It opens website/index.html to read the description of the picture of the Dashboard.
    assert (
        "e2e/test_review_my_work_round1_browser.py"
        "::test_hero_alternative_text_describes_the_oldest_values_in_the_picture"
    ) in documentation_tests.documentation_tests(journeys)
