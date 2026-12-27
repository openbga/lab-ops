# OpenBGA Lab Ops: free, open-source client service desk for laboratories

[![Checks](https://github.com/openbga/lab-ops/actions/workflows/checks.yml/badge.svg?branch=main)](https://github.com/openbga/lab-ops/actions/workflows/checks.yml)

OpenBGA Lab Ops is a free, open-source client service desk for laboratories. Staff track
questions, complaints, pickups and supply orders from intake to resolution. Clients use a
portal to open tickets, reply to their laboratory and follow work for their organization or
sites. Each deployment serves one organization and its clients. The organization can run one
or several performing laboratories.

[Product website](https://openbga.github.io/lab-ops/) · [Compare laboratory service workflows](https://openbga.github.io/lab-ops/#service-workflows) · [Try the public demo](https://openbga-lab-ops.onrender.com/) · [Deployment guide](#deploy-to-render) · [Roadmap](docs/roadmap.md)

Use a [stable release](https://github.com/openbga/lab-ops/releases) or `main` for deployment.
The default branch, `develop`, receives pull requests and runs on the synthetic public demo.

## What you can do

| Area | Features |
| --- | --- |
| Client records | Manage organizations, sites, contacts and portal access. Preview CSV imports and see each client's ticket history. |
| Service desk | Route tickets to teams and staff. Record calls, send client-visible replies, attach files and keep internal notes. Filter work queues, save views and review complaints. |
| Regions and laboratories | Group countries into regions, set placement rules and limit staff access by region and performing laboratory. |
| [Team access](docs/product.md#staff-team-access) | Limit ordinary staff ticket access by team. Give an explicit cross-team grant to staff who need unrestricted tickets across teams. |
| Service requests | Offer pickup, supply order and other forms through the portal. Schedule recurring pickups by site and notify staff of missed windows. Configure orderable items by client organization and record order fulfilment. |
| [Approvals and tasks](docs/product.md#ticket-approvals-and-tasks) | Ask for decisions in order, route them by the answers on a form, and assign work to teams or people. Track open decisions and overdue tasks. |
| Targets and references | Measure first response and resolution on local business calendars, and tell the people responsible when a target passes. Link tickets to orders, samples and reports in existing systems. |
| Quality records | Optionally record nonconformances with containment, impact on reported results, root cause, actions, files that show what happened, an effectiveness check and independent closing. Open one from a complaint, link the orders, samples and reports it concerns or that were reviewed, and link related or recurring nonconformances. Open a CAPA for one or more nonconformances, an audit finding, a trend or a problem that has not happened yet: record its extent, risk and root cause, plan its actions, have a supervisor approve and sign the plan before they start, keep files and linked records that show each action was done, have someone else verify each action once it is done, grant or refuse more time for an action, and check that they worked, from a day planned and approved with the plan, a check that finds them not effective sending the plan back for a new revision. Write trend rules that count nonconformances by area or source over a period, and have a supervisor decide whether each trend reached needs a CAPA. After a CAPA closes, watch for a new nonconformance in the same area and from the same source for a period the laboratory sets, and have the CAPA's owner or a supervisor record whether it is a recurrence. Optionally control procedures, policies, forms and external documents: upload each version as a file, have it approved and signed by the people you name for its type, set the day it takes effect, and let every staff member read the version in effect. Give a document a review period, have its approvers sign each review of the version in effect as no change needed or revision needed, and list the documents whose review is due. Export the master list as CSV, and record on each new version whether people need to read it. Assign a document for reading to teams, roles and people, let each person acknowledge the version in effect from their To read list with their password, and see who has read each version and who has not, exported as CSV. Optionally plan internal audits with their scope, criteria and a checklist, have each auditor state that they do not audit their own work, list the tickets, quality records, documents and records in other systems examined and keep files of them, record findings with a date for the response, have the lead auditor sign the report and the manager acknowledge it, follow a finding up with a nonconformance or CAPA, and close each finding with what was carried out and how it was checked. Write an audit programme of the areas and processes to audit in a period, how often and why, have a supervisor approve and sign each revision, plan audits from its items, and see which parts of the period are audited, overdue or due. Count audits against the programme, audits started and reports signed by month, findings by class and area, and responses past their date for a management review. |
| Lab eVal | Keep a software register, approve validation plans, record tests and evidence, sign release decisions and schedule reviews. |
| [Inventory](docs/product.md#inventory) | Check available supplies by laboratory and lot. Flag shortages and expired stock, receive deliveries, issue stock and reconcile counts. |
| [Assistant access](docs/assistant-access.md) | Allow selected assistants to read records, open tickets or make specific ticket changes with the person's permission. Review calls and end connections. Each action starts off. |
| [Record retention](docs/workflows.md#review-record-retention) | Read the laboratory's retention statement. Administrators can find records past their period and record or release holds. Administrators with access to every region can set review periods. |
| Administration | Set up roles, account permissions, announcements and the lab's contact details. Review attributed changes in the audit history, and who opened each ticket, downloaded its files or was shown its patient-marked answers. Holders of an explicit review grant filter and export changes and access records within their scope and sign-ins across the organization. They can count activity by person over a period, including what happened outside business hours. List every account's roles and capabilities with who gave them, and the accounts with no sign-in for a period the laboratory sets, in Access review, and record a signed access review deciding whether each grant is kept or removed. Set a last day on a direct capability grant, region grant or a portal account's access. Deactivate an account with a reason, and its page keeps what it held then. Let staff you name, in an emergency and for 60 minutes after giving a reason, reveal the patient information on one ticket or read one restricted ticket within their location and team scope, and review each use in Access review. Record each review of these records with its findings, signed with the reviewer's password, and see when the next one is due. Follow scheduled jobs and email notices that need attention, and close resolved tickets automatically after a set period. |

## Hosted demo

The public demo has example records for a reference laboratory. Its sign-in page lists shared
accounts and a password. Choose `demo_client_services` to work the staff queue or `demo_client`
to see the same desk from a clinic's portal. As `demo_supervisor`, open **Setup → Ticket rules**
to see the events that trigger pickup rules. Use synthetic data only. The demo resets daily.
[Open the demo](https://openbga-lab-ops.onrender.com/)

## Try it with Docker

With Docker Compose installed, run these commands in Bash or Zsh. The application and
PostgreSQL listen on your machine's loopback interface. This configuration is for evaluation.

```sh
git clone --branch main https://github.com/openbga/lab-ops.git
cd lab-ops
docker compose --profile app up --build --wait
# Type a password of at least 15 characters, not a common or predictable one, and press Enter.
read -rs DEMO_PASSWORD
export DEMO_PASSWORD
docker compose --profile app exec -e DEMO_PASSWORD web python manage.py seed_demo
unset DEMO_PASSWORD
```

Open <http://127.0.0.1:8000> and sign in with the password you chose. The seed creates the
following accounts. Running it again preserves their passwords and records.

| Account | Where to start |
| --- | --- |
| `demo_admin` | Open a laboratory by name in Regions and laboratories. Explore teams, categories, service targets and Ticket rules. |
| `demo_supervisor` | Complaints awaiting review, restricted ticket details, Audit review, with an example signed review, Access review, with an example unused account and an example signed access review, Controlled documents, taking a version from upload to the day it takes effect, and CAPAs, one with a plan approved and signed, an action it verified and a request for more time waiting for its decision |
| `demo_client_services` | Desk queues, calls, replies and assignments, and emergency access on a ticket whose patient information is hidden from it or on a restricted ticket it cannot open |
| `demo_account_manager` | Client organizations, sites, contacts and portal access |
| `demo_technical` | To decide and My tasks for an internal account change, technical questions assigned to the team, approving the controlled document waiting in review, reviewing the controlled form whose review is overdue, and the CAPA it owns, whose plan is not yet sent for approval |
| `demo_client` | Portal for the whole example clinic |
| `demo_client_water` | Portal for one site of the example water utility |

On a fresh demonstration, sign in as `demo_admin` and open **Setup → Ticket rules**.
**Route portal pickups** uses a decision table to choose a team and priority. The other two
examples act when a client replies and when a pickup stays unassigned for four business hours.
Use **Try rules** to check an example without changing a ticket. Timed rules need the
[scheduled jobs](docs/operations.md#scheduled-jobs) to run.

For the [Inventory demonstration](docs/inventory.md#try-the-demonstration), sign in as
`demo_supervisor` and open **Inventory**. Issue two boxes from lot GL-042 and check which
items now need replenishment.

Stop the trial with `docker compose --profile app down`. Its database stays in a named volume.

## Local development

Install Python 3.14, uv and PostgreSQL 17, or run PostgreSQL with the included Compose file.
From a clone of the repository:

```sh
uv sync --frozen
docker compose up --wait db
export DEBUG=true
export DATABASE_URL=postgresql://lab_ops:lab_ops@127.0.0.1:55432/lab_ops
uv run python manage.py migrate
uv run python manage.py collectstatic --noinput
uv run python manage.py runserver 127.0.0.1:8000
```

To load the same synthetic records, export a private `DEMO_PASSWORD` in a second terminal with
the same development settings, then run `uv run python manage.py seed_demo`. For a blank
laboratory, follow the setup below instead. Test commands are in the
[contributor guide](CONTRIBUTING.md#verify-your-change).

## Set up your laboratory

On a fresh PostgreSQL database, export the deployment settings from your secret manager or
process environment. Set `DEBUG=false`, a random `SECRET_KEY`, `DATABASE_URL`, `TIME_ZONE`
and your HTTPS host and origin. See [.env.example](.env.example) for setting names. Django
reads environment variables directly. Run these commands with the application's Python:

```sh
python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py setup_lab --lab-name "Your Lab Name" \
  --admin-username owner --admin-email owner@yourlab.example
```

The command prompts privately for the first administrator's password, which needs at least 15
characters and must not be a common or predictable password. For unattended setup, supply
`SETUP_ADMIN_PASSWORD` in the environment. Sign in at `/accounts/login/` and open
**Accounts & roles** to create staff accounts. An administrator creates each account. Each account
can enroll an authenticator app, passkey or security key. **Security settings** chooses which
accounts must have a second factor. See [Sign-in setup](docs/workflows.md#signing-in-and-accounts)
and [deployment requirements for keys](docs/operations.md#passkeys-and-security-keys).
Staff need an explicit **Can view patient information** grant
to access person-level identifiers, including staff with the administrator role, and an explicit
**Can review access and audit records** grant to open **Audit review** and **Access review**.
With the controlled documents module on, **Can approve procedures**, **Can approve policies**,
**Can approve forms** and **Can approve external documents** name who approves and reviews each type of document.
For [Lab eVal](docs/product.md#lab-eval), grant **Can approve software validation plans**
and **Can sign software releases for quality** to the appropriate staff. Neither comes with a role.

For optional staff sign-in through your laboratory's OpenID Connect provider, register the
deployment and link existing staff accounts. Local sign-in remains available, including for
the first administrator and client portal users. [Staff single sign-on](docs/operations.md#staff-single-sign-on)

Under **Setup > Regions and laboratories**, select a laboratory to open its profile. The
original laboratory supplies the contact details and logo on the client portal. Configure teams
and choose ticket categories. For a regional desk, add regions and performing laboratories, then
configure placement
rules and staff region grants. Open **Team access** to limit staff tickets to their teams. Both
access settings start off. Add client organizations and contacts, then grant portal access to
the appropriate organization or sites. [Desk setup](docs/workflows.md#12-set-up-the-desk)

To scan uploaded files before users can open or download them, configure the local ClamAV
scanner and run scheduled jobs. [Attachment scanning setup](docs/operations.md#attachment-scanning)

## Deploy to Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/openbga/lab-ops/tree/main)

The [Blueprint](render.yaml) creates a paid Docker web service and PostgreSQL 17 database.
Review the estimate in your own Render account before creating them. It generates the secret
key, connects the database, collects static assets during the build and runs migrations before
deploying. Automatic deploys are off. In the web service shell, run the `setup_lab` command
above to create the first administrator.

Render's assigned HTTPS hostname is configured automatically. For a custom domain, set
`ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`. Configure SMTP to enable password-reset and sign-in
email. For [ticket email](docs/operations.md#ticket-email), choose a signed SendGrid webhook
or a dedicated POP3 mailbox with supervisor review. To poll the mailbox, retry notices, deliver
outbound webhooks, send service target notices and close resolved tickets automatically,
run `python manage.py run_scheduled_jobs` every few minutes, for example from a Render cron job
([Scheduled jobs](docs/operations.md#scheduled-jobs)). The process and database health endpoints are `/health/` and `/ready/`. Back up PostgreSQL
and test a restore before storing laboratory records. For the separate, destructive demo reset
job, see [Public demonstration](docs/operations.md#public-demonstration).

## Documentation

| Guide | Contents |
| --- | --- |
| [Product scope](docs/product.md) | Laboratory workflows, roles and access rules |
| [Workflows](docs/workflows.md) | Staff and client journeys |
| [Inventory](docs/inventory.md) | Set up internal supplies, receive lots, issue stock and try a recount |
| [Roadmap](docs/roadmap.md) | Planned work |
| [Inbound API](docs/inbound-api.md) | Connect external systems, configure access and try synthetic examples |
| [Outbound webhooks](docs/webhooks.md) | Register receivers for ticket and quality events and verify signed deliveries |
| [Operations](docs/operations.md) | Hosting, backups, restore, mail and public demos |
| [Safeguards reference](docs/safeguards.md) | What the application records or enforces for each cited safeguard, and what stays with the laboratory and its host |
| [Architecture](docs/architecture.md) | Application boundaries, storage and integrity |
| [UI standards](docs/ui-standards.md) | Interface conventions and phone support |
| [Accessibility](docs/accessibility.md) | Keyboard use, checks and known gaps |

## Contributing

See the [contributor guide](CONTRIBUTING.md) and [Code of Conduct](CODE_OF_CONDUCT.md).
Please report vulnerabilities privately using the [security policy](SECURITY.md), which also
describes which security checks run and when.

## Project and support


OpenBGA Lab Ops is part of [OpenBGA](https://github.com/openbga) and an open-source project of [BGASoft](https://bgasoft.com), a laboratory software company.

**Community use.** The software is provided as is under the AGPL-3.0-only licence. The project does not include a support commitment: issues and pull requests are welcome and are answered on a best-effort basis.

**Enterprise support.** BGASoft offers paid support and services for organizations that run this software. Are you looking for support? Contact [bgasoft.com](https://bgasoft.com). Please do not use GitHub issues for support requests of that kind.

## Licence

Copyright (C) 2026 BGASoft Inc. and OpenBGA contributors.

OpenBGA Lab Ops is free to use, with no licence fee and no per-user pricing. Its source is
published under the GNU Affero General Public License version 3 only (AGPL-3.0-only), so anyone
may use, study, change and share it under that licence. BGASoft offers optional paid
[hosting](https://bgasoft.com/openbga/) and
[support and implementation](https://bgasoft.com/services/open-source-support/).

If you deploy a modified version, set `SOURCE_CODE_URL` to the corresponding source so users
can reach it from the application's footer. The trademark notice and bundled component licences accompany the
software. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [Third-party notices](THIRD_PARTY_NOTICES.md).
