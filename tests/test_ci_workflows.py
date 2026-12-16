"""Check focused pull requests, full release tests and integrated batches."""

import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.ci.pr_checks import selected_tests
from tools.ci.unit_test_files import ROOT, unit_test_files

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def workflow(name):
    # BaseLoader keeps the trigger key "on" as a string.
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def test_automatic_checks_run_one_application_job_and_smoke_test_both_branches():
    checks = workflow("checks.yml")
    assert set(checks["on"]) == {"pull_request", "push"}
    assert checks["on"]["push"]["branches"] == ["develop", "main"]
    assert checks["on"]["pull_request"] == {
        "branches": ["develop", "main"],
        "types": ["opened", "synchronize", "reopened", "edited", "labeled", "unlabeled"],
    }
    assert not (WORKFLOWS / "changelog.yml").exists()
    assert "concurrency" not in checks  # Concurrency is scoped to each job.
    jobs = checks["jobs"]
    assert set(jobs) == {"application", "container-smoke"}
    application = jobs["application"]
    assert application["if"] == "github.event_name == 'pull_request'"
    assert application["concurrency"]["cancel-in-progress"] == "true"
    assert "strategy" not in application
    commands = "\n".join(step.get("run", "") for step in application["steps"])
    assert "playwright" not in commands
    assert 'uv run python -m tools.ci.pr_checks "$RUNNER_TEMP/changed-paths"' in commands
    assert "changelog --check" in commands and "makemigrations --check" in commands
    steps = application["steps"]
    assert steps[0]["with"]["fetch-depth"] == "0"
    workflow_step = next(step for step in steps if step.get("id") == "workflow")
    assert workflow_step["if"] == "github.base_ref == 'develop'"
    assert "YAML.parse_file" in workflow_step["run"]
    for step in steps[steps.index(workflow_step) + 1 :]:
        if step.get("run") == "uv run python manage.py migrate --noinput":
            assert step["if"] == "steps.changes.outputs.migrations == 'true'"
        else:
            assert step["if"] == "steps.workflow.outputs.only != 'true'"
    assert jobs["container-smoke"]["if"] == "github.event_name == 'push'"


@pytest.mark.parametrize(
    ("paths", "exempt", "migrations", "missing_note"),
    [
        (["README.md", "desk/tests/test_views.py"], False, False, False),
        (["docs/pages/desk.json"], False, False, True),
        (["desk/views.py"], True, False, False),
        (["desk/migrations/0001.py"], True, True, False),
        (["desk/views.py", "changelog.d/change.md"], False, False, False),
        (["desk/migrations/0001.py", "changelog.d/change.md"], False, True, False),
    ],
)
def test_release_note_and_migration_decisions(tmp_path, paths, exempt, migrations, missing_note):
    steps = workflow("checks.yml")["jobs"]["application"]["steps"]
    changes = next(step for step in steps if step.get("id") == "changes")
    assert changes["env"]["EXEMPT"] == (
        "${{ contains(github.event.pull_request.labels.*.name, 'no-changelog') "
        "|| github.event.pull_request.user.login == 'dependabot[bot]' }}"
    )
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True)

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("commit", "--allow-empty", "-qm", "Base")
    for path in paths:
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("Change")
    git("add", ".")
    git("commit", "-qm", "Change")

    output = tmp_path / "outputs"
    result = subprocess.run(
        ["bash", "-e", "-c", changes["run"]],
        cwd=tmp_path,
        env=dict(
            env,
            BASE_SHA="HEAD^",
            HEAD_SHA="HEAD",
            EXEMPT=str(exempt).lower(),
            RUNNER_TEMP=str(tmp_path),
            GITHUB_OUTPUT=str(output),
        ),
        capture_output=True,
        text=True,
    )
    assert result.returncode == int(missing_note), result.stderr
    assert ("::error::" in result.stdout) == missing_note
    assert output.read_text().strip() == f"migrations={str(migrations).lower()}"


def test_focused_checks_use_existing_unit_files_and_cover_shared_changes():
    always = ["tests/test_dockerignore.py"]
    assert (
        selected_tests({"docs/roadmap.md", "e2e/test_login.py", "tests/test_deleted.py"}) == always
    )
    assert selected_tests({"tests/test_icons.py"}) == [*always, "tests/test_icons.py"]
    assert "clients/tests/test_views.py" in selected_tests({"clients/views.py"})
    assert "tests/test_ci_workflows.py" in selected_tests({".github/workflows/checks.yml"})
    for path in ("clients/migrations/0001.py", "clients/permissions.py", "accounts/views.py"):
        assert set(selected_tests({path})) == {
            *always,
            "tests/test_admin_access.py",
            "tests/test_auth.py",
            "tests/test_history_guards.py",
        }


@pytest.mark.parametrize(
    ("event", "purpose", "ref", "commit", "allowed"),
    [
        ("schedule", "", "refs/heads/develop", "", True),
        ("workflow_dispatch", "integration", "refs/heads/develop", "abc", True),
        ("workflow_dispatch", "integration", "refs/heads/feature", "abc", False),
        ("workflow_dispatch", "integration", "refs/heads/develop", "stale", False),
        ("workflow_dispatch", "high-risk", "refs/heads/feature", "abc", True),
        ("workflow_dispatch", "high-risk", "refs/tags/v1", "abc", False),
        ("pull_request", "", "refs/pull/19/merge", "", True),
    ],
)
def test_full_test_candidate(tmp_path, event, purpose, ref, commit, allowed):
    command = workflow("full-tests.yml")["jobs"]["candidate"]["steps"][0]["run"]
    result = subprocess.run(
        ["bash", "-e", "-c", command],
        env=dict(
            os.environ,
            GITHUB_EVENT_NAME=event,
            GITHUB_SHA="abc",
            GITHUB_REF=ref,
            PURPOSE=purpose,
            CANDIDATE=commit,
            GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
            GITHUB_REPOSITORY="openbga/lab-ops",
            HEAD_REPO="openbga/lab-ops",
            HEAD_BRANCH="develop",
        ),
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) == allowed, result.stderr


def test_full_tests_are_bounded_and_releases_have_an_independent_queue():
    full = workflow("full-tests.yml")
    assert set(full["on"]) == {"workflow_dispatch", "schedule", "pull_request"}
    assert full["on"]["schedule"] == [{"cron": "10 2 * * 1"}]
    assert full["on"]["workflow_dispatch"]["inputs"]["candidate"]["required"] == "true"
    assert full["concurrency"] == {
        "group": (
            "full-tests-${{ github.event.action == 'edited' && !github.event.changes.base "
            "&& github.run_id || github.event_name == 'pull_request' && 'release' "
            "|| 'integration' }}"
        ),
        "cancel-in-progress": "false",
    }

    assert full["on"]["pull_request"] == {
        "branches": ["main"],
        "types": ["opened", "synchronize", "reopened", "ready_for_review", "edited"],
    }
    assert "!github.event.pull_request.draft" in full["jobs"]["candidate"]["if"]
    for name in ("unit", "browser"):
        job = full["jobs"][name]
        assert job["needs"] == "candidate"
        assert int(job["strategy"]["max-parallel"]) <= 2
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        assert commands.index("collectstatic") < commands.index("pytest")


@pytest.mark.parametrize("status", ["success", "skipped", "cancelled", "failure"])
def test_release_gate_rejects_any_incomplete_suite(status):
    gate = workflow("full-tests.yml")["jobs"]["release-tests"]
    assert gate["needs"] == ["candidate", "unit", "browser"]
    assert gate["if"] == "always() && needs.candidate.result != 'skipped'"
    assert gate["name"] == (
        "${{ github.event_name == 'pull_request' && needs.candidate.result != 'skipped' "
        "&& 'release-tests' || 'batch-summary' }}"
    )
    step = gate["steps"][0]
    for job in gate["needs"]:
        assert step["env"][job.upper()] == "${{ needs." + job + ".result }}"
        env = dict(os.environ, UNIT="success", BROWSER="success", CANDIDATE="success")
        env[job.upper()] = status
        result = subprocess.run(["bash", "-e", "-c", step["run"]], env=env)
        assert (result.returncode == 0) == (status == "success")


@pytest.mark.parametrize(("suite", "parallel"), [("unit", 2), ("browser", 2)])
def test_full_test_groups_cover_every_file_once(suite, parallel):
    job = workflow("full-tests.yml")["jobs"][suite]
    strategy = job["strategy"]
    assert int(strategy["max-parallel"]) <= parallel
    assert strategy["fail-fast"] == "false"
    assert set(strategy["matrix"]) == {"shard"}
    groups = strategy["matrix"]["shard"]
    postgres = job["services"]["postgres"]
    assert f"-d {postgres['env']['POSTGRES_DB']}" in postgres["options"]

    files = (
        unit_test_files()
        if suite == "unit"
        else sorted(path.relative_to(ROOT).as_posix() for path in ROOT.glob("e2e/test_*.py"))
    )
    # Run the selection from the actual workflow against the complete file list.
    run = job["steps"][-1]["run"]
    selector = (
        run[run.index("awk ") :].split(")", 1)[0].removesuffix(' "$RUNNER_TEMP/unit-test-files"')
    )
    assert "test ${#files[@]} -gt 0" in run
    assert '"${files[@]}"' in run.splitlines()[-1]
    assigned = []
    for group in groups:
        command = selector.replace("${{ matrix.shard }}", group).replace(
            "${{ strategy.job-total }}", str(len(groups))
        )
        result = subprocess.run(
            shlex.split(command),
            input="\n".join(files) + "\n",
            text=True,
            capture_output=True,
            check=True,
        )
        assert result.stdout.strip()
        assigned.extend(result.stdout.splitlines())
    assert sorted(assigned) == files


@pytest.mark.parametrize(
    ("ids", "success"),
    [("42", True), ("", False), ("41", False), ("41\n42", False)],
)
def test_pages_waits_for_the_current_upload(tmp_path, ids, success):
    pages = workflow("pages.yml")
    assert set(pages["jobs"]) == {"deploy"}
    job = pages["jobs"]["deploy"]
    assert pages["on"]["push"]["branches"] == ["main"]
    assert job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"]["actions"] == "read"
    assert job["env"]["PAGES_ARTIFACT"] == "github-pages-${{ github.run_attempt }}"
    upload, wait, deploy = job["steps"][-3:]
    assert upload["id"] == "upload"
    assert upload["with"]["name"] == deploy["with"]["artifact_name"] == "${{ env.PAGES_ARTIFACT }}"
    assert wait["env"]["ARTIFACT_ID"] == "${{ steps.upload.outputs.artifact_id }}"

    # Simulate a listing that is empty on the first call, without network access or real delays.
    commands = """
    sleep() { :; }
    gh() {
        [ "$2" = "repos/org/repo/actions/runs/7/artifacts?name=github-pages-2" ] || return 1
        if [ -e queried ]; then printf '%s' "$IDS"; else touch queried; fi
    }
    """
    result = subprocess.run(
        ["bash", "-e", "-c", commands + wait["run"]],
        cwd=tmp_path,
        env=dict(
            os.environ,
            GITHUB_REPOSITORY="org/repo",
            GITHUB_RUN_ID="7",
            PAGES_ARTIFACT="github-pages-2",
            ARTIFACT_ID="42",
            IDS=ids,
        ),
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == (0 if success else 1), result.stderr
    assert ("::error::" in result.stdout) != success


@pytest.mark.parametrize(
    ("base", "head", "repo", "allowed"),
    [
        ("develop", "feature", "fork/lab-ops", True),
        ("main", "develop", "openbga/lab-ops", True),
        ("main", "feature", "openbga/lab-ops", False),
        ("main", "Develop", "openbga/lab-ops", False),
        ("main", "develop", "fork/lab-ops", False),
    ],
)
def test_only_local_develop_promotes_to_main(base, head, repo, allowed):
    steps = workflow("checks.yml")["jobs"]["application"]["steps"]
    gate = next(step for step in steps if step.get("name") == "Check the promotion source")
    assert gate["env"] == {
        "BASE_BRANCH": "${{ github.base_ref }}",
        "HEAD_BRANCH": "${{ github.head_ref }}",
        "HEAD_REPO": "${{ github.event.pull_request.head.repo.full_name }}",
    }
    result = subprocess.run(
        ["bash", "-e", "-c", gate["run"]],
        env=dict(
            os.environ,
            GITHUB_REPOSITORY="openbga/lab-ops",
            BASE_BRANCH=base,
            HEAD_BRANCH=head,
            HEAD_REPO=repo,
        ),
        capture_output=True,
        text=True,
    )
    assert result.returncode == int(not allowed), result.stderr
