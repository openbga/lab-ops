"""CI decides which suites a run of the checks workflow needs from tools/ci/plan.py: a tree that
passed is not tested again, and a change to documentation alone runs the tests that read
documentation. These pin which files count as documentation, the decision for each kind of run,
which records are trusted, the Git commands the decision reads, and that the workflow asks for
the suites by the names the plan gives them."""

import io
import json
import os
import subprocess
import urllib.error

import pytest
import yaml

from tools.ci import plan

TREE = "a" * 40
BASE = "b" * 40
FULL_RECORD = plan.record_name(plan.FULL, TREE)
DOCUMENTATION_RECORD = plan.record_name(plan.DOCUMENTATION, TREE)


def records(*names):
    """`recorded(tree, suites)` for a repository that holds the named records."""

    def recorded(tree, suites):
        return bool(tree) and any(plan.record_name(kind, tree) in names for kind in suites)

    return recorded


# ------------------------------------------------------------------ what is documentation


@pytest.mark.parametrize(
    "path",
    [
        "docs/roadmap.md",
        "docs/architecture.md",
        "website/index.html",
        "website/roadmap/index.html",
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "THIRD_PARTY_NOTICES.md",
    ],
)
def test_documentation_is_the_guides_the_website_and_top_level_markdown(path):
    assert plan.is_documentation(path)


@pytest.mark.parametrize(
    "path",
    [
        "docs/pages/desk/queue.json",  # in-application help, shipped in the image
        "CHANGELOG.md",  # read by core/changelog.py
        "changelog.d/2026-12-01-controlled-documents.md",
        "desk/views.py",
        "tests/test_website.py",
        "tools/website/build.py",
        "static/vendor/README.md",
        ".github/workflows/checks.yml",
        ".github/PULL_REQUEST_TEMPLATE.md",
        "pyproject.toml",
        "LICENSE",
        "docs",
    ],
)
def test_everything_else_runs_every_suite(path):
    assert not plan.is_documentation(path)


def test_the_application_reads_no_top_level_markdown_but_the_changelog():
    """CHANGELOG.md is left out of documentation because core/changelog.py reads it."""
    from core import changelog

    assert changelog.CHANGELOG.name in plan.APPLICATION_MARKDOWN
    assert changelog.CHANGELOG.parent == plan.ROOT


# ----------------------------------------------------------------------------- the decision


@pytest.mark.parametrize(
    ("changed", "held", "expected"),
    [
        (["desk/views.py"], [], (plan.FULL, FULL_RECORD)),
        (["docs/roadmap.md", "desk/views.py"], [], (plan.FULL, FULL_RECORD)),
        ([], [], (plan.FULL, FULL_RECORD)),
        (None, [], (plan.FULL, FULL_RECORD)),
        (
            ["docs/roadmap.md"],
            [plan.record_name(plan.FULL, BASE)],
            (plan.DOCUMENTATION, DOCUMENTATION_RECORD),
        ),
        (
            ["docs/roadmap.md", "website/index.html"],
            [plan.record_name(plan.DOCUMENTATION, BASE)],
            (plan.DOCUMENTATION, DOCUMENTATION_RECORD),
        ),
        # The documentation tests run, but they do not vouch for a tree nothing vouched for.
        (["docs/roadmap.md"], [], (plan.DOCUMENTATION, "")),
        # A record of the pull request's own tree changes nothing: a re-run tests it again.
        (["desk/views.py"], [FULL_RECORD], (plan.FULL, FULL_RECORD)),
    ],
)
def test_a_pull_request_runs_the_documentation_tests_for_documentation_alone(
    changed, held, expected
):
    assert plan.decide("pull_request", TREE, BASE, changed, records(*held))[:2] == expected


@pytest.mark.parametrize(
    ("changed", "base", "held", "expected"),
    [
        (["desk/views.py"], BASE, [FULL_RECORD], (plan.NONE, "")),
        (["docs/roadmap.md"], BASE, [DOCUMENTATION_RECORD], (plan.NONE, "")),
        (
            ["docs/roadmap.md"],
            BASE,
            [plan.record_name(plan.FULL, BASE)],
            (plan.DOCUMENTATION, DOCUMENTATION_RECORD),
        ),
        # The commit before it never passed: this run is the one that tests that commit's code.
        (["docs/roadmap.md"], BASE, [], (plan.FULL, FULL_RECORD)),
        (["desk/views.py"], BASE, [plan.record_name(plan.FULL, BASE)], (plan.FULL, FULL_RECORD)),
        (None, None, [], (plan.FULL, FULL_RECORD)),
    ],
)
def test_a_push_does_not_test_a_recorded_tree_again(changed, base, held, expected):
    assert plan.decide("push", TREE, base, changed, records(*held))[:2] == expected


def test_the_nightly_run_skips_only_a_tree_that_passed_every_suite():
    decide = plan.decide
    assert decide("schedule", TREE, None, None, records(FULL_RECORD))[:2] == (plan.NONE, "")
    passed_documentation_only = records(DOCUMENTATION_RECORD)
    assert decide("schedule", TREE, None, None, passed_documentation_only)[:2] == (
        plan.FULL,
        FULL_RECORD,
    )
    assert decide("schedule", TREE, None, None, records())[:2] == (plan.FULL, FULL_RECORD)


def test_a_run_on_demand_runs_every_suite():
    held = records(FULL_RECORD, DOCUMENTATION_RECORD)
    assert plan.decide("workflow_dispatch", TREE, None, None, held)[:2] == (plan.FULL, FULL_RECORD)


def test_every_decision_says_why():
    for event in ("pull_request", "push", "schedule", "workflow_dispatch"):
        for held in (records(), records(FULL_RECORD, plan.record_name(plan.FULL, BASE))):
            for changed in (["docs/roadmap.md"], ["desk/views.py"]):
                assert plan.decide(event, TREE, BASE, changed, held)[2]


# ------------------------------------------------------------------------------- the records


def artifact(expired=False, repository=7, head_repository=7):
    return {
        "name": FULL_RECORD,
        "expired": expired,
        "workflow_run": {"repository_id": repository, "head_repository_id": head_repository},
    }


def test_a_record_counts_when_this_repository_uploaded_it_and_it_has_not_expired():
    assert plan.trusted_record([artifact()])
    assert plan.trusted_record([artifact(expired=True), artifact()])
    assert not plan.trusted_record([])
    assert not plan.trusted_record([artifact(expired=True)])
    # A pull request from a fork runs the fork's copy of the workflow.
    assert not plan.trusted_record([artifact(head_repository=8)])
    assert not plan.trusted_record([{"name": FULL_RECORD, "expired": False}])
    assert not plan.trusted_record([artifact(repository=None, head_repository=None)])


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False


def test_records_are_looked_up_by_name_among_the_repository_artifacts(monkeypatch):
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        found = [artifact()] if DOCUMENTATION_RECORD in request.full_url else []
        return Response(json.dumps({"total_count": len(found), "artifacts": found}).encode())

    monkeypatch.setattr(plan.urllib.request, "urlopen", urlopen)
    recorded = plan.github_records("openbga/lab-ops", "token-value", "https://api.example.invalid")

    assert recorded(TREE, plan.EITHER)
    assert [request.full_url for request in requests] == [
        "https://api.example.invalid/repos/openbga/lab-ops/actions/artifacts"
        f"?name={name}&per_page=100"
        for name in (FULL_RECORD, DOCUMENTATION_RECORD)
    ]
    assert requests[0].get_header("Authorization") == "Bearer token-value"
    assert not recorded(TREE, (plan.FULL,))
    assert not recorded(BASE, plan.EITHER)
    asked = len(requests)
    assert not recorded(None, plan.EITHER) and len(requests) == asked


def test_a_record_that_cannot_be_looked_up_is_no_record(monkeypatch, capsys):
    def urlopen(request, timeout):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(plan.urllib.request, "urlopen", urlopen)
    assert not plan.github_records("openbga/lab-ops", "")(TREE, plan.EITHER)
    assert "::warning::Could not look up" in capsys.readouterr().err


# ------------------------------------------------------------- the run, in a repository copy


class Repository:
    """A Git repository in a temporary directory, without the settings of the person running the
    tests (signing, hooks, default branch)."""

    def __init__(self, root):
        self.root = root
        root.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        self.git("init", "--quiet", "--initial-branch=main")

    def git(self, *arguments):
        return subprocess.run(
            ["git", *arguments],
            cwd=self.root,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def commit(self, files, message="change"):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", message)
        return self.git("rev-parse", "HEAD")

    def tree(self, commit="HEAD"):
        return self.git("rev-parse", f"{commit}^{{tree}}")


@pytest.fixture
def repository(tmp_path, monkeypatch):
    copy = Repository(tmp_path / "repository")
    copy.commit({"desk/views.py": "one\n", "docs/roadmap.md": "Planned.\n"})
    monkeypatch.setattr(plan, "ROOT", copy.root)
    monkeypatch.setenv("GITHUB_REPOSITORY", "openbga/lab-ops")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.delenv("BEFORE", raising=False)
    return copy


def run(monkeypatch, tmp_path, event, held, before=None):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    if before is not None:
        monkeypatch.setenv("BEFORE", before)
    monkeypatch.setattr(plan, "github_records", lambda *arguments: records(*held))
    plan.main()
    return dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())


def test_a_push_of_documentation_onto_a_recorded_commit(repository, monkeypatch, tmp_path):
    before = repository.git("rev-parse", "HEAD")
    held = [plan.record_name(plan.FULL, repository.tree())]
    repository.commit({"docs/roadmap.md": "Planned and built.\n"})
    assert run(monkeypatch, tmp_path, "push", held, before) == {
        "suites": plan.DOCUMENTATION,
        "record": plan.record_name(plan.DOCUMENTATION, repository.tree()),
    }


def test_a_push_of_a_tree_that_passed_on_its_pull_request(repository, monkeypatch, tmp_path):
    before = repository.git("rev-parse", "HEAD")
    repository.commit({"desk/views.py": "two\n"})
    held = [plan.record_name(plan.FULL, repository.tree())]
    assert run(monkeypatch, tmp_path, "push", held, before) == {"suites": plan.NONE, "record": ""}


@pytest.mark.parametrize("before", ["0" * 40, "c" * 40, ""])
def test_a_push_without_a_known_earlier_commit_runs_every_suite(
    repository, monkeypatch, tmp_path, before
):
    held = [plan.record_name(plan.FULL, repository.tree())]
    repository.commit({"docs/roadmap.md": "Planned and built.\n"})
    assert run(monkeypatch, tmp_path, "push", held, before) == {
        "suites": plan.FULL,
        "record": plan.record_name(plan.FULL, repository.tree()),
    }


def test_a_file_moved_into_documentation_is_not_documentation_alone(
    repository, monkeypatch, tmp_path
):
    before = repository.git("rev-parse", "HEAD")
    held = [plan.record_name(plan.FULL, repository.tree())]
    repository.git("mv", "desk/views.py", "docs/views.md")
    repository.commit({})
    assert run(monkeypatch, tmp_path, "push", held, before)["suites"] == plan.FULL


def test_a_pull_request_is_compared_with_the_branch_it_merges_into(
    repository, monkeypatch, tmp_path
):
    """GitHub checks out a merge of the pull request into its target. The pull request below
    changes documentation only, although the target gained application code since it branched."""
    repository.git("switch", "--quiet", "--create", "roadmap")
    repository.commit({"docs/roadmap.md": "Planned and built.\n"})
    repository.git("switch", "--quiet", "main")
    repository.commit({"desk/views.py": "two\n"})
    target = repository.tree()
    repository.git("merge", "--quiet", "--no-ff", "--message", "merge", "roadmap")

    assert run(monkeypatch, tmp_path, "pull_request", [plan.record_name(plan.FULL, target)]) == {
        "suites": plan.DOCUMENTATION,
        "record": plan.record_name(plan.DOCUMENTATION, repository.tree()),
    }


def test_a_pull_request_that_changes_code_runs_every_suite(repository, monkeypatch, tmp_path):
    repository.git("switch", "--quiet", "--create", "feature")
    repository.commit({"desk/views.py": "two\n", "docs/roadmap.md": "Built.\n"})
    repository.git("switch", "--quiet", "main")
    target = repository.tree()
    repository.git("merge", "--quiet", "--no-ff", "--message", "merge", "feature")

    assert run(monkeypatch, tmp_path, "pull_request", [plan.record_name(plan.FULL, target)]) == {
        "suites": plan.FULL,
        "record": plan.record_name(plan.FULL, repository.tree()),
    }


# ------------------------------------------------------------------------------ the workflow


@pytest.fixture(scope="module")
def workflow():
    return yaml.safe_load((plan.ROOT / ".github/workflows/checks.yml").read_text())


def test_the_workflow_asks_for_the_suites_by_the_names_the_plan_gives(workflow):
    jobs = workflow["jobs"]
    assert jobs["plan"]["outputs"] == {
        "suites": "${{ steps.plan.outputs.suites }}",
        "record": "${{ steps.plan.outputs.record }}",
    }
    for job, suites in (
        ("application", plan.FULL),
        ("browser", plan.FULL),
        ("documentation", plan.DOCUMENTATION),
    ):
        assert jobs[job]["needs"] == "plan"
        assert jobs[job]["if"] == f"needs.plan.outputs.suites == '{suites}'"
    condition = " ".join(jobs["record"]["if"].split())
    for job, suites in (
        ("application", plan.FULL),
        ("browser", plan.FULL),
        ("documentation", plan.DOCUMENTATION),
    ):
        assert f"needs.plan.outputs.suites == '{suites}'" in condition
        assert f"needs.{job}.result == 'success'" in condition
        assert job in jobs["record"]["needs"]
    upload = jobs["record"]["steps"][-1]
    assert upload["with"]["name"] == "${{ needs.plan.outputs.record }}"


def test_the_container_test_runs_on_every_commit(workflow):
    """A commit on main whose suites are skipped still has a check that ran: the deployment
    waits for the checks of a commit and does not start when there are none."""
    smoke = workflow["jobs"]["container-smoke"]
    assert "if" not in smoke and "needs" not in smoke
    assert "needs.container-smoke.result == 'success'" in " ".join(
        workflow["jobs"]["record"]["if"].split()
    )


def test_a_nightly_run_and_a_push_to_main_do_not_cancel_each_other(workflow):
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers) == {"push", "pull_request", "schedule", "workflow_dispatch"}
    assert "${{ github.event_name }}" in workflow["concurrency"]["group"]
