"""Decide which suites a run of the `checks` workflow needs, so that a tree is tested once and a
change to documentation alone runs the tests that read documentation.

A run whose suites pass records the tree it tested as an artifact named `passed-<suites>-<tree>`,
where <tree> is the Git tree of the commit the run checked out:

- The unit tests and browser journeys passed: `passed-full-<tree>`.
- The tree differs from a recorded tree only in documentation, and the documentation tests
  passed: `passed-documentation-<tree>`.

From those records and the files a change touches:

| Run                | Suites                                                                   |
|--------------------|--------------------------------------------------------------------------|
| Pull request       | Documentation tests when only documentation changed, otherwise all.      |
| Push to main       | None when the tree is recorded. Documentation tests when only            |
|                    | documentation changed since a recorded tree. Otherwise all.              |
| Nightly (schedule) | None when `passed-full-<tree>` exists, otherwise all.                    |
| On demand          | All.                                                                     |

Documentation is docs/ except the in-application help in docs/pages/, website/ and the Markdown
files at the top of the repository except CHANGELOG.md, which the application reads. A record
uploaded by a run of another repository (a pull request from a fork) is not used. When a record
cannot be looked up, the answer is that there is none, so the suites run.

    python3 tools/ci/plan.py

Reads GITHUB_EVENT_NAME, GITHUB_REPOSITORY, GITHUB_TOKEN and, for a push, BEFORE (the commit the
branch pointed at); writes `suites` and `record` to the file GITHUB_OUTPUT names. Standard library
only.
"""

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FULL = "full"
DOCUMENTATION = "documentation"
NONE = "none"
EITHER = (FULL, DOCUMENTATION)

# Top-level Markdown the application reads (core/changelog.py).
APPLICATION_MARKDOWN = {"CHANGELOG.md"}


def is_documentation(path):
    """Whether only the tests that read documentation can tell that this file changed."""
    if path.startswith("docs/"):
        return not path.startswith("docs/pages/")
    if path.startswith("website/"):
        return True
    return "/" not in path and path.endswith(".md") and path not in APPLICATION_MARKDOWN


def record_name(suites, tree):
    return f"passed-{suites}-{tree}"


def decide(event, tree, base, changed, recorded):
    """(suites, record, reason) for a run of `event` that checked out `tree`.

    `base` is the tree the change was made to and `changed` the paths that differ from it (both
    None when unknown). `recorded(tree, suites)` says whether a record of one of `suites` exists
    for the tree. `record` is the name of the record to upload once the suites pass, or "".
    """
    documentation = bool(changed) and all(is_documentation(path) for path in changed)
    if event == "pull_request":
        if not documentation:
            return FULL, record_name(FULL, tree), "the change is not to documentation alone"
        if recorded(base, EITHER):
            return (
                DOCUMENTATION,
                record_name(DOCUMENTATION, tree),
                "only documentation changed, on a tree that passed",
            )
        return DOCUMENTATION, "", "only documentation changed; the tree it changes has no record"
    if event == "push":
        if recorded(tree, EITHER):
            return NONE, "", "this tree passed already"
        if documentation and recorded(base, EITHER):
            return (
                DOCUMENTATION,
                record_name(DOCUMENTATION, tree),
                "only documentation changed since a tree that passed",
            )
        return FULL, record_name(FULL, tree), "no record that this tree passed"
    if event == "schedule":
        if recorded(tree, (FULL,)):
            return NONE, "", "the unit tests and browser journeys passed on this tree already"
        return FULL, record_name(FULL, tree), "the nightly run of every suite"
    return FULL, record_name(FULL, tree), "every suite was asked for"


# ------------------------------------------------------------------------- records on GitHub


def trusted_record(artifacts):
    """Whether a list of artifacts holds a current one uploaded by a run of this repository."""
    for artifact in artifacts:
        run = artifact.get("workflow_run") or {}
        repository = run.get("repository_id")
        if (
            artifact.get("expired") is False
            and repository is not None
            and run.get("head_repository_id") == repository
        ):
            return True
    return False


def github_records(repository, token, api="https://api.github.com"):
    """`recorded(tree, suites)` answered from the repository's artifacts."""

    def recorded(tree, suites):
        if not tree:
            return False
        for name in (record_name(kind, tree) for kind in suites):
            query = urllib.parse.urlencode({"name": name, "per_page": 100})
            request = urllib.request.Request(
                f"{api}/repos/{repository}/actions/artifacts?{query}",
                headers={"Accept": "application/vnd.github+json"},
            )
            if token:
                request.add_header("Authorization", f"Bearer {token}")
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    artifacts = json.load(response).get("artifacts", [])
            except (urllib.error.URLError, TimeoutError, ValueError) as error:
                print(f"::warning::Could not look up {name}: {error}", file=sys.stderr)
                continue
            if trusted_record(artifacts):
                return True
        return False

    return recorded


# ----------------------------------------------------------------------------------- the run


def git(*arguments):
    result = subprocess.run(
        ["git", *arguments], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return result.stdout.strip() if result.returncode == 0 else None


def base_commit(event, before):
    """The commit the change was made to, or None: the branch a pull request's merge commit
    merges into, or the commit a pushed branch pointed at."""
    if event == "pull_request":
        return git("rev-parse", "--verify", "--quiet", "HEAD^1^{commit}")
    if event == "push" and before and set(before) != {"0"}:
        return git("rev-parse", "--verify", "--quiet", f"{before}^{{commit}}")
    return None


def main():
    event = os.environ["GITHUB_EVENT_NAME"]
    tree = git("rev-parse", "HEAD^{tree}")
    if not tree:
        sys.exit("Could not read the tree of the checked-out commit.")
    base = base_commit(event, os.environ.get("BEFORE", ""))
    base_tree = changed = None
    if base:
        base_tree = git("rev-parse", f"{base}^{{tree}}")
        names = git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
        changed = [name for name in names.split("\0") if name] if names is not None else None
    recorded = github_records(
        os.environ["GITHUB_REPOSITORY"],
        os.environ.get("GITHUB_TOKEN", ""),
        os.environ.get("GITHUB_API_URL", "https://api.github.com"),
    )
    suites, record, reason = decide(event, tree, base_tree, changed, recorded)
    print(f"Tree {tree}: {suites} ({reason}).")
    if changed is not None:
        print(f"{len(changed)} changed paths since {base}.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"suites={suites}\nrecord={record}\n")


if __name__ == "__main__":
    main()
