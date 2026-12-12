# OpenBGA Lab Ops operations

Use the [installation guide](../README.md) to set up the application. The procedures below
cover recovery, access controls and the optional public demonstration.

## What is protected

PostgreSQL holds the application state, including accounts and MFA credentials, client
records, tickets and conversations, form answers, attachment bytes, lab logos and audit
events. Back up the entire database. The container filesystem is disposable.

Keep the database backup encrypted and restrict access. It contains the authentication
secrets and recovery codes stored by django-allauth. Back up the deployment configuration
and secret keys separately in a secret manager. Reusing the deployment's secret key on
recovery preserves signed sessions, tokens and the seal used by a demonstration database.

The database enforces restrictions on updating and deleting history. A database owner or
superuser can change the schema or disable triggers. Restrict database administration and
keep separately protected backups.

## Decisions the operator must make

Set recovery time and recovery point objectives, backup retention, an encrypted off-provider
destination and a restore-test schedule. Check that the provider's plan meets those
objectives. Give each person a separate account so that audit events and independent
complaint reviews identify the people involved.

## Take a backup

Use PostgreSQL 17 client tools. Configure connection details using PostgreSQL service
definitions and a protected password file. The examples use service names `lab_ops_source`
and `lab_ops_restore`. Give the second service its own empty database on an isolated
instance. Confirm the database and host before running a restore.

```sh
pg_dump --dbname=service=lab_ops_source --format=directory --jobs=4 --no-owner --file=lab-ops.dump
```

Encrypt and copy the backup to its destination. Record the time, application revision and
database version. To compare source and restored counts, suspend writes while taking the
dump and recording the source counts. Queries issued separately from the dump can otherwise
see a different snapshot.

## Restore into an isolated database

```sh
pg_restore --exit-on-error --no-owner --no-privileges --jobs=4 \
  --dbname=service=lab_ops_restore lab-ops.dump
```

Use a role with permission to create the objects in the empty database. Grant the application
role its usual privileges before testing. A provider's point-in-time recovery can also
supply an isolated restored database.

## Verify the restore

1. Start the same application revision with its database connection pointed at the restore.
   Keep outbound mail disabled. Run `python manage.py migrate --check`.
2. Compare these counts with the source summary taken while writes were suspended. An
   installation that captures additional business records can include their tables too.

   ```sql
   select 'accounts', count(*) from accounts_user
   union all select 'organizations', count(*) from clients_client
   union all select 'tickets', count(*) from desk_servicerequest
   union all select 'entries', count(*) from desk_requestentry
   union all select 'attachments', count(*) from attachments_attachment
   union all select 'audit events', count(*) from core_auditevent
   union all select 'access records', count(*) from core_accessrecord;
   ```
3. Check stored files and logos. Both queries should return zero.

   ```sql
   select count(*) from attachments_attachment a
   left join attachments_attachmentblob b on b.attachment_id = a.id
   where b.data is null or octet_length(b.data) <> a.size
      or encode(sha256(b.data), 'hex') <> a.sha256;
   select count(*) from core_lablogo where encode(sha256(image), 'hex') <> sha256;
   ```
4. For a revision with shared signing, run `python manage.py check_signatures` on the restore
   and record the result. Investigate any discrepancy or incomplete scan before relying on it.
5. For a revision with record history, run `python manage.py check_history` on the restore
   and record the result. Compare non-internal triggers against the original database.
6. Verify the restore serves `/ready/`. Sign in, open a known ticket and download an
   attachment using an account entitled to read it. Record the result of the drill.

## Recover production

For a bad application release, check whether the previous revision works with the current
schema before redeploying it. Restoring an older database discards newer writes.

For data loss, stop writes and retain the damaged database. Restore to a separate database,
verify it and reconcile records created since the backup with the laboratory. Switch the
application to the verified database. Keep the old copy for the laboratory's recovery and
retention requirements.

## Security settings

Setup > Security settings shows administrators the values this deployment runs with, among them
the session limits, the failed sign-in limit, `SECURE_HSTS_SECONDS`, `CONTENT_SECURITY_POLICY` and
whether email sign-in codes are available. Administrators set the session limits and signing
policy on that page. Change deployment settings on the host. The page compares the configuration
files as they were when the application started, so
restart the application after changing them, and do not replace them while it starts or runs.
Bytecode compiled in unchecked-hash mode is not compared with its source, so do not ship the
configuration that way. The [safeguards reference](safeguards.md) separates what the application does from what
stays with the laboratory and its host.

## Set up Privacy records

1. In **Regions and laboratories**, turn on **Privacy records** and give a reason. A superuser
   grants **Can view patient information** in the admin console. Check the recipients' team
   and location access. Supervisors with the capability can record incidents.
2. For request intake, use **Ticket categories** to **Load presets** and select **Privacy
   requests**. Review the categories, staff forms and initial routing to Quality.
3. In **Privacy settings**, enter the actual response period for each request type the
   laboratory handles and add its approved identity and authority check methods. A request
   needs a configured period before it can be registered, and a check needs an active
   method for each of its two parts.
4. Open the original performing laboratory's profile from **Regions and laboratories** or use
   **Security settings** to record the deployment's **Privacy contact** and **Security contact**.
   Use each laboratory's own profile to record its local contacts. Staff use the contacts to
   route reports under the laboratory's procedure.

When someone reports a privacy issue, staff can send it to the privacy or security contact
using the laboratory's approved channel. Use a ticket or order reference and keep patient
names, identifiers and evidence out of ticket text and attachments. Staff handling a request
or complaint log it in its restricted category, then record the date received using
**Privacy request** on the ticket. They can keep a verification record against the ticket
or a logged contact. Supervisors can choose **Record incident** on a ticket, or start from
**Incidents**. When regional access is on, starting an incident without a ticket requires
**Every region**. Use the list's discovery-year filter to review a year as part of the
laboratory's reporting process. Lab Ops records notices after they are given and sends no
external reports.

Switching **Privacy records** off hides its working pages, stops new privacy intake and keeps
the records. Existing tickets in privacy categories retain their protection. Switching off
**Nonconformance and corrective action** independently hides incident links to corrective
work and preserves them for when it is on again.

## Upgrade for electronic signatures

1. Arrange a maintenance window and take the [database backup](#take-a-backup). Plan for eligible
   second signers, especially for in-progress internal audits and document or CAPA decisions.
   Every signer needs a usable password. If you plan to require a signing code, check that
   signers have enrolled an authenticator app for their account.
2. Stop routing traffic to old web instances and drain in-flight requests and any other old
   writers before reopening the service. Pause the old scheduled job runner and replace it with
   the new revision. Run `python manage.py migrate` once with the new image. The upgrade is
   additive for historical signatures. Old workers can still submit decisions under their old
   rules on the expanded schema, bypassing new signing checks and writing historical-format
   signatures or reviews. Keep them out of service once the new policy applies.
3. Start only the new revision. Check `/ready/` and open **Setup > Security settings > Electronic
   signatures**. The initial settings require a username and password at each signing, with a
   15-minute pause after five consecutive incorrect attempts per account. The authenticator-code
   requirement is off by default. Independence starts on for document approval and signed return,
   CAPA plan approval and signed rejection, CAPA closing, CAPA action verification and signed
   return, and internal audit report approval. Administrators can change these settings with
   confirmation and a reason. Setting ranges are 1 to 100 failed attempts and 1 to 1,440 minutes
   for the pause.
4. Check existing signed records and run **Check signature integrity** with the new image and
   production database before resuming normal traffic. Follow the [verification procedure below](#verify-stored-signatures).
   Resume the scheduler on the same revision.

Audit and access reviews signed before the upgrade keep their original signature and checksum.
Their new link fields stay empty. New reviews store a link to a version 2 shared sign-off.
Existing shared sign-offs keep their original version 1 content and checksums. In-progress
internal audits use Prepare report before approval. If the audit changes after preparation,
the lead auditor prepares it again and gives a reason.

Use a forward fix if the new signing policy must stay in force during recovery. An older
application cannot enforce that policy, and may not recognize a new decision or its evidence.
Keep the migrated database and check compatibility before attempting a code-only rollback.
The signing migrations protect stored evidence on reversal. In particular,
`audit_review.0009` refuses reversal when linked reviews exist, and `core.0017` refuses reversal
once there is a version 2 sign-off, a saved policy or a positive signing-failure count.
The document, CAPA and software release migrations also guard new decision history on reversal.

## Upgrade for record history

1. Take a [database backup](#take-a-backup). Stop routing traffic to the old application and
   drain in-flight writes. Pause the scheduled job runner. Old workers can still make changes
   using the earlier audit format on the expanded schema.
2. Run `python manage.py migrate` once with the new image. Run
   `python manage.py check_history` against the migrated database. Resolve any [reported
   problems](#verify-history-protection) before resuming writes.
3. Start the web application and job runner on the new revision. Check `/ready/` and
   **Setup > Security settings > History protection**. Open **Record history** on a known quality
   record with an account entitled to read it.

The migrations add revision storage and saved reasons. Older events retain the data available
at the time, so older records can show incomplete history. Migration `core.0018` refuses reversal
once a record revision exists. Use a forward fix to keep recording revisions during recovery.

## Marking a password as compromised during an upgrade

A superuser marks a password as compromised in the admin console. Only server processes running a
release that has this feature know about marks: while a deployment is still replacing processes of
an earlier release, or after rolling back to one, a process of the earlier release lets the marked
password sign in on its own and serves that session, and a password set there does not lift the
mark (set it again once the deployment has finished). A process of this release ends such a session
at its next request for a page there. Mark passwords once every process runs the new release, and check open
marks after a rollback; for an urgent case while processes are being replaced, also clear Active on
the account until the deployment has finished, which every release refuses at sign-in. Reversing the `accounts` migration 0008 deletes every mark, open or lifted,
with the copies of the marked passwords' stored hashes; the audit events stay. Removing a password
hasher from `PASSWORD_HASHERS` that a mark's stored hash uses stops that password being refused as
a new one; Security settings then reports the setting as changed.

## Sign-in history

The `accounts` migration 0009 adds the table `accounts_signinevent`, the column
`accounts_accountsession.factor` (with a database default, so a release still running during the
upgrade keeps signing people in) and database triggers: the database writes each session's
sign-in and sign-out to the history, and refuses to change or delete an entry. A session started by
the earlier release while the deployment runs shows its sign-in without what it proved. The
history starts at the upgrade: a session open then shows only its sign-out. While the deployment
replaces the earlier release's processes, the failed attempts they handle, and the refusals they
make without starting a session, are not in the history (the earlier release's sign-in log may
have some of them); a sign-in such a process refuses by starting its session ended (a password
marked as compromised, given alone) is, since the database writes it. Refusals by the failed
sign-in limit add at most one entry a minute for each account, step and address, so a flood of
refused attempts does not add a row each. A wrong password or code that is checked adds one entry
to the history of the account it is recorded for (at sign-in, a wrong password whose name matches
no account, or several, adds none; on re-authentication it belongs to the signed-in person). At
sign-in the failed sign-in limit bounds the passwords and the second factor's codes checked, and
each emailed sign-in allows a few wrong codes in all, resends included; the account menu's Change
password has a limit of its own (five a minute for each account), and the admin console's own
Change password has none. Entries are kept, with
no retention period and no setting to remove them; accounts are deactivated, not deleted, and an
account deleted by other means leaves its history in place, under its id. Do not delete accounts:
if one were deleted and the account id sequence then reset (Django's `loaddata` does), a new
account could be given the deleted one's id and would list its entries. Reversing migration 0009 deletes the whole history. The
browser and address recorded are those the request reported; the address follows
`ALLAUTH_TRUSTED_PROXY_COUNT` or `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` (see below), so behind a proxy
without either, every entry shows the proxy's address. The sign-in log gains one line: a sign-in
whose session starts ended because its account was deactivated while it was under way is logged
as `signout.deactivated` once that commits (a refusal before any session starts adds no line);
its other lines are unchanged.

## Upgrade for regions and performing laboratories

Apply the migrations and replace web and scheduled-job workers before configuring the new rules
or enabling **Region access**. The upgrade creates one performing laboratory from the existing
profile and assigns existing teams and tickets to it. Existing address countries and ticket
countries and regions are blank. No regions, placement rules or region grants are installed.
Existing service targets remain general across laboratories and regions. Existing business
clocks keep their deadlines and their original deployment time zone.

For a regional deployment, configure the country map, laboratories and their teams before
adding placement rules and local service targets. Prepare named region grants or **Every
region** grants, and check staff access on both sides of a transfer before turning on the
policy. Regional access starts off. Keep application access and database access independently
controlled. The regional policy applies to requests served by the application. Backup,
restore and database access cover the entire deployment.

The country migrations refuse reversal once an affected address has a country. The service
calendar migration refuses reversal if records use an explicit calendar time zone, a target
scoped to a laboratory or region, or clock transfer history or a saved zone different from the
organization's. [Workflow setup](workflows.md#12-set-up-the-desk)

## Upgrade for laboratory profiles

1. Schedule a maintenance window and take a [database backup](#take-a-backup) with writes
   suspended. Stop traffic to the old web application, drain in-flight requests and stop any
   other old writers, including the scheduled job runner, before migrating. An older process
   can still write to the old shared profile fields on the expanded schema, where the new
   application no longer reads them.
2. Run `python manage.py migrate` once with the new image. The migrations attach existing
   certificates and security, privacy and director contacts to the original performing
   laboratory and copy the old phone, email, website and logo there. They copy the old address
   only when every address field on that laboratory is blank. An address with any recorded
   field stays as entered. Earlier profile change events remain in the original laboratory's
   history. The deployment keeps its name, time zone and retention statement.
3. Start the new web revision and check `/ready/`. In **Regions and laboratories**, open the
   original laboratory and verify its address, contacts, logo, certificates and history.
   Review the deployment contacts in **Security settings** and, if applicable, check the
   client portal home and the director displayed in **Controlled documents**. Start the
   scheduled job runner on the new revision.

Reversal is guarded when it would discard newly recorded laboratory contact details or logos,
or leave contacts or certificates on another laboratory. Use a forward fix to preserve newer
profile data during recovery.

## Upgrade for staff team access

Apply the migrations and replace web and scheduled-job workers before enabling **Team access**.
The setting starts off and the upgrade grants nobody **Can access tickets across teams**.
Review team memberships and any direct grants before enabling the setting. With **Region access**
on, test an ordinary ticket and an active assignment in each location where staff need to work.
Rolling back to an older application version stops enforcement of **Team access**. Reversing
the migrations also removes the setting and cross-team grants.

## Assistant connections

[Assistant access](assistant-access.md) starts off. Before enabling it, set the public
origin, check proxy logging and test authorization, reads and disconnection with synthetic
records. The guide covers changing the origin, ending a connection and recovering from
interrupted token renewal. Review the list of approved services and their permissions
whenever the laboratory changes what it shares.

## Inbound API

Apply the release's database migrations before connecting systems. Serve `/api/v1/` over HTTPS.
If TLS terminates at a reverse proxy, have it set `X-Forwarded-Proto` from the actual connection
and replace any client-supplied value. Keep authorization headers, idempotency keys, query
strings and bodies out of proxy logs. Use `X-Request-ID` to match calls with request logs and
audit activity. Run the scheduled jobs for `remove_snapshots` to delete expired ticket-link
snapshot values. [Connection setup and API limits](inbound-api.md)

## Access records

The `core` migration 0009 adds the table `core_accessrecord`, a trigger that refuses to change or
delete a row, and the column `core_auditevent.request_ref` with a database default, so a release
still running during the upgrade keeps recording change events (without a request ID). A process
of the new release records the reads it serves from the moment the migration has applied; a process
of the earlier release, while it still serves requests, records none, so the records are complete
from the moment no earlier process serves traffic. Change events recorded before the upgrade keep a
blank request ID.

An access record is written for each ticket page, audit history, Who opened it, Form details or
complaint form page drawn, each file downloaded, each patient-marked answer or person-level key
shown and each new ticket opened with Request again, so the table grows by about one row per such
page view, plus one for each patient-marked answer a portal ticket page shows, plus one for each
ticket whose entries a client organization's timeline page shows (up to 25 for a page). It holds
account and ticket ids, two short codes, the file, answer or link id and the request ID, never
content. Records are kept with no retention period and no setting to remove them; accounts and
tickets are never deleted by the application, and a record of an account deleted by other means
stays under its id. If a record cannot be written (the database refuses the insert), the page is
not sent and the request fails with a server error, logged by `lab_ops.request` with its request
ID. Reversing migration 0009 deletes every access record and every change event's request ID.

This release sends no Django error report: `config/logging.py` replaces Django's handlers,
including the one that mails `ADMINS`, and with `DEBUG` off the error page shows nothing of the
request. A deployment that adds a mail handler or another reporter of Django's error report gets
the request's posted values, the names of uploaded files and the variables of the code that failed,
which can include ticket text; do not add one where tickets can hold patient information. A
password asked for again and a sign-in's credentials are hidden from such a report in this
application's own code, but Django's sign-in passes the password to its authentication backend as
an argument its report filter does not hide.

## Sign-in limits behind a proxy

Failed sign-ins, password resets and sign-in code requests are rate limited. By default the
address is the connecting peer. If a proxy serves everyone, requests can share one
per-address limit. Set `ALLAUTH_TRUSTED_PROXY_COUNT` to the number of trusted proxies
appending to `X-Forwarded-For`, or set `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` to a header
your platform overwrites with the visitor's address. Verify the selected value from a known
client. Make sure visitors cannot supply that value themselves. The counters are kept in the
database table `lab_ops_cache`, which a migration creates, so every worker and instance shares
them. Their keys are HMACs made with `SECRET_KEY`: the table holds no name or address, and
rotating the key starts every count afresh. Every write or deletion removes the entries that have
expired, and none is removed to make room; an expired entry stays until the cache is next
written, which a sign-in attempt does and opening a page does not. A completed sign-in with a second factor, and a password reset, clear the failures
counted for their network address, and the reset those counted for the account's email addresses.
Replacing `CACHES` with a per-process cache would give
each worker its own counters again, and the Security settings page would say the configuration
changed. The same setting chooses the address recorded for
each session at sign-in and shown on Where you are signed in, and for each entry of the sign-in
history; without it, every session shows the proxy's address.

## Browser security headers

The default Content Security Policy restricts resources to the application's origin.
The Permissions Policy disables camera, microphone, geolocation, payment and USB access.
`CONTENT_SECURITY_POLICY` replaces the entire policy. Review any replacement before deployment.

## Request size

The application rejects declared bodies larger than `MAX_REQUEST_BODY_BYTES` (12 MiB
by default). Configure a body-size limit at the reverse proxy to cover requests without
a declared length. Attachment type, count and file-size checks also apply in the application.

## HTTPS policy

With `DEBUG=false`, HTTP redirects to HTTPS and cookies are secure. The default
`SECURE_HSTS_SECONDS` is one hour. Increase it once every applicable host works over HTTPS.
Enable `SECURE_HSTS_INCLUDE_SUBDOMAINS` only if all subdomains support HTTPS.

## Email

Production mail is disabled until configured. Set the SMTP values in [.env.example](../.env.example)
and verify delivery with a test account. Store credentials in the host's secret settings.
Set `PUBLIC_URL` to the external HTTPS origin so sign-in links reach the correct deployment.

Ticket notices include the number, a fixed event description, the laboratory name and a
sign-in link. Each is recorded with the change and sent after the change commits. An SMTP
failure leaves the ticket change in place: the notice waits and the scheduled jobs retry it. The
`lab_ops.notifications` logger records each failed attempt with the notice id, the ticket number,
the recipient's account id and the error's class, never an address or the server's message.
Administrators see failed notices and those waiting to be retried on the Scheduled jobs page.
With `EMAIL_BACKEND` set to the dummy backend, notices are recorded as not sent and are never sent
later, even after mail is configured. `EMAIL_TIMEOUT` (10 seconds by default) bounds how long a
send waits for the mail server. The attempt right after a change stops at the first notice the
server does not take, and once one timeout has been spent, so a slow server delays a save (a bulk
action over many tickets included) by about one timeout, and the rest wait for the scheduled
jobs. A run of `send_notices` stops after three failed sends in a row and leaves the
rest for the next run.

## Scheduled jobs

Run `python manage.py run_scheduled_jobs` every five minutes from the host's scheduler, with the
same image, settings and database as the web service. One run retries waiting notices, sends
service target notices, checks timed ticket rules (`ticket_rule_timers`) and approval deadlines
(`approval_reminders`), closes resolved tickets
after the period an administrator sets, counts active trend rules when the nonconformance
module is on, removes typing kept across a sign-out after 24 hours, and checks stored signatures. `count_trends` runs
before `send_notices` so its notices can go out in the same run. Without the scheduler, notices
are attempted once after a change, and a trend rule is counted only when a supervisor saves it.
Approval requests remain open when a target passes. A delayed run sends the latest due
reminder and records any outstanding supervisor escalation. The scheduler never decides a step.
Typing expires after 24 hours and stays in the database until a job removes it.

- Overlap is safe: a run that starts while another holds the lock prints that nothing was done and
  exits normally.
- A failed job exits with an error status, so the scheduler can alert. The `lab_ops.jobs` logger
  records each job's counts and any error's class and frames.
- The Scheduled jobs page (Setup) shows each job's last run and warns when no run started in the
  last 30 minutes. With region access on, job results that cover tickets across the organization
  require **Every region**. When either team or region access is on, ticket notices follow
  the administrator's ordinary ticket access.
- Use `--job <name>` to run one job by hand, for example `--job send_notices`.

On Render, a cron job with the web service's image works: schedule `*/5 * * * *`, command
`python manage.py run_scheduled_jobs`, and the web service's `DATABASE_URL`, `SECRET_KEY`,
`TIME_ZONE` and mail settings. It is a separate paid service that `render.yaml` does not create.
Deploy it from the same release as the web service.

Upgrade note: clocks already past their target when this release is installed are marked as
noticed by migration `service_levels.0003`, so the first run does not notify old breaches.

## Verify stored signatures

Run the checks using the same image and database as the web application.

| Command | Result |
| --- | --- |
| `python manage.py run_scheduled_jobs --job check_signatures` | Runs **Check signature integrity** now and updates **Setup > Security settings > Signature integrity**. A completed check records the result and discrepancy counts. An incomplete scan makes the job fail and preserves the last full result. |
| `python manage.py check_signatures [--timeout SECONDS]` | Runs a read-only check and prints the finish time, checked and discrepancy counts, and up to ten discrepant row IDs in each group. It exits nonzero if it finds discrepancies or cannot finish. Use a larger timeout if the scan needs more than the default 30 seconds. |

The scan covers shared sign-offs, including disabled modules, and both historical and linked
audit and access reviews. It recomputes stored checksums and verifies the review links and signed
facts. Its scope is stored signatures and signed reviews. It does not inventory all domain
records for missing signatures or check whether the signed work was correct.

Administrators with **Every region** when region access is on can see the last full check and
any newer incomplete attempt. A completed result is marked stale after 30 minutes. A discrepancy
shows which group and row to investigate. Preserve the affected records and compare them against
a protected backup. If a scan stops early, investigate the reported timeout or database error
and run it again. A full scan with discrepancies still completes the scheduled job, so consult
the reported discrepancy count as well as the job status.

## Verify history protection

Run `python manage.py check_history` against the database used by the web application.
Administrators see the same live result in **Setup > Security settings > History protection**.
The check reads the PostgreSQL catalogue and verifies the expected triggers are on the relevant
tables, enabled for application writes and configured for the expected events and timing. It
includes triggers for modules that are switched off. The command exits with an error when a
trigger is missing, disabled or has unexpected events or timing, or when it cannot read the
catalogue.

Use the reported table and trigger names to investigate the schema against the deployed release.
The check reports the current protections. Verifying the contents of earlier records requires
evidence such as a separately protected backup.

## Logs

`lab_ops.request` records the generated request ID, HTTP method, matched route, status
and duration. Use the `X-Request-ID` response header to correlate an error. Change events
(`core_auditevent.request_ref`) and access records (`core_accessrecord.request_ref`) keep the same
ID, so a log line can be matched with what that request changed or read.
`lab_ops.signin` records sign-ins, failures, explicit sign-outs and sessions ended by the session
limits (`signout.inactivity`, `signout.maximum`), a deactivation (`signout.deactivated`), a new
password (`signout.new_password`), the person from another of their sessions
(`signout.signed_out_elsewhere`) or a superuser (`signout.administrator`). Treat usernames as
personal data. Set access and retention limits for platform and proxy logs too.
Authenticated signing refusals appear in database Sign-in history and as `signing.refused`
change events. The signing pause uses its own per-account counter. Keep credentials, bodies,
URLs carrying tokens and ticket contents out of operational logs.

## Software bill of materials

Each release published on GitHub carries a software bill of materials (SBOM) of the container
image, in SPDX and CycloneDX formats, and each run of the security checks keeps one for 90 days
([What is checked](../SECURITY.md#what-is-checked)). It lists the operating-system packages,
Python, and the Python and browser packages in the image. An image built later, by you or by a
host that builds from the Dockerfile, can contain newer operating-system packages from the
updated base image. To describe what you run, generate an SBOM from your own image and scan it,
from a checkout of the release you deploy (its `.syft.yaml` and `.grype.yaml` apply):

```sh
mkdir -p build
syft scan docker:lab-ops:local --config .syft.yaml --output cyclonedx-json@1.6=build/lab-ops.cdx.json
grype sbom:build/lab-ops.cdx.json --config .grype.yaml
```

The project's checks cover its source and image, not your host, configuration or network.

## Public demonstration

Use a dedicated deployment with synthetic data. To display shared sign-in credentials,
run `seed_demo --announce-accounts` with a public `DEMO_PASSWORD` and a different,
private `DEMO_ADMIN_PASSWORD`. The seed checks that announced accounts have the expected
permissions, organization and site access. Publishing credentials requires a demonstration
initialized from an empty database, with team and regional ticket access off and no regional
grants on the shared accounts.

For a scheduled reset, set `ALLOW_DEMO_RESET=true` **only on the demonstration reset job**.
The reset erases application records, including sessions, sign-in history, audit history and access records, and reseeds in
one transaction. It requires an empty or sealed demonstration database and matching
migrations. A laboratory initialized with `setup_lab` is ineligible.

A fresh demo and each reset turn on Training records and create two synthetic training sessions.
On an existing demo, rerunning `seed_demo` preserves the laboratory's Training records setting.

`render.demo.yaml` defines an optional paid cron job for an existing demonstration web
service and database. The job shares their source revision, database connection and signing
key. Set both demo passwords when configuring it. Its default schedule is 08:00 UTC daily.
Change the schedule and the public reset notice together. A regular deployment uses
`render.yaml`; its deploy button creates no reset job.

Deploy each release to the web service and reset job together. If using automatic deploys,
point both services at the same branch and enable deployment after CI passes. A web deploy
applies migrations. Seed changes take effect on the next demonstration reset. A fresh
demonstration includes Privacy records with example periods, methods and records. On a
laboratory deployment, enter your own periods and methods in Privacy settings.
