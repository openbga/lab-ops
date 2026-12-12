"""Keep full test runs opt-in and the demo deployment check on main."""

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"


def workflow(name):
    # BaseLoader keeps the trigger key "on" as a string.
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


def test_automatic_checks_run_one_application_job_and_smoke_test_main():
    checks = workflow("checks.yml")
    assert set(checks["on"]) == {"pull_request", "push"}
    assert checks["on"]["push"]["branches"] == ["main"]
    assert checks["on"]["pull_request"]["branches"] == ["main"]
    assert workflow("changelog.yml")["on"]["pull_request"]["branches"] == ["main"]
    jobs = checks["jobs"]
    assert set(jobs) == {"application", "container-smoke"}
    application = jobs["application"]
    assert application["if"] == "github.event_name == 'pull_request'"
    assert "strategy" not in application
    commands = "\n".join(step.get("run", "") for step in application["steps"])
    assert "playwright" not in commands
    assert [line for line in commands.splitlines() if "pytest" in line] == [
        "uv run pytest -q tests/test_dockerignore.py"
    ]
    assert "changelog --check" in commands and "makemigrations --check" in commands
    assert jobs["container-smoke"]["if"] == "github.event_name == 'push'"


def test_only_manual_runs_start_the_full_suites():
    full = workflow("full-tests.yml")
    assert set(full["on"]) == {"workflow_dispatch"}
    for name in ("unit", "browser"):
        steps = full["jobs"][name]["steps"]
        commands = "\n".join(step.get("run", "") for step in steps)
        assert commands.index("collectstatic") < commands.index("pytest")
