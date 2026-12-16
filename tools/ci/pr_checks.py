"""Run focused PR tests from the NUL-delimited Git diff used for the release note."""

import os
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from tools.ci.unit_test_files import unit_test_files


def selected_tests(paths):
    tests = {"tests/test_dockerignore.py"}
    available = set(unit_test_files())
    tests.update(paths.intersection(available))
    for path in paths:
        module = Path(path)
        if module.suffix == ".py" and len(module.parts) == 2:
            paired = f"{module.parent}/tests/test_{module.name}"
            if paired in available:
                tests.add(paired)
        if path.startswith((".github/workflows/", "tools/ci/")):
            tests.add("tests/test_ci_workflows.py")
        if path.startswith(("accounts/", "config/", "core/", "approvals/", "audit_review/")) or any(
            fnmatchcase(path, pattern)
            for pattern in ("*/migrations/*", "*/models.py", "*/permissions.py", "*/audit*.py")
        ):
            tests.update(
                ("tests/test_auth.py", "tests/test_admin_access.py", "tests/test_history_guards.py")
            )
    return sorted(tests)


if __name__ == "__main__":
    changed = {os.fsdecode(p) for p in Path(sys.argv[1]).read_bytes().split(b"\0") if p}
    if changed and all(
        p.startswith((".github/workflows/", "tools/ci/"))
        or p in {"tests/test_ci_workflows.py", "AGENTS.md", "CONTRIBUTING.md"}
        for p in changed
    ):
        for workflow in Path(".github/workflows").glob("*.yml"):
            yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
        sys.exit(0)
    if any(p.startswith(("website/", "tools/website/", "docs/roadmap.md")) for p in changed):
        subprocess.run([sys.executable, "tools/website/build.py"], check=True)
    subprocess.run([sys.executable, "-m", "pytest", "-q", *selected_tests(changed)], check=True)
