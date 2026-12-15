"""Keep full test runs opt-in and the container checks on both branches."""

import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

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
    assert [line for line in commands.splitlines() if "pytest" in line] == [
        "uv run pytest -q tests/test_dockerignore.py"
    ]
    assert "changelog --check" in commands and "makemigrations --check" in commands
    steps = application["steps"]
    assert steps[0]["with"]["fetch-depth"] == "0"
    assert [step["run"] for step in steps if "if" in step] == [
        "uv run python manage.py migrate --noinput"
    ]
    assert next(step["if"] for step in steps if "if" in step) == (
        "steps.changes.outputs.migrations == 'true'"
    )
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


def test_only_manual_runs_start_the_full_suites():
    full = workflow("full-tests.yml")
    assert set(full["on"]) == {"workflow_dispatch"}
    for name in ("unit", "browser"):
        steps = full["jobs"][name]["steps"]
        commands = "\n".join(step.get("run", "") for step in steps)
        assert commands.index("collectstatic") < commands.index("pytest")


@pytest.mark.parametrize(("suite", "parallel"), [("unit", 5), ("browser", 6)])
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
