# OpenBGA Lab Ops operations

Use the [installation guide](../README.md) to set up the application. The procedures below
cover recovery, access controls and the optional public demonstration.

## What is protected

PostgreSQL holds the application state, including accounts and MFA credentials, client
records, tickets and conversations, form answers, attachment bytes, held ticket email, lab logos
and audit events. Back up the entire database. The container filesystem is disposable.

Encrypt the entire database backup and restrict access. PostgreSQL can hold sensitive
information beyond the fields covered by application encryption, and copies taken before
activation can contain those fields in plaintext. Back up the deployment configuration and
secrets separately in a secret manager. Restore the deployment's `SECRET_KEY` to preserve
signed sessions, tokens and the seal used by a demonstration database. For an encrypted database,
also retain the data keys and their order for the backup's recovery point.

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
database version. Record a reference to the matching secret-manager version for encrypted
backups and point-in-time recovery. Store key material separately from the backup. To compare
source and restored counts, suspend writes while taking the dump and recording the source
counts. Queries issued separately from the dump can otherwise see a different snapshot.

## Restore into an isolated database

```sh
pg_restore --exit-on-error --no-owner --no-privileges --jobs=4 \
  --dbname=service=lab_ops_restore lab-ops.dump
```

Use a role with permission to create the objects in the empty database. Grant the application
role its usual privileges before testing. A provider's point-in-time recovery can also
supply an isolated restored database.

## Verify the restore

1. Use the application revision and secret configuration that match the recovery point. For
   a backup taken after field encryption was activated, set `DATA_ENCRYPTION_KEYS` with the key
   active at that recovery point first. For a backup taken before activation, leave it unset
   for this drill. Keep outbound mail and scheduled jobs disabled. Point the application
   at the isolated restore and run `python manage.py migrate --check`.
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
5. For a revision with audit seals, run `python manage.py check_audit_seals` on the restore
   before resuming scheduled jobs. If you retained a signed checkpoint for this backup or an
   earlier one from this database, pass its path with `--checkpoint`. Investigate a failed check
   before relying on the restored history.
6. For a revision with record history, run `python manage.py check_history` on the restore
   and record the result. Compare non-internal triggers against the original database.
7. Start the restored application and verify it serves `/ready/`. Sign in, open a known
   ticket and download an attachment using an account entitled to read it. For an encrypted
   restore, check authenticator sign-in, exact **Find by patient key**, and authorized
   reveals of a person-level key and a stored form answer. Use a designated test account
   and synthetic records for these checks. Record the result of the drill without the
   values or credentials.

## Recover production

For a bad application release, check whether the previous revision works with the current
schema before redeploying it. Once field encryption is active, use a release that supports
it. Restoring an older database discards newer writes.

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

## Activate field encryption at rest

Field encryption is optional until activated. The **Field encryption at rest** item in
**Setup > Security settings** reports whether a key is configured. See the
[product scope](product.md#field-encryption-at-rest) for the fields covered.

Provision `DATA_ENCRYPTION_KEYS` as a deployment secret. Its value is a comma-separated
list of `id:base64` pairs, with the active key first. For first activation, supply one pair.
Use a fresh, randomly generated 32-byte key encoded in Base64. Key IDs must be unique, use
1 to 32 letters, digits, underscores or hyphens, and identify the keys in the secret
manager. Keep the setting out of Git, command arguments and logs. Keep `SECRET_KEY`
unchanged during the conversion so existing sessions can be read.

For an existing installation, arrange a maintenance window. Stop traffic, drain and stop all
web processes, and pause scheduled jobs, imports and any other writers. Disable automatic
restarts during the window and take a [database backup](#take-a-backup). For a fresh
installation, set the secret before the first migration and finish this procedure before
starting services.

Use the new release for maintenance and run these commands from a process with the secret
in its environment. Use the database role that owns the application tables.

| Database state | Command to activate |
| --- | --- |
| Fresh database or upgrade where `core.0020_data_encryption` has yet to run | `python manage.py migrate --noinput` |
| Migration already applied without a key | `python manage.py migrate --noinput`, then `python manage.py rotate_data_key` |

Conversion acquires exclusive table locks and commits covered rows together. If a lock is
busy or conversion fails, keep services stopped, resolve the reported problem and rerun the
failed command. Allow time for the scan on a large database. Conversion preserves existing
authenticator enrolments, used recovery-code status and form history. Migration
`core.0020_data_encryption` refuses reversal after activation.

Give the web and scheduled-job processes the same active key and start only the new release.
Web startup and the scheduled-job runner check that the configured active key matches the
database. Before reopening normal traffic, check `/ready/` and look for **Key configured** in
**Security settings**. With an entitled test account and synthetic records, check authenticator
sign-in, exact-key lookup and the authorized reveals described in
[Verify the restore](#verify-the-restore). Take a fresh encrypted backup. Pre-activation
dumps, storage snapshots and archived database logs may still contain older plaintext.
Keep them protected for their applicable retention periods.

## Rotate the data key

1. Stop traffic, drain and stop all writers as for first activation, and take a
   [database backup](#take-a-backup). Record its secret-manager version before changing keys.
2. In the maintenance environment, add the new `id:base64` pair first in
   `DATA_ENCRYPTION_KEYS`. Keep the previous key and any older keys needed to read the
   current database in the list. Run `python manage.py rotate_data_key` as the database
   role that owns the application tables. The command rewrites covered values and updates
   exact-key lookup digests together. It reports counts, with no protected values.
3. After **Field encryption is current**, run the same command with only the new key
   configured. Expect zero updated rows in all three counts. If the command fails, keep
   writers stopped and check the previous keys and stored data. A failed rotation commits
   no changes, so use the key configuration from the last successful conversion when
   restarting.
4. Configure the restarted processes with the new key. Repeat the activation checks and
   take a fresh encrypted backup. Keep old keys in the secret manager until the last
   backup, snapshot or point-in-time recovery point that needs them has expired.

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
Change password has none. The application keeps sign-in entries permanently. Accounts are
deactivated, not deleted, and an account deleted by other means leaves its history in place,
under its id. Do not delete accounts:
if one were deleted and the account id sequence then reset (Django's `loaddata` does), a new
account could be given the deleted one's id and would list its entries. Reversing migration 0009 deletes the whole history. The
browser and address recorded are those the request reported; the address follows
`ALLAUTH_TRUSTED_PROXY_COUNT` or `ALLAUTH_TRUSTED_CLIENT_IP_HEADER` (see below), so behind a proxy
without either, every entry shows the proxy's address. The sign-in log gains one line: a sign-in
whose session starts ended because its account was deactivated while it was under way is logged
as `signout.deactivated` once that commits (a refusal before any session starts adds no line);
its other lines are unchanged.

## Passkeys and security keys

Staff and client portal accounts can use WebAuthn keys for their second sign-in factor.
A person can choose **Passwordless** during enrollment for sign-in using just a supported key.
[Operator workflow](workflows.md#set-up-and-use-a-key)

Serve the production application on its public HTTPS hostname and preserve that host at the
reverse proxy. Include it in `ALLOWED_HOSTS` and use the same hostname for enrollment and
sign-in. The browser and the server check the site's identity, and the application uses the
request hostname as the WebAuthn relying party ID. If the public hostname changes, keys enrolled
for the old hostname need to be registered again on the new one. Plan access through another
sign-in method before moving. For local development, use `http://localhost` with a compatible
browser. Keep origin verification enabled.

Upgrade with the normal `migrate --noinput` step, collect the new static assets and replace the
web and worker processes. Migration `accounts.0022_passkey_sign_in` adds key-related choices for
session and sign-in history. It does not enroll keys or rewrite earlier history. If rolling back
to a release without WebAuthn sign-in, check that affected users have another working sign-in
method in that release before switching back.

## Staff single sign-on

Staff single sign-on is optional and starts off. Upgrade with the normal `migrate --noinput`
step and replace all web and worker processes before enabling the provider. Migration
`accounts.0021_staff_identity` adds the link records and
their history protection. It creates no links for existing accounts. Removing a link preserves
its history, so the migration cannot be reversed after the first link has been recorded.

The deployment operator registers one confidential OpenID Connect client per deployment. The
provider must offer discovery and signing keys, authorization code sign-in with S256 PKCE,
`client_secret_basic` for token exchange, and ID tokens signed with RS256. Use HTTPS URLs with DNS
names on port 443 for the provider. Server-side endpoints on hosts other than the issuer need
publicly routable addresses. The provider must issue an ID token whose sole audience is this
deployment's client ID. The application requests the `openid` scope.

| Setting | What to supply |
| --- | --- |
| `PUBLIC_URL` | The application's public HTTPS origin, such as `https://lab.example`. Register exactly `https://lab.example/accounts/staff/callback/` as the redirect URI for this example. |
| `STAFF_OIDC_ISSUER` | The provider's exact issuer URL, including any path and trailing slash. Use the issuer published in the provider's discovery document. |
| `STAFF_OIDC_CLIENT_ID` | The client ID assigned by the provider for this deployment. |
| `STAFF_OIDC_CLIENT_SECRET` | The registered client's secret from the deployment's secret store. |
| `STAFF_OIDC_TRUST_SECOND_FACTOR` | Defaults to `false`. Set `true` only when the laboratory has established that the provider requires its second factor for everyone allowed to use this client. This makes completed provider sign-ins satisfy the application's sign-in second-factor requirement. |

Restart the web service after changing the settings. With a valid configuration, **Staff single
sign-on** appears on the sign-in page. If required settings are missing or invalid, the button is
hidden. If the provider is unavailable, access is denied there, or a user has no eligible link,
the application returns to **Sign in** with a generic message. Users can try again or sign in
locally. **Security settings** shows whether staff single sign-on is off, incompletely set up or
configured, and the second-factor policy. Keep the first administrator's local sign-in and any
local authenticator it requires available for a provider outage. Client portal sign-in stays
local.

The identity provider's administrator supplies the stable subject the provider issues to this
client for the intended staff member. The application's superuser verifies that the subject and
issuer belong to the correct person before linking. Only the exact issuer and subject can match
that link. An email or name match has no effect. Changing the issuer or moving to a provider
client that gives different subjects requires new links. To retire the provider, remove the
links to end the associated OpenBGA Lab Ops sessions, then clear the provider settings. Manage
the identity provider's access and sessions there as well. [Link and remove staff accounts](workflows.md#staff-single-sign-on)

Link changes record their actor, time and reason in account audit history. Successful staff
single sign-ons record what the session proved, including any local authenticator or recovery
code, or that the provider was trusted for the second factor. Keep the callback query string
out of platform and proxy logs. The application keeps provider subjects in the protected link
records and omits them, tokens, provider claims and authorization codes from audit and sign-in
history. Include the link records when backing up PostgreSQL and keep the provider secret with
the other deployment secrets.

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

## Upgrade for record retention review

Take a [database backup](#take-a-backup). Apply migrations with `python manage.py migrate`
before starting the new web revision, then run `python manage.py check_history` to verify the
new history protections. With an administrator account, open **Setup > Record retention**.
Verify that the statement and its recent changes are available and that the review periods
start as **Not set**. Open **Tickets** in the schedule and check what the review list displays
with that account's ordinary record access.

Migration `retention.0001_initial` adds review period and hold history. The upgrade uses existing
records and leaves their history intact. Periods and holds are part of the regular database backup
and restore. Once a period or hold has been recorded, the migration guards against reversal. Use
a forward fix to preserve that history.

## Upgrade for client notices

1. Take a [database backup](#take-a-backup). Stop routing requests to the old web workers,
   drain in-flight writes and pause the scheduled job runner. A worker from the previous
   release can omit the linked notice number when signing a nonconformance closing.
2. Run `python manage.py migrate` and `python manage.py check_history` with the new release.
3. Start web and scheduled workers on the same revision. Check **Client notices** with an
   authorized account and review **Scheduled jobs** after the next run.

Existing nonconformances have no linked notice. Previously signed facts stay unchanged.
Use a forward fix after recording notices or linking them as evidence. Earlier code cannot
include that evidence in a signature or handle the new outbox messages. The migrations guard
against dropping recorded notices, deliveries, follow-ups or current links during reversal.

## Upgrade for laboratory certificates, licences and accreditations

Take a [database backup](#take-a-backup). Drain older web workers and pause the scheduler
before running `python manage.py migrate` and `python manage.py check_history`. Older
versions can edit a listing without a reason. Start the web application and the scheduled
job runner together on the new revision.

Existing entries start as Certificate with their original details and dates. An administrator
can correct the type, assign an owner and attach a document on the selected laboratory's
profile. Review any unassigned expiry dates in **Laboratory setup**. Files are kept in the
database, including earlier copies after changes or removals. Include them when planning
backup capacity. Migration `core.0023` protects the new records during reversal. Once the
new fields or files are in use, use a forward fix.

## Upgrade for external assessments and proficiency testing

Take a [database backup](#take-a-backup), drain web workers and pause scheduled work.
Run `python manage.py migrate` and `python manage.py check_history` before starting the new
workers together. External assessments use the Internal audits switch. Proficiency testing
uses the Nonconformance and corrective action switch. Existing records need no conversion.

Older workers cannot include the new records in history, links and Due. After an assessment
or event is recorded, use a forward fix. The migrations guard against removing that history.

## Upgrade for quality indicators

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Run `python manage.py migrate` and `python manage.py check_history` before starting the
new web and scheduled workers. Quality indicators use the existing Nonconformance and
corrective action switch. Existing records need no backfill. Review the owners' access to
all regions before assigning work. After recording indicators, use a forward fix to keep
their history. The migration guards against reversing it once records exist.

## Upgrade for management reviews

Take a [database backup](#take-a-backup) and drain old workers before running
`python manage.py migrate` and `python manage.py check_history`. Start web and scheduled
workers together on the new release. Management reviews start off on existing installations.
An administrator can enable the module in **Regions and laboratories**. Check access to every region
for reviewers. An assignment gives access to that action alone.

Once there are meetings or follow-up actions, use a forward fix. The migration guards
against dropping these records during reversal.

## Upgrade for personnel records

Take a [database backup](#take-a-backup) and drain old web and scheduled workers.
Apply `python manage.py migrate` and run `python manage.py check_history` before restarting
the workers. Training keeps its existing setting. No supervisor is assigned by the upgrade.
An administrator can name a supervisor on each person's Training page.

Credential files and earlier copies stay in PostgreSQL. Include them in capacity estimates
and limit access to backups. Check assignments before recording credentials or enabling
Due emails. Once personnel records exist the migration refuses reversal.

## Upgrade for assistant ticket actions

Take a [database backup](#take-a-backup), drain the web workers and pause scheduled jobs.
Run `python manage.py migrate` and `python manage.py check_history` before starting the new
release. Migration `assistants.0003_desk_actions` leaves all existing connections read-only.
An administrator can enable individual [assistant actions](assistant-access.md). A person
must approve each action on a new connection.

Keep the action receipts with the ticket history in backups. They store digests for retry
checks. Avoid logging tool arguments or retry keys. The migration refuses reversal while
a policy allows actions, an approval includes one or a receipt exists.

### Opening tickets through an assistant

Apply `assistants.0004_intake_actions` in the same maintenance window. Neither action is
enabled by the upgrade. Existing approvals, including approvals for work on existing tickets,
do not include ticket intake. Before enabling the portal action, check the service menu for
each organization and mark any patient fields. A required patient answer sends the user
back to the portal. The migration refuses reversal while either action is configured or
there is a record of approval or use.

## Upgrade for duplicate tickets

Back up the database and drain older workers before running migrations. The new
`desk.0015_duplicate_tickets` migration keeps current tickets unchanged. After restarting,
run `python manage.py check_history` to verify the database protection for duplicate links.
Once any ticket has been marked as a duplicate, reversing this migration would lose a link
and is blocked. Keep that history when planning a rollback.

## Upgrade for ticket form audiences

Take a [database backup](#take-a-backup), stop web workers and pause scheduled jobs.
Apply `python manage.py migrate` and restart only the new release. Migration
`request_forms.0007_organization_types` leaves every existing offer unchanged. The new
type list starts empty. Check the types recorded on client organizations before selecting
them on a form. A match by type or by name qualifies.

Older workers ignore the type list and can offer a form with only type selections to
every organization. Do not restart them after configuring types. Reversal is blocked
while any form, including an inactive form, still selects a type. For rollback, first
review every affected audience. Preserve any restrictions with explicit names before
clearing types, or restore a backup made before the change.

## Upgrade for supply orders

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Run `python manage.py migrate` with the new release, then run
`python manage.py check_history` before restarting the application and jobs.
`request_forms.0008_catalog_clients` starts catalog organization lists empty.
`desk.0016_fulfilment` adds fulfilment history. Existing item answers and decisions
stay as recorded. An existing ticket with eligible items shows **Requested** until
staff record a fulfilment change.

`desk.0017_fulfilment_lines` adds the supplied quantities for each item. A decision
made before this migration keeps its status. Its supplied totals stay unknown until
staff confirm them. Reversal is blocked after the first line is recorded. Keep older
workers stopped during the upgrade so a status-only update cannot follow a quantity entry.

Older code ignores named catalog audiences and cannot record fulfilment. Use a forward
fix to keep those protections during recovery. Reversing the catalog migration is blocked
while any catalog names an organization. Reversing the fulfilment migration is blocked
once a fulfilment change exists.

## Upgrade for service disruptions

Take a [database backup](#take-a-backup), drain web workers and pause jobs. Apply
`python manage.py migrate` and run `python manage.py check_history` before restarting
them. If disruptions or exercises have been recorded, rollback requires a database restore.

**Service disruptions** starts off. Confirm the laboratory time zone and the every-region
grants of staff supervisors and administrators before enabling the registers. Existing client
notices stay available independently. Linking a notice neither changes it nor sends a message.
The internal link disappears from the staff notice page while the module is off.

## Upgrade for suppliers and agreements

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Apply `python manage.py migrate` and run `python manage.py check_history` before restarting
them. The migration refuses reversal once a supplier or agreement exists. Plan rollback
from backup.

**Suppliers and agreements** starts off. Supervisors and administrators with every region
can manage suppliers. Client agreements use the current organization access of client
managers and the assigned reviewer. Review assignments before enabling Due emails and when
client access changes. Disabling the module keeps its records and removes scheduled reviews
from Due while it is off.

Include all agreement file versions in PostgreSQL backup and capacity planning. The same
access check covers old and current files. Store downloaded copies and exported histories
according to the laboratory's policy.

## Upgrade for the equipment register

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Apply `python manage.py migrate` and run `python manage.py check_history` before restarting
them. Both the equipment and nonconformance applications have migrations. Never mix
workers from different revisions while writing nonconformances or signing their closings.

**Equipment** starts off. Before enabling it, choose custodians and agree which equipment
tags to use. A tag identifies one item across the organization, including after retirement.
The register reserves numbers in the form `EQ-000001`. Only dates entered by the
laboratory appear in Due. A supervisor with access to every region can use Oversight
to catch work that needs a new custodian.

Both Equipment and Nonconformance and corrective action must be on to link the
records. Switching off either module preserves existing links. Plan a restore from
backup for rollback once equipment or links have been recorded.

## Upgrade for client onboarding

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Run `python manage.py migrate` and `python manage.py check_history` before restarting
the workers. The **Checklists** switch keeps its setting. When it is on, staff who
manage client organizations can start onboarding checklists. The upgrade creates no
assignments. The migration refuses reversal once a checklist for a client exists.

A change to a person's client access can leave a step without an eligible assignee.
A client manager can reassign a pending step with a reason. Onboarding reminders go
only to the current assignee while they have access to the organization.

## Upgrade for standing pickups

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Run `python manage.py migrate` and `python manage.py check_history` before restarting
the web service and scheduler from the same release. The upgrade starts with an empty schedule
register. A staff member who manages an active client site can create its first schedule.
Review the ticket category, normal intake rules and team assignments before starting.
Migration `pickups.0001_initial` refuses reversal once a schedule has been recorded.

## Upgrade for recurring checklists

Take a [database backup](#take-a-backup), drain web workers and pause scheduled jobs.
Run `python manage.py migrate` and `python manage.py check_history` before restarting
the workers. **Checklists** starts off. Review the **Checklist run** signing policy
before setting up schedules. If independent review is required, arrange for someone who
can see the run and has entered none of its results, including ones later corrected.

When enabling Checklists, review each first due date. The job creates missed dates
from that day, including dates that passed while the module was off. Retiring a
template stops generation and leaves existing runs available. The migration refuses
reversal once checklist records exist.

## Upgrade for staff declarations

Take a [database backup](#take-a-backup) and drain old web and scheduled workers.
Run `python manage.py migrate` and `python manage.py check_history` before restarting
the workers. **Training records** keeps its setting. The upgrade assigns no declarations
and sends no reminders.

Review named supervisors before assigning declarations. An administrator can review a
disclosure when the person has no named supervisor. Arrange for a second reviewer if
the only administrator needs to disclose an interest. A person cannot review their own
disclosure. Only the assigned person receives Due reminders for a declaration.

Protect backups and exports as personnel records. They can contain the exact signed
wording, disclosures and review notes. The migration refuses reversal once declarations exist.

## Upgrade for change control

Take a [database backup](#take-a-backup) and drain web and scheduled workers. Run
`python manage.py migrate` and `python manage.py check_history` before restarting them.
The upgrade keeps the **Controlled documents** switch as it was. Where it is on,
supervisors and administrators have access to the change register across the deployment.
Existing CAPA actions stay as they are.

Review **Change approval** in the signing policy before the first approval. The named
approver can sign their own proposal unless the laboratory requires an independent reviewer.
Keep the signing keys with the backups as for other signed records. Once change records
exist, the migration refuses reversal.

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

## Outbound webhooks

Take a [database backup](#take-a-backup), drain older web workers and pause the scheduler
before upgrading. Apply migrations, then start web and job workers on the same release.
Once a subscription has been recorded, use a forward fix. The webhook migration refuses
reversal with subscriptions in the database.

The web and job workers need matching `WEBHOOK_DESTINATIONS`. Put `WEBHOOK_SIGNING_KEYS`
only in the scheduler's secret settings. Both settings default to an empty object. Keep the
scheduler's clock synchronized with the receiver's. Review the laboratory's approved
destinations and their exact HTTPS URLs before registering them. The public demonstration
ships with no receivers or webhook scheduler. [Setup and delivery reference](webhooks.md)

| Situation | Operator action |
| --- | --- |
| A receiver has moved | Coordinate the change with the receiver. Update `WEBHOOK_DESTINATIONS` on the web workers and scheduler. Approve the new address on the connected system's **Outbound webhooks** page. Earlier pending events are not transferred. |
| A signing key needs replacing | Provision the new key at the receiver and deploy it in the scheduler's secret settings. Keep the receiver able to verify in-flight requests signed with the previous key until cutover, then retire it. Each later attempt uses the scheduler's current key. |
| A delivery is waiting or has failed | Review the receiver's entry on **Outbound webhooks** and confirm **Send webhooks** is running under **Scheduled jobs**. Verify the key configuration, DNS, TLS certificate and response status. Failed deliveries stay in history after the retry limit. |
| A delivery is marked Not sent | Review the connection, record scope, subscription and configured address. Correct the setup for future events. |
| A backup is being restored or tested | Keep outbound delivery off until the database and receiver history have been reconciled. A restored queue can contain events the receiver has already accepted. Use synthetic records and isolated receivers for restore drills. |

**Send webhooks** considers up to 100 due events per run, in rounds across subscriptions.
It stops starting attempts after 30 seconds. Three consecutive failures for one subscription
leave its remaining events for the next run while the job continues with other subscriptions.
Work held by another transaction can wait for the next run without using an attempt. The job
reports both these busy items and any still-due events.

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
content. The application keeps access records permanently. Accounts and tickets are never
deleted by the application, and a record of an account deleted by other means
stays under its id. If a record cannot be written (the database refuses the insert), the page is
not sent and the request fails with a server error, logged by `lab_ops.request` with its request
ID. Reversing migration 0009 deletes every access record and every change event's request ID.

Ticket list exports and monthly Desk reports exports are recorded in the change history as
`desk.tickets_exported` and `desk.report_exported`. Each event records the staff account,
export type, row count and SHA-256 checksum of the CSV file. Monthly reports also record the
report and calendar month. The event contains no raw filters or exported rows. If the event
cannot be saved, the application withholds the file.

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

## Attachment scanning

File scanning starts off, including on the public demonstration. To turn it on, run a local
ClamAV daemon (`clamd`) and keep its signatures current. Lab Ops streams stored file bytes
through a Unix socket. The scanner needs no database or upload-directory access. Configure
the daemon's `LocalSocket` and give the job runner permission to connect. Set the daemon's
`StreamMaxLength` to accommodate the deployment's largest permitted file and review the
daemon's scan limits. [ClamAV scanning documentation](https://docs.clamav.net/manual/Usage/Scanning.html)

1. Back up the database and apply migrations before starting the web and job processes on the
   new release. Set `ATTACHMENT_SCANNER_SOCKET` to the same absolute local Unix socket path
   in both services' environments. The socket must be reachable in the job runner's filesystem
   namespace, including when it runs in a container.
2. Start both services with the new settings. As soon as scanning is on, new files and previous
   uploads without a result are held. The scheduled job queues previous uploads in batches and
   checks queued files. Plan for downloads to be temporarily unavailable while it catches up.
   Each run registers up to 32 earlier files and starts at most 32 checks, with a 30-second
   limit on starting additional checks.
3. Run [Scheduled jobs](#scheduled-jobs) regularly. To run the scan job once, use
   `python manage.py run_scheduled_jobs --job scan_attachments`. The daemon exchange has
   a 10-second deadline per file. Upload a harmless synthetic text file, confirm it starts
   **Awaiting scan**, then check for **Scanned (clean)** and try downloading as an authorized
   reader. Check **Setup > Scheduled jobs > Scan attachments** for the result of the run.

| What you see | What to check or do |
| --- | --- |
| **Awaiting scan** persists | Check the last job run, the local daemon and its signature updates, the socket configuration and permissions, and the scanner's limits. A timeout, connection failure or incomplete reply leaves the file held. Once the scanner works again, the next run retries. |
| **Quarantined** | The file row shows whether the scanner detected a threat or the file did not match its stored details. Follow the laboratory's incident or data recovery procedure as appropriate. The application's usual withdrawal and correction actions remain available. Obtain a replacement through the approved workflow if needed. There is no manual release. |
| **Not scanned** | Scanning is off and the file has no scan request. Existing permissions and file checks apply. |
| Scanning is turned off | Clear `ATTACHMENT_SCANNER_SOCKET` in both services and restart them. Earlier scan results and queued requests are kept. Quarantined files and files already queued stay held. Files still waiting to be queued return to **Not scanned**. Re-enabling scanning resumes the queue and brings untracked uploads into scope. |
| A database is restored | Start the web and runner with matching scanner settings. Confirm the scanner is reachable, open a known synthetic record and check the next scan job. File data and recorded results are included in the database backup. |

**Security settings** shows whether attachment scanning is configured. This status reflects the
setting. **Scheduled jobs** shows the actual outcome. Administrators with **Every region**
can see how many files the last run cleared or quarantined and how many queued requests remain
when the run succeeds. A scanner error marks the job failed even if some checks completed. Completed
checks stay in audit history. Job output and scan events carry no filenames, file contents,
socket paths or scanner messages. Use a forward fix when recovering an upgrade. The migration
cannot be reversed once a file has been queued.
Treat retained quarantined files and backups under the laboratory's storage and incident policies.

## HTTPS policy

With `DEBUG=false`, HTTP redirects to HTTPS and cookies are secure. The default
`SECURE_HSTS_SECONDS` is one hour. Increase it once every applicable host works over HTTPS.
Enable `SECURE_HSTS_INCLUDE_SUBDOMAINS` only if all subdomains support HTTPS.

## Email

Production mail is disabled until configured. Set the SMTP values in [.env.example](../.env.example)
and verify delivery with a test account. Store credentials in the host's secret settings.
Set `PUBLIC_URL` to the external HTTPS origin so sign-in links reach the correct deployment.

Standard ticket notices include the number, a fixed event description, the laboratory name and a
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

### Client notice email

Client notice email uses the same outbox and `PUBLIC_URL`. It tells a recipient a notice is
available and links to the authenticated portal notices list. The title, text and audience
details stay in the application. Before each attempt, the application checks that the notice is
in effect and the account can still read it. The Scheduled jobs page shows **Client notice
available** for failures and retries only to administrators with unrestricted region access.
It keeps the specific notice and recipient private on that page.

### Ticket email

Ticket email starts off and is unavailable on the public demonstration. The laboratory supplies
the mail infrastructure and chooses which messages can use email and which belong in the portal.
Review transport, provider and recipient mailbox handling, and database and backup protection
before enabling the channel. For US deployments subject to HIPAA, transmission security and its
addressable integrity and encryption specifications are in 45 CFR §164.312(e), checked in the
eCFR on 2026-12-12 UTC. The laboratory determines what applies to its deployment and which
safeguards to use. [US eCFR, 45 CFR §164.312(e)](https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-C/part-164/subpart-C/section-164.312#p-164.312(e))

Choose one incoming route. Set `TICKET_MAIL_ADDRESS=desk@tickets.example.org` for either
route. Use an ASCII base address without a plus sign in the part before `@`. Use the same
application release, database, Django `SECRET_KEY` and incoming route settings on the web
and scheduled jobs services. Apply migrations before enabling the route.
Lab Ops sends replies through its usual Django SMTP backend. Configure an authorized
`DEFAULT_FROM_EMAIL` and the outgoing SMTP settings separately.

#### Mailbox polling

1. Provision one dedicated mailbox. Deliver messages to the base address and to the
   generated `reply+…@tickets.example.org` addresses at that mailbox. Keep the original
   address in the visible `To` header. POP3 routing requires one `From`, one `To` and a
   `Message-ID`. Keep general correspondence in separate mailboxes. The poller reads
   the mailbox exposed over POP3, with no folder or shared mailbox selection.
2. Enable POP3 with implicit TLS on the mail server, stable message identifiers
   (`UIDL`) and message sizes (`LIST`). Set the hostname to match the server's
   certificate. The job verifies the certificate before authenticating.
   [RFC 8314, section 3.1](https://www.rfc-editor.org/rfc/rfc8314.html#section-3.1),
   [RFC 1939, command summary](https://www.rfc-editor.org/rfc/rfc1939.html#section-9).
3. Supply the settings below and leave `SENDGRID_PARSE_PUBLIC_KEY` unset. Configuring
   both routes makes incoming mail unavailable. Keep the password in deployment secrets.
4. Start the [scheduler](#scheduled-jobs) and follow [activation and verification](#activation-and-verification).

| Setting | Value |
| --- | --- |
| `TICKET_MAIL_POP3_HOST` | POP3 server hostname. |
| `TICKET_MAIL_POP3_PORT` | Implicit TLS port, 995 by default. |
| `TICKET_MAIL_POP3_USERNAME` | Dedicated mailbox login. Use visible ASCII characters without spaces. |
| `TICKET_MAIL_POP3_PASSWORD` | Password for that login. Use printable ASCII characters. |
| `TICKET_MAIL_POP3_CA_FILE` | Optional path to a private CA certificate bundle. Configure a path the scheduled jobs service can read. When set, the bundle supplies the trust roots. |

The job processes up to ten previously unseen messages per run, including mail already
present when polling first starts. Check the mailbox before enabling or re-enabling intake.
The job leaves mail on the server and refuses a mailbox listing above 10,000 items. Set
server-side retention to leave enough time for polling to catch up and to keep the mailbox
below that limit. Mail that exceeds the inbound size limit appears in **Held email** for
dismissal, without a preview. A local Mailpit instance can exercise the route with TLS,
authentication and synthetic messages. Mailpit exposes only its latest 100 messages over POP3.
[Mailpit POP3 setup](https://mailpit.axllent.org/docs/configuration/pop3/).

#### Signed SendGrid webhook

1. Use a dedicated, authenticated receiving hostname such as `tickets.example.org`. Publish
   an MX record for that hostname with priority 10 and target `mx.sendgrid.net`. Inbound Parse
   receives mail for every address on that hostname. Use a separate sending domain. If
   using SendGrid as the SMTP relay, use its SMTP integration.
   [Twilio Inbound Parse setup](https://www.twilio.com/docs/sendgrid/for-developers/parsing-email/setting-up-the-inbound-parse-webhook),
   [Twilio SMTP integration](https://www.twilio.com/docs/sendgrid/for-developers/sending-email/integrating-with-the-smtp-api).
2. In SendGrid Inbound Parse, use the dedicated hostname and the exact HTTPS endpoint
   `https://lab-ops.example.org/api/v1/mail/receive/`, including the trailing slash. Use the
   default parsed multipart format and leave **Send Raw** off. Create a webhook security
   policy with signature verification enabled and attach it to the Parse setting. The
   reverse proxy must preserve the body and signature headers and report HTTPS correctly
   to Django. [Twilio signed Inbound Parse guide](https://www.twilio.com/docs/sendgrid/for-developers/parsing-email/securing-your-parse-webhooks).
3. Set `SENDGRID_PARSE_PUBLIC_KEY` to the signing policy's base64-encoded DER public key.
   Leave the POP3 settings unset. Keep service clocks synchronized. Lab Ops accepts a webhook
   timestamp within 300 seconds of server time and verifies the signature before reading
   the multipart fields. The request size limit above applies to the entire payload.

#### Activation and verification

1. Sign in as an administrator with access to every region. In **Setup → Ticket email**,
   check **Incoming mail** and choose **Edit ticket email**. Select **Enable ticket email**
   and choose an active, unrestricted client category in an active group, with no ticket
   form, as the **New ticket category**. Privacy categories and groups are ineligible.
2. Leave **Categories that can email reply text** empty for sign-in notices only. Add
   categories only under the laboratory's email policy and save with a reason. Automatic
   patient-information checks cover patient-marked fields and person-level links only.
   Follow the laboratory's policy for what to write in a reply.
3. Send a synthetic plain-text message to the base address from a test contact. If polling,
   check **Setup → Scheduled jobs**, then open **Service desk → Held email** as a supervisor
   with **Can view patient information** and access to every region. Independently verify
   the sender and message before release. Check the new ticket's organization and site.
4. Post a staff reply, then reply to its email from the same contact. Review and release the
   polled reply after independent verification. Check that it lands in the same ticket.
   Check **Held email** with a sender-verification hold and a message with no usable text,
   then check **Scheduled jobs** for waiting or failed deliveries before publishing the
   address for clients.

Changing the incoming route to or from polling, or changing the mailbox host, port, login
or address, pauses the channel and shows **Incoming mail changed**. Review the route and
its pending mail, then confirm the settings in **Edit ticket email** with a reason. Rotating
the POP3 password or CA certificate alone keeps the route approval. After changing mailbox settings, test both
a new message and a reply.

After a download breaks the connection, the next poll starts after that message and
wraps around to retry it. A run that reaches its time or batch limit also resumes after
the last attempt. If the server has removed that message, the poll starts at the beginning.
Only a committed receipt marks mail as processed. Check **Held email** even if a later
download in the same run failed. If listing the mailbox takes the entire 20-second budget
with unseen mail still waiting, **Scheduled jobs** shows a failure. Check the server
response time and mailbox size before retrying.

Migration `ticket_mail.0002_mailboxitem` adds the poller's recorded mail history and
mailbox approval. Once a poll or approval is recorded, use a forward fix for upgrades or
recovery to preserve these records. Apply `ticket_mail.0003_pollingposition` before
restarting the scheduler. It stores a position for each mailbox separately from the
receipt history. Reversing that migration loses the position alone.

#### Review and recovery

| Symptom | What to check or do |
| --- | --- |
| A polled message does not appear | On **Scheduled jobs**, check **Poll ticket mailbox**. Run `python manage.py run_scheduled_jobs --job poll_ticket_mail` to check now. If it fails, check the route settings, TLS trust and hostname, authentication, mailbox size, and `UIDL` and `LIST` support. If it succeeds, check **Held email** and whether the server still exposes the message. Already recorded mail is skipped and remaining unseen messages wait for the next run. If duplicate identifiers are reported as ambiguous, check the mail server before relying on that message. |
| A SendGrid ticket or reply does not appear | Confirm the provider's webhook status and check **Held email**. A `204` means the POST was handled and can represent a ticket write, a hold, an ignored automatic message or a duplicate. A `404` can mean the channel is disabled or unavailable. A `401` means the signature check failed. Verify the Parse policy, public key, unmodified request bytes and server time. A `413` means the payload exceeded the request limit. A `503` means the attempt could not finish and can be retried. Use the exact URL. SendGrid retries 5xx responses and discards undeliverable messages after three days. [Twilio Inbound Parse delivery behavior](https://www.twilio.com/docs/sendgrid/for-developers/parsing-email/inbound-email). |
| The message is held for sender verification | Confirm the sender and message through an independent, approved method using existing contact information. Every eligible polled message needs this check. Only a message with one matching active contact, readable plain text, available files and its original destination still available can be released. Review shows each retained file's scan status. A pending scan can finish on a later run. A quarantined file blocks release and you can dismiss the message. Opening a message is recorded. Choose **Release held email** or **Dismiss held email** and give a reason. Release checks the contact, site, ticket or category and files again. Neither decision emails the sender. |
| The message is unreadable or the reply cannot be matched | Unusable plain text, an oversized message, unsafe files and unknown or conflicting reply references can prevent delivery. There is no HTML fallback. Held files cannot be opened or downloaded from the review page. Unreleasable messages can only be dismissed. Ask the contact through an approved channel to use valid plain text with a new Message-ID, reply to a current notice or use the portal. Never treat a failed reply as a fresh request unless the client is starting separate work. |
| The staff reply was not delivered | Verify the SMTP configuration and check the notice status in **Scheduled jobs**. The matching portal notice waits while the contact send is pending. If the contact send fails or no longer applies, an eligible portal account can still receive its ordinary notice. A sent status means SMTP accepted the message. Its final delivery depends on the mail systems. SMTP can accept a message before Lab Ops records the outcome, so a retry can deliver a second copy. |
| The route needs to be stopped | Clear **Enable ticket email** in **Ticket email** and save with a reason. The application stops intake, held review and contact dispatch while disabled. Held data and earlier decisions remain in the database. Reconcile expected messages through the laboratory's approved channel. Check the provider, mailbox backlog and pending outbox before enabling the route again. |
| The database or secret key changed | Compare the restored database's receipt and outbox history with confirmed messages before allowing traffic. Restoring an older database can lose the receipts and polling history used to recognize mail already processed. Rotating Django's `SECRET_KEY` invalidates earlier signed reply addresses and keyed matches for earlier deliveries. Use the portal or send a new eligible staff reply to start a usable email thread. |

Lab Ops stores accepted mail text in the ticket conversation and inspected files as ticket
attachments. Held messages can retain sender, subject, plain text and, for messages eligible
for release, inspected files in PostgreSQL. A review decision leaves the stored material in
place. Treat the database and backups accordingly. The outbound message exists in the receiving
mail systems and can be forwarded or retained there. The SMTP console backend prints the whole
message, including the address, reply address and any enabled reply text. Use synthetic data
with that backend. Keep credentials, webhook bodies, raw mailbox identifiers, mail
addresses, reply headers and message content out of provider diagnostics, error reports
and operational logs.

## Scheduled jobs

Run `python manage.py run_scheduled_jobs` every five minutes from the host's scheduler, with the
same image, shared settings and database as the web service. One run retries waiting notices, sends
service target notices, checks timed ticket rules (`ticket_rule_timers`) and approval deadlines
(`approval_reminders`), generates dated checklist runs (`generate_checklists`),
prepares dated work notices (`due_reminders`), closes resolved tickets
after the period an administrator sets, counts active trend rules when the nonconformance
module is on, sends and retries registered webhooks (`send_webhooks`),
[polls the ticket mailbox](#mailbox-polling) (`poll_ticket_mail`) when enabled, removes typing kept
across a sign-out after 24 hours, [scans attachments](#attachment-scanning)
(`scan_attachments`) when configured, checks stored signatures,
and verifies and extends the chain of audit seals.
`due_reminders`, `count_trends`, `standing_pickups` and `queue_client_notices` run before
`send_notices` so their emails can go out in the same run. **Queue client notices** prepares
email for client notices that have come into effect, processing up to 500 recipients per
scheduled run. A notice can start sending when posted if it is already in effect. Future-dated notice email and retries
need the scheduler. Portal availability follows effective dates regardless of the scheduler.
Without the scheduler, other changes can still trigger an initial send, and a trend rule is
counted on save. Webhooks wait for the scheduler for their first attempt and all retries.
Approval requests remain open when a target passes. A delayed run sends the latest due
reminder and records any outstanding supervisor escalation. The scheduler never decides a step.
Typing expires after 24 hours and stays in the database until a job removes it.

The checklist job runs before Due reminders. It uses the laboratory day and creates up
to 100 runs per invocation, at most ten per template. Busy templates and remaining
dates wait for the next invocation. To catch up after a long pause, run
`python manage.py run_scheduled_jobs --job generate_checklists`. Check **Scheduled jobs**
for the count created and any busy schedules. A new run first appears in Due when
the job creates it.

**Standing pickups** runs before **Send email notices**. It opens tickets on each schedule's local
service dates, up to 100 tickets per invocation and seven dates per schedule. After a pause,
the job catches up on eligible dates, earliest first for each schedule. Busy records and
remaining dates wait for the next run. A site, client, category or team that prevents intake
can leave work outstanding. Fix the intake problem to resume from the outstanding dates,
or stop the schedule to end generation. A stopped schedule's existing tickets still have
their pickup windows checked.

Run `python manage.py run_scheduled_jobs --job standing_pickups` to check now. On **Scheduled
jobs**, check **Last run did** for tickets opened, windows missed, unavailable schedules,
notices recorded and work left for the next run. A pickup ticket records its number of notices
even when that number is zero. The outbox can attempt delivery as soon as the miss is recorded.
**Send email notices** handles waiting notices. Both paths check that the pickup still needs
attention and its recipients still qualify. When email is off, recorded notices are marked as
not sent and cannot be sent later.

Due reminders start off. An administrator with access to every region enters both intervals
under **Due > Reminders**. The job prepares personal reminders and one notice per overdue item
and deadline for an eligible supervisor. After missed runs, it considers the latest applicable
interval. The email outbox rechecks current access, dates and notice preferences before sending.
Dated work and scheduled access reviews are visible in the application independently of mail
or the scheduler. Both access review schedules start off and are set by an authorized reviewer.

- Overlap is safe: a run that starts while another holds the lock prints that nothing was done and
  exits normally.
- If a job fails or reports unreadable counts, the command runs the remaining jobs and then
  exits with an error status so the scheduler can alert. The `lab_ops.jobs` logger records
  counts for successful jobs and the error class and frames for failures.
- The Scheduled jobs page (Setup) shows each job's last run and warns when no run started in the
  last 30 minutes. With region access on, job results that cover tickets across the organization
  require **Every region**. When either team or region access is on, ticket notices follow
  the administrator's ordinary ticket access.
- Use `--job <name>` to run one job by hand, for example `--job send_notices`.

On Render, a cron job with the web service's image works: schedule `*/5 * * * *`, command
`python manage.py run_scheduled_jobs`, and the web service's `DATABASE_URL`, `SECRET_KEY`,
`TIME_ZONE` and mail settings. It is a separate paid service that `render.yaml` does not create.
Deploy it from the same release as the web service. When using [outbound webhooks](#outbound-webhooks),
include the receiver configuration on both services and the signing keys on the scheduler.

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

## Verify audit seals

Apply the audit seals migration (`core.0021`) before starting the updated job runner. Once a
seal exists, the migration refuses reversal to preserve evidence.

On each run, **Seal audit records** verifies the entire stored chain. After a successful
check it adds seals for pending change events, sensitive access records, sign-in events and
sign-offs. The first successful run includes existing history. New records remain pending
until the job seals them. A failed verification makes the scheduler command exit with an
error.

| Command | Result |
| --- | --- |
| `python manage.py run_scheduled_jobs --job seal_audit_records` | Runs the job immediately with the application's database and settings. |
| `python manage.py check_audit_seals` | Checks the stored chain without writing to the database. Reports checked seals, covered records and records awaiting a seal. |
| `python manage.py check_audit_seals --checkpoint PATH` | Also checks that an independently retained signed seal is present and matches. That checkpoint can come from an earlier point in the same chain. |
| `python manage.py check_audit_seals --write-checkpoint PATH` | After verification, writes a signed checkpoint for the latest seal. Use a new path. A checkpoint requires at least one seal. Both options can be used together. |

If the job fails, run the read-only command with the newest checkpoint expected to be present.
Preserve the database and checkpoint and compare them with a protected backup before taking
recovery action. A pending count shows records still waiting for a seal. The command exits
nonzero on a failed check or when it cannot read or write the requested file.

Keep dated checkpoints in protected storage outside the database and restrict who can replace
them. A checkpoint contains the seal's number, time, record count and hashes and is signed
with the deployment's `SECRET_KEY`. Keep the signing key separately protected and available
for verification. The chain shows changes to sealed records and missing links. An independent
checkpoint anchors the chain through its seal and helps detect replacement or removal
through that point, including a restore from before the checkpoint.

For a backup with a matching checkpoint, pause writes and the regular schedule. Run just the
sealing job and confirm it finished with no pending records, then save the checkpoint and
take the dump. Record which checkpoint belongs to each backup so the restore drill uses a
checkpoint the restored chain should contain.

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

## Published images

Each stable release tag `vMAJOR.MINOR.PATCH` publishes a `linux/amd64` image built from the
Dockerfile to `ghcr.io/openbga/lab-ops`. A maintainer can also publish from `main` or a release
tag with **Actions → image → Run workflow**. The run's summary gives the image's
`ghcr.io/openbga/lab-ops@sha256:…` reference and the 40-character source commit. The image's
`org.opencontainers.image.revision` label records the same commit.

Deploy by that digest, not by a tag: a later run can move the `sha-<commit>` and release tags.
Before publishing, the run starts the image against a disposable database. It runs migrations
and creates the laboratory, then checks `/ready/` and runs the scheduled jobs once.

The image runs the web server on `$PORT` (8000 if unset). Run `python manage.py migrate
--noinput` before each deployment and `python manage.py run_scheduled_jobs` from the same image
as described in [Scheduled jobs](#scheduled-jobs). Give the scheduler `PUBLIC_URL`, since it
has no request to take the address from. If you set `DATA_ENCRYPTION_KEYS`, give the web
service and the scheduler the same value. The published image is built separately from the
release's attached SBOM, so its operating-system packages can be newer.

The first publish creates a private package. The workflow stays signed in to read the image
by digest and check its platform, source repository and commit before reporting the digest.
A repository owner makes it public once, under
**Packages → lab-ops → Package settings → Change visibility**. Hosts pull without credentials
afterwards. The organization must allow public packages.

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

Add `--show-suppressed` to the Grype command to include findings covered by the
[project's exceptions](../.grype.yaml) in the table. Check each reason against any changes
you made to the application.

The project's checks cover its source and image, not your host, configuration or network.

## Public demonstration

Use a dedicated deployment with synthetic data. To display shared sign-in credentials,
run `seed_demo --announce-accounts` with a public `DEMO_PASSWORD` and a different,
private `DEMO_ADMIN_PASSWORD`. The seed checks that announced accounts have the expected
permissions, organization, site access and approval authority. On a fresh demonstration,
`demo_client` can decide eligible clinic tickets and has a pending decision on the portal
home page. Self-approval starts off. Running the seed again preserves existing portal grants.

The same option posts a second announcement, **Free hosting for small labs**, with BGASoft's
registration link, on the sign-in page and the staff dashboard. **Demo accounts** stays first on
the sign-in page. The seed posts each of the two once, by title, and leaves one that exists, even
if it was changed or withdrawn. The account list ends with `DEMO_RESET_NOTE` when it is set,
otherwise with a sentence saying the demonstration can be reset at any time. Without
`--announce-accounts`, neither is posted.

Publishing credentials requires a demonstration
initialized from an empty database, with team and regional ticket access off and no regional
grants on the shared accounts.

For a scheduled reset, set `ALLOW_DEMO_RESET=true` **only on the demonstration reset job**.
The reset erases application records, including sessions, sign-in history, audit history and access records, and reseeds in
one transaction. It requires an empty or sealed demonstration database and matching
migrations. A laboratory initialized with `setup_lab` is ineligible.

A fresh demo and each reset turn on Training records and create two synthetic training sessions.
The demo service desk agent also has a Dispatch desk assessment with a six-month repeat interval
and a current Dispatch handoff authorization. The example supervisor manages the technical
staff member's dispatch certificate, which expires in 25 days. Under **Change control**
the supervisor can review a draft callback schedule and an approved planned deviation for
temporary cover. Under **Staff declarations**, the technical staff member has a dispatch
statement to sign and the supervisor can review a disclosed outside commitment.
A fresh demo enables **Equipment** with a dispatch office scale assigned to the
technical staff member. It has a maintenance event and two example due dates.
A fresh demo also turns on **Checklists**. The technical staff member has a dispatch
desk run with one failed item to follow up. The account manager has started an
onboarding checklist for Example Family Clinic with two steps for the supervisor.
Rerunning `seed_demo` on an existing demo
preserves the laboratory's Training records and Checklists settings.

`render.demo.yaml` defines an optional paid cron job for an existing demonstration web
service and database. The job shares their source revision, database connection and signing
key. Set both demo passwords when configuring it. Its default schedule is 08:00 UTC daily.
Change the schedule and the public reset notice together. A regular deployment uses
`render.yaml`; its deploy button creates no reset job.

The public synthetic demo follows `develop` on both services. The Blueprints default to
`main` with automatic deployment off. For a preview, select `develop` on both demo services.
Verify the live commit on each service before checking the desk and portal.

Deploy each revision to the web service and reset job together. If using automatic deploys,
point both services at the same branch and enable deployment after CI passes. A web deploy
applies migrations. Seed changes take effect on the next demonstration reset. A fresh
demonstration includes Privacy records with example periods, methods and records. On a
laboratory deployment, enter your own periods and methods in Privacy settings.
