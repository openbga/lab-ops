# Contributing to OpenBGA Lab Ops

Bug reports, documentation and pull requests are welcome. Use synthetic data in examples,
screenshots, tests and reports. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md) and
report vulnerabilities through the [security policy](SECURITY.md).

## Before you start

Search existing issues and pull requests. Discuss new workflows, schema changes and dependencies
in an issue before starting implementation. Branch from `develop` and open your pull request
against `develop`. The [product scope](docs/product.md) and [architecture](docs/architecture.md)
describe the workflows and design constraints.

## Making a change

- Check permissions, capabilities and client ownership on the server for every read and write.
  Commit each change, its concurrency checks and its attributed audit event in one transaction.
- Keep audit history append-only. Add a record and a reason for corrections. Store quantities
  exactly with Python `Decimal` and PostgreSQL `numeric`.
- Add a migration for each schema change. Keep already published migrations intact and document
  upgrade steps. Include regression coverage for changed behaviour.
- Keep deployment policy under the laboratory's control. For a regulatory requirement, cite
  the primary source, jurisdiction and date.
- Follow the [UI standards](docs/ui-standards.md). Check user-facing changes on a phone and a
  desktop in both light and dark themes. Update the operator help in `docs/pages/` for changes
  to a page, field, action, permission or workflow.
- For a change visible to users, deployers or integrators, add a release note and regenerate
  `CHANGELOG.md`. Explain internal-only changes in the PR. The `no-changelog` exemption
  applies only to release PRs without observable changes.

### Coding standards

Keep a change as small as the workflow allows. Start with the existing Django app and its
tests. Extract a named function when it makes a decision easier to understand or lets real
callers share one rule. Add a new abstraction or dependency only when a current use case
needs it.

| Area | What to check in review |
| --- | --- |
| Boundaries | Keep HTTP handling in views, input validation in forms and policy in domain services. Reuse the same scoped queries for lists, totals, exports and notification recipients. |
| Readability | Name business decisions, group mixed `and` and `or` conditions explicitly and explain why a lock or ordering matters. Let Ruff handle formatting and imports. |
| Data | List editable model fields and template context keys explicitly. Use aware timestamps and the workflow's time zone for calendar dates. Build exact decimals from text or integers. |
| Failures | Catch expected errors where they can be handled. Use a named logger and log safe identifiers and error classes. Keep submitted values and exception messages that can contain records out of logs. |
| Performance | Measure database work before optimizing. For lists and recipient selection, compare a small fixture with more than one page of records. Check the results and bound the query count with `django_assert_max_num_queries` or `CaptureQueriesContext`. |

The [Ruff configuration](pyproject.toml) checks the mechanical rules. The
[backend rules](.agents/rules/backend.md) name the helpers to reuse. Test domain behaviour
in `<app>/tests/` and cross-application contracts in `tests/`. Include refused and stale
operations where applicable, and verify that a failed change leaves no partial writes.

### Release notes

Add a file named `changelog.d/YYYY-MM-DD-short-description.md`. Its front matter has four
required fields as in the example below. Write the summary in the terms people see in the
application. For a migration, setting or upgrade, add a `## Technical notes` section.

```markdown
---
date: 2026-11-18
type: added
impact: medium
title: Filter clients by site
---
Staff can narrow the client list to organizations with an active site.
```

Use `added`, `changed`, `fixed`, `removed`, `deprecated` or `security` for the type.
Use `high` for new workflows, security fixes or required operator action, `medium` for a
noticeable improvement and `low` for small fixes. Run `uv run python manage.py changelog` and
include the generated file with your entry.

### Translations

The interface is being translated into the ten languages in `settings.LANGUAGES`, part by part
(see the [roadmap](docs/roadmap.md#multiple-languages)). English is the default. Mark interface
text with `{% translate %}`, `{% blocktranslate %}` or `gettext_lazy` and use `pgettext_lazy`
when a short word needs context. Leave what people enter, records and exports as they are. After
marking text, run the following command with GNU gettext installed, then translate each new
entry in every language and compile the catalogs:

```sh
uv run python manage.py makemessages -l zh_Hans -l hi -l es -l ar -l fr -l bn -l pt -l id -l ur \
  --no-obsolete --no-location --ignore='.venv/*' --ignore='website/*' --ignore='staticfiles/*' \
  --ignore='.local/*' --ignore='tests/*' --ignore='e2e/*' --ignore='*/tests/*' --ignore='build/*'
uv run python manage.py compilemessages --ignore='.venv/*' --ignore='website/*'
```

Commit both `django.po` and `django.mo`. `tests/test_languages.py` refuses an empty, fuzzy or
stale entry and a placeholder or tag that differs from the English text. Portuguese follows
Django's `pt` catalog (Portugal). Check Arabic or Urdu at phone and desktop widths after a layout
change. Use logical CSS properties such as `margin-inline-start` so that pages mirror.

## Verify your change

Follow [Local development](README.md#local-development). With `DEBUG=true` and the local
`DATABASE_URL` exported, run:

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run python manage.py changelog --check
uv run python manage.py collectstatic --noinput
uv run pytest tests/test_dockerignore.py  # add the affected test files
```

Use `uv run pytest` for the complete unit suite. Include affected dependents when changing
shared code. Run the complete suite for migration or shared infrastructure changes.

PostgreSQL must allow the configured user to create a separate test database. To run concurrent
test sessions, set `TEST_DATABASE_NAME` to a unique disposable database name beginning with
`test_`. Collect static assets again after changing templates' assets.

Separate databases on one PostgreSQL server share its lock table. The local Compose service
allows extra room for concurrent migrations and database resets. For parallel tests on a
private local server, pass `-c max_locks_per_transaction=512` to `postgres` at startup
(or add it to `pg_ctl`'s `-o` options). If the server runs out of locks and you cannot
restart it, run the tests one session at a time.

To test ticket email with [Mailpit](https://mailpit.axllent.org/docs/configuration/pop3/)
on your path, run `TEST_MAILPIT=1 uv run pytest ticket_mail/tests/test_mailpit.py`.
The test starts a temporary loopback service with its own certificate, password and inbox.
It submits synthetic mail over SMTP and polls over TLS, leaving any running Mailpit service alone.

### Browser journeys

The headless browser suite starts its own server on an ephemeral port and uses a separate
PostgreSQL test database. With `TEST_DATABASE_NAME` set, the browser database adds the
suffix `_e2e`.

```sh
uv sync --frozen --group e2e
uv run --group e2e playwright install chromium
uv run --group e2e python manage.py collectstatic --noinput
uv run --group e2e pytest -c e2e/pytest.ini e2e
```

On Linux, add `--with-deps` to the browser installation command.

The full browser suite includes the [accessibility checks](docs/accessibility.md).
To review just these checks, including the items axe needs a person to evaluate, run
the following command after collecting static files.

```sh
uv run --group e2e pytest -c e2e/pytest.ini -rP e2e/test_accessibility_*.py e2e/test_passkeys.py e2e/test_webhooks.py
```

Keep a navigable example for every Help route. Add new form
examples to `form_examples` in `e2e/test_form_dialog.py` and other pages to the relevant
accessibility journey. Keep conditional screens separate from pages reached through a
real workflow. Check keyboard focus, error recovery and speech for changed interactions.

### What runs on GitHub

Development uses local verification. Run the affected tests and browser journeys before
opening a PR into `develop`. Include a regression test and cover affected callers and
failure cases. Broaden the local checks for migrations, access control or shared code.
For workflow-only changes, run `actionlint` and the relevant workflow tests locally.
Record the tested commit, commands and results for the reviewer.

GitHub scans pushes for secrets and scans fork PRs whose pushes happened elsewhere.
A ready PR touching dependency or scanner inputs also gets a dependency audit.
The synthetic demo follows `develop` after the push scan passes.

A ready PR into `main` runs the application checks, including migration and changelog
checks, packaging tests and the website build. A push to `main` tests the packaged
container. Reserve full GitHub test suites for releases.

### Security checks

The [security policy](SECURITY.md#what-is-checked) lists when static analysis, the dependency
audit, the secret scan and the container image scan run. To run the last three locally, install
[gitleaks](https://github.com/gitleaks/gitleaks), [Grype](https://github.com/anchore/grype) and
[Syft](https://github.com/anchore/syft). The commands write their output under `build/`, which Git
ignores. The dependency audit lists a copy of the files Git would commit, so that local state such
as `.venv/` or `.local/` is not scanned:

```sh
rm -rf build/scan && mkdir -p build/scan
git ls-files --cached --others --exclude-standard -z | tar --null -T - -cf - | tar -xf - -C build/scan
syft scan "dir:$PWD/build/scan" --config .syft.yaml --output cyclonedx-json@1.6=build/dependencies.cdx.json
python3 tools/security/sbom_coverage.py build/dependencies.cdx.json --locked
python3 tools/security/grype_gate.py dependencies --grype "$(command -v grype)" build/dependencies.cdx.json
```

The secret scan reads the history as text, merge commits included, file by file. It uses
gitleaks' default rules without the default list of files gitleaks never scans by name, built from
the default configuration of the pinned release, checked against the checksum pinned in
`secrets.yml`:

```sh
mkdir -p build
curl -fsSL -o build/gitleaks-default.toml \
  https://raw.githubusercontent.com/gitleaks/gitleaks/v8.30.1/config/gitleaks.toml
echo "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf  build/gitleaks-default.toml" \
  | shasum -a 256 -c
python3 tools/security/gitleaks_config.py build/gitleaks-default.toml .gitleaks.toml \
  > build/gitleaks.toml
gitleaks git --log-opts="--text --diff-merges=first-parent HEAD" --ignore-gitleaks-allow \
  --redact --config build/gitleaks.toml .
```

The image scan builds the image, lists it and checks the listing against what the image reports:

```sh
docker build --tag lab-ops:local .
syft scan docker:lab-ops:local --config .syft.yaml --output cyclonedx-json@1.6=build/lab-ops.cdx.json
docker run --rm --user 0 --entrypoint python --volume "$PWD/tools/security:/probe:ro" \
  lab-ops:local /probe/image_contents.py > build/image-contents.json
python3 tools/security/sbom_coverage.py build/lab-ops.cdx.json --image build/image-contents.json
python3 tools/security/grype_gate.py image --grype "$(command -v grype)" build/lab-ops.cdx.json
```

When a check fails:

- **A real secret**: revoke or rotate it first. Removing it from the branch does not remove it
  from history, and anything pushed to a public branch must be treated as exposed.
- **A synthetic test value**: add the exact value to `.gitleaks.toml` with a comment saying where
  it is used.
- **A vulnerable dependency**: update it (`uv lock --upgrade-package NAME`, a newer base image, or
  a new vendored copy as `static/vendor/README.md` describes). If the vulnerability does not apply
  or no fixed release exists yet, add an entry to `.grype.yaml` with the package version and the
  reason, and say so in the pull request.
- **A static analysis alert**: fix the code. A false positive is dismissed in the alert with the
  reason, by a maintainer.
- **"cannot be trusted"** or **"does not list"**: the check could not prove that it would find a
  problem, so its clean result is not used. Read the message: a scanner or database that did not
  load, a setting that hides the known finding, or a package the listing misses.

### Presentation website

The [product website](https://openbga.github.io/lab-ops/) is built from `website/` and published
from `main` by the `pages` workflow. Edit `docs/roadmap.md` for the roadmap and
`docs/inventory.md` for the Inventory operator guide. The Python build renders both pages
and checks local links and fragments. To preview a change, run these commands.

```sh
python3 tools/website/build.py
python3 -m http.server --bind 127.0.0.1 --directory build/website
```

After changing a page that appears in the site's screenshots, regenerate them with the command
in `e2e/test_website_shots.py`, then check their alt text and captions on the pages that use them.

### Offline Inventory demonstration

The walkthrough uses the synthetic browser journey in both themes at phone and desktop
widths. After [setting up the browser suite](#browser-journeys), run these commands.

```sh
python3 tools/website/build.py
uv run --group e2e pytest -c e2e/pytest.ini e2e/test_inventory.py::test_inventory_demo \
  --screenshots-dir .local/inventory-demo
python3 tools/website/inventory_demo.py .local/inventory-demo
```

Open `build/Inventory-demo.html` in a browser. The file works offline. Review the steps
against the screens before sharing it. Keep the generated file and captures out of Git.

## Pull requests

Describe the change, why it matters and how you tested it. Call out changes to permissions,
stored history or migrations. Include before and after screenshots for interface changes.

Get an independent review of the final revision, resolve conversations and wait for the
required checks before merging. Include the review outcome in the pull request. If the
branch changes, review the new diff and verify the updated checks.

## Stable releases

1. Prepare the version in `pyproject.toml` and `uv.lock`, the changelog and upgrade notes
   through a pull request into `develop`. Check that both synthetic demo services report
   the expected commit and exercise the staff desk and client portal without resetting data.
2. Open a release pull request from this repository's `develop` to `main`. Review the
   full change since the last release. Mark the PR ready for review to run both complete suites
   against the proposed merge. Require the `release-tests` status on `main` alongside
   `application`. If the candidate changes, verify the new revision. After independent
   review and passing checks, merge with a merge commit to keep the promoted history.
   Verify the resulting tree matches the candidate and that the checks on `main` pass.
3. Publish a stable GitHub release tagged `vMAJOR.MINOR.PATCH` at that exact `main` commit.
   Include highlights, upgrade steps and a link to the tagged changelog. Verify the tag,
   release URL, release checks and attached SPDX and CycloneDX files.

## Licence of contributions

By submitting a contribution, you confirm you have the right to submit it under
[AGPL-3.0-only](LICENSE). Preserve [third-party notices](THIRD_PARTY_NOTICES.md).
