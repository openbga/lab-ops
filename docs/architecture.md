# OpenBGA Lab Ops architecture

Each deployment serves one organization and its clients. The organization can operate several
performing laboratories from one Django staff workspace, client portal and PostgreSQL database. The
browser uses ordinary URLs and forms, with HTMX for partial updates. The application assumes
online access. Python dependencies are pinned in [uv.lock](../uv.lock) and browser assets are
served locally. [Browser dependency versions and licenses](../static/vendor/README.md)

## Application boundaries

| Package | Responsibility |
| --- | --- |
| `config` | Runtime settings, URL configuration and logging |
| `accounts` | User identities, roles, capabilities, authentication, sessions and their limits, and initial setup |
| `core` | Deployment identity and retention statement, laboratory profile services, security settings facts and session limits, optional module switches, audit events, sign-offs, navigation, preferences, page help, announcements, What's new, shared controls and demonstration commands |
| `clients` | Organization directory, sites, contacts and portal access grants |
| `locations` and `region_access` | Country-to-region mapping, performing laboratories, local time zones and optional regional staff grants and scope |
| `teams` and `taxonomy` | Team membership, team access policy, ticket categories, priorities and laboratory presets |
| `desk` | Ticket lifecycle, conversation, assignment, complaint records, saved views, search, notices and emergency access |
| `routing` | The ticket rule engine, placement and ordinary rule publication, typed inputs, event processing, timers and run history |
| `decision_tables` | Versioned CSV lookups, overlap checks and indexed matching |
| `service_levels` and `links` | Business calendars and ticket clocks, and references to records in external systems |
| `request_forms` | Form definitions, offerings, catalogs and captured values |
| `attachments` | Upload inspection, scan requests and results, file metadata, bytes, withdrawal and authorized downloads, and the download answer every file download in the application uses |
| `dataimport` | CSV previews and transactional updates for the client directory |
| `jobs` | The notification outbox, the scheduled jobs command, its settings and the account the jobs act as |
| `webhooks` | Outbound subscriptions, queued record events and their delivery attempts |
| `due` | Staff views of dated work, the laboratory reminder intervals and reminder history |
| `ticket_mail` | Optional ticket mailbox policy, signed webhook or scheduled mailbox intake, threading, held email review and contact delivery through the existing outbox |
| `nonconformance` | The optional nonconformance and corrective action module: records, actions, linked tickets, linked records in other systems, links between records, files and monthly counts; CAPAs with their linked nonconformances, plans, action verifications, action evidence, requests for more time and approved plan revisions, the laboratory's CAPA lists, and each nonconformance's CAPA decision; trend rules, the trends they reach with the records each counted, and each trend's CAPA decision; the recurrence watch each CAPA closing starts, the nonconformances it marks as possible recurrences and the decision on each |
| `documents` | Optional controlled documents with version files, signed approvals, effective and retirement dates, downloads, reading assignments and signed acknowledgements. Includes the Change control register for proposals, planned deviations, signed approval and closure evidence. |
| `training` | Optional staff training, competency assessments, task authorizations and private personnel credentials and position descriptions |
| `labeval` | Optional software register, evaluation plans, evidence, releases and signed reviews. |
| `internal_audits` | The optional internal audits module: audits with their auditors and statements, checklists, what was examined and its files, findings and the nonconformances or CAPAs linked to each finding, the report signed by the lead auditor and its acknowledgement by the manager, the laboratory's finding classes, the audit programme with its items, approved revisions and coverage, and the audit summary for management review |
| `management_reviews` | Optional meeting minutes, decisions, assigned follow-up and live counts across enabled modules |
| `checklists` | Optional recurring checklist schedules, dated runs, result history, sign-offs and linked follow-up, plus client onboarding runs with dated step assignments and attributed results |
| `equipment` | Optional equipment register, calibration and maintenance events and current due dates, attributed history and nonconformance links |
| `continuity` | Optional service disruption and continuity exercise registers, attributed history and references to posted client notices |
| `agreements` | Optional supplier register, supplier and client agreements, versioned files and assigned client agreement reviews |
| `audit_review` | The audit review workspace over the change history, access records and sign-in history, its counts by person, its exports and the record of its own use, and the signed review records with their notes and the review interval; the Access review section (`access_review` URLs at `/access-review/`): the access report, the unused accounts with their period, the signed access reviews and their schedules, and the uses of emergency access with their reviews |
| `retention` | Optional review periods by record class, the scoped review list and permanent history of holds on individual records |

Views and forms handle HTTP input, display and validation. Domain services use the Django ORM,
database constraints and explicit transactions. An action that affects multiple records checks
its authorization and the current state, makes the changes and records their audit events in
the same transaction. Row locks and expected revisions protect decisions against concurrent
changes. A form posted with an earlier revision of its record is shown again, to anyone who may
still read the record, with what was typed and the reason it cannot be saved: nothing is written.
A ticket's page, on the desk and in the portal, is read and drawn in one snapshot of the database
(`core.concurrency.one_reading`), the signed-in account and its access included, so the revision
its forms carry is the one of the ticket as it shows it: details, conversation, status and links.
The reply and entry posts run outside any request transaction (their services open their own),
so the page drawn again after a refusal has a snapshot of its own too. What drawing writes (the
What's new mark, only while the account has none) is saved after the snapshot
(`core.concurrency.after_reading`).
After its last lock a change reads the acting account and its scope again before it writes. The
deployment's `TIME_ZONE` defines organization-wide dates and form input unless a form specifies
another zone. Setup records this zone on the deployment's `core.Lab` row. With more than one
performing laboratory, `locations.timezones.reader_zone` resolves display once per request. Staff can choose
a named zone or follow the common effective zone of their active teams. Portal accounts and
staff whose teams have no common zone use `TIME_ZONE`. Display formatting is independent of
deadline and form calculations. `desk.local_days` computes per-ticket age and auto-close
eligibility in the ticket's performing laboratory zone when a second laboratory exists.

## Laboratory profiles

`locations.PerformingLaboratory` holds each laboratory's identity, address, time zone, routing
settings and public contact details and logo. Its security contact, privacy contact, director and
certificates are related rows. Each contact kind is unique within a laboratory. The singleton
`core.Lab` holds the installation name, retention statement and recorded deployment time zone.
Older profile fields on that row are retained for upgrades.

Staff open the selected profile from the **Regions and laboratories** directory. The directory's
region setup, coverage, active teams, module switches and recent setup changes are limited to
administrators. The profile services hold the acting administrator and the selected laboratory,
check the submitted state and write the change and audit event together. Each profile's history
uses the laboratory on the audit event, so the history still includes removed certificates.
Earlier shared profile events are read under the original laboratory. Deployment-wide module
events appear on the directory page and location edits appear in its setup history.

The original performing laboratory (`locations.models.INITIAL_LABORATORY_ID`) supplies the
portal home's contact details and logo, both contacts on **Security settings**, the security
contact for account security notices, and the director reference for organization-wide controlled
documents. Documents with a recorded laboratory use that laboratory's director. Staff bookmarks
to `/lab/profile/` redirect to this laboratory's profile. The logo image route lets staff
read stored images for history, and allows portal accounts to fetch the original laboratory's
current logo. [Deployment upgrade](operations.md#upgrade-for-laboratory-profiles)

## Record retention review

The existing `core.Lab` statement describes the laboratory's policy. The `retention` application
keeps the deployment-wide review periods and per-record holds in PostgreSQL as append-only
history. Holds use the source and a stable record ID so a change in date or reference does not
move a hold onto another record. The review list reads the source records in place and works out
period end dates against the deployment calendar. Its users must be active human administrators.
Only administrators with access to every region can change a period.

The retention catalog uses each source's ordinary authorization rules for the review list and
for direct access to a hold or its history. Staff who lose access to a source record also lose
access to its hold history. Changes check the current actor and record scope and the submitted
revision before appending history and writing an audit event in the same transaction. The general
change event is limited to audit reviewers with administrative access to every region.
Detailed reasons and the held record's identity
are available through the authorized retention workflow. The list and its actions leave the
source records intact. [Deployment upgrade](operations.md#upgrade-for-record-retention-review)

## Performing laboratories on quality records

Each nonconformance, CAPA, internal audit, audit programme item, external assessment, controlled
document, equipment record and recurring checklist template can reference one performing laboratory. A null reference represents
**Whole organization**. It is the default for existing records and for creates that supply no
location. The migrations add
the reference without backfilling earlier records or changing their signed facts. An inactive
laboratory can be retained on an existing record and remains selectable in list filters.

Laboratory filters and summaries apply to the existing authorized querysets. A quality record's
laboratory cannot confer access to a linked ticket. Programme lists match current items, while
audit findings use their parent audit's laboratory. New signatures that include the performing
laboratory identify it by its stable ID and keep the label shown to the signer where it is part
of the signed display. Historical signatures are checked against their original facts.

The shared field and filter rules live in [locations/quality.py](../locations/quality.py).
Services check the chosen laboratory inside the record transaction, with the revision and the
existing access checks. Document assignment eligibility follows current team membership and a
team's current laboratory. Assignment and scope changes serialize on the document so one cannot
invalidate the other between validation and commit.

## Authorization

Role and capability checks live in [accounts/roles.py](../accounts/roles.py). An admin role
includes the operational roles. A person or group needs an explicit grant for patient
information; emergency access (below) gives what it gives on one ticket, for a fixed time, to an
account holding another explicit grant, `use_emergency_access`. Separate grants, one for each
type of controlled document (`approve_procedures`, `approve_policies`, `approve_forms`,
`approve_external_documents`, `approve_client_instructions`), let an account with a laboratory
role approve versions of that type. A superuser can administer accounts. Portal accounts have a client organization
and cannot hold staff roles or capabilities.

A capability given directly (`accounts.models.CapabilityEnd`) and a portal access
(`PortalAccess.ends_at`) may end ([accounts/grant_ends.py](../accounts/grant_ends.py)). The form
takes a last day; the end stored is the start of the next day in `TIME_ZONE` as set when the day
is saved, so a later zone change does not move it. Each form sends back, hidden, the day it
showed: a day sent back unchanged keeps the stored end (`grant_ends.chosen_end`), so a save made
after a zone change does not move an end nobody edited, and only an end of access granted for the
account's current organization is kept; any other day is a new choice (today or later, within 100
years). There is one clock: every check compares the
end with `transaction_timestamp()`, the database's time at the start of the checking transaction,
in the statement that reads the grant, so every process agrees and every check within one change
or one page reading gives the same answer. The choke points are `accounts.roles.direct_grants`
(every check of whether an account holds a capability directly: `has_capability`, the staff menu's
`roles_and_capabilities`, the Security settings holder counts, the access report's capability
filter, the access review's choice of staff accounts and whether a removal is still held) and
`clients.portal.current_access` (every portal scope reading); the second-factor rule's SQL repeats
the same condition. Pages that list stored grants, ended ones included, read each grant with its
end and whether it has ended (the access report's rows and the access review's list of grants in
one statement, `audit_review.access_report.direct_with_ends`; the admin account list from two
prefetches) and leave out or mark the ended ones. An ended grant stays stored, giving nothing; removing a direct
grant deletes its end and a grant given anew starts without one (an `m2m_changed` receiver).
Saving a `CapabilityEnd` takes the account's access gate exclusively (a `pre_save` receiver, like
a removal); a portal access's end is changed only by the Set access form and the portal access
services, which take the gate and advance the access's revision. The move trigger of
`clients.0007`, replaced in `clients.0008`, empties the end with the rest of the access and
advances the revision; the gate is the moving caller's (an attributed move takes it). A page that
sent back no shown day is read as showing the day of the end the save holds, after the gate. Drawn
again after a refusal, the account page carries the day of the end the refused save held under
the gate, or, when it held none, says again that none was sent; Set access carries the day it
read, which the access's revision checks.
Known limits: a change that checked the grant before the end and commits after it is a holder's
change, since nothing waits for an end; other code that saves a `PortalAccess` (its end or its
scope) neither takes the gate nor advances the revision, as before this change; paths that bypass
`save()` (`QuerySet.update`, raw SQL) take no gate; and a form cannot tell an altered (or emptied)
shown day: a day sent equal to it keeps the stored end, and any other day is a new choice, checked
as one, so after a zone change an unedited day sent with an emptied shown day is stored again in
the new zone.

Use the same scoped query in lists, pages, lookups, counts and actions. Staff ticket
queries start with `staff_requests`. A ticket's own page and what it shows (its files, form
details, links and the reveals of its patient information) start from `openable_requests`, which
includes temporary reads allowed by emergency access or active work assignments. Lists,
search, counts, timelines, notices and changes use the ordinary scope of `staff_requests`.
For a single ticket, `staff_readers` applies that scope to human staff accounts. Portal reads
use `portal_requests` to find tickets for an account and `portal_audience` to find accounts
for a ticket. Both check organization, site grants, the originating account and the ticket's
restriction. Ticket reply and status emails go to the portal raiser and eligible accounts
linked to the ticket's contact. Client-visible conversation is defined in `desk/visibility.py`.
A file download must also pass the visibility rules for the entry and file.

### Team scope

`teams.access` owns the optional policy and its audit event. The update checks the revision
under the same exclusive advisory lock as region policy changes. Staff changes that honor access
scope hold that policy gate while they save. A missing policy is Off.

`desk.selectors.staff_requests` intersects team and location scope. Supervisors and
administrators can cross teams. The `access_all_teams` capability applies to unrestricted
tickets, with direct grants checked for expiry in the ticket query. Restricted categories
still require the ticket's team membership or a supervisory role for ordinary access.
Emergency access can set aside the category check within the ticket's team and location scope.

Active approvals and tasks can open an unrestricted ticket for the assigned work. With
team access on, assignment-based access also requires location scope. Ordinary ticket changes
and patient-information reveals use narrower authorization. Audit review and Scheduled jobs
ticket notices apply ordinary scope when either access policy is on.

### Location scope

`locations` owns an optional country-to-region mapping and the performing laboratory records.
The first location migration creates the original laboratory from the deployment record, assigns
existing teams and tickets to it and leaves existing ticket countries and regions blank. A ticket
stores the intake country, the region of that country at intake and the laboratory of the selected team.
The saved ticket location changes through a country correction or a laboratory transfer.
A country correction resolves the current region in the same transaction. An authorized team
transfer changes the laboratory and service clock together and records both laboratories and
the reason.

`region_access.scope.ticket_scope` is an additional staff predicate. The query checks the current
policy, effective region grants and team membership at the ticket's saved laboratory. A named
grant covers its region. **Every region** covers all regions and tickets without a region. The
same limit applies to both ordinary reads and emergency ticket access. Existing role, category
and capability checks then govern the actions available.

`region_access.clients.staff_clients` uses the current region map for the organization and
its active sites, or the existence of an ordinarily readable ticket. A portal account retains
the separate organization and site predicates. Audit review, dashboards and outbound notices
use the applicable scope for their underlying records. The jobs run across the deployment.
Administrators without **Every region** cannot see organization-wide ticket job totals when
regional access is enabled.

Person-level links have no web address. A staff reveal needs the explicit capability or
emergency access in force on the ticket (`desk.emergency.patient_grant`), and an exact-key search
needs the capability; each produces an audit event that omits the key. A non-person link can open
an HTTPS URL only on the external system's configured host. The application does not fetch
records from that URL. [Product access rules](product.md#roles-and-capabilities)

A form that changes roles, capabilities, security settings or another account's sign-in factors
mixes in `accounts.confirmation.ConfirmIdentity`: in the account administration the account, new
account, password, compromised-password, authenticator-removal and role forms, the session
limits and second-factor rule forms, the team access setting and the form that starts emergency
access. Unless the browser's session holds a re-authentication of every factor the account has
now, each within `ACCOUNT_REAUTHENTICATION_TIMEOUT` (the sign-in does
not count), the form adds the password and code fields and checks them before its own `clean()`,
so nothing is locked, decided or saved for a request that has not confirmed; the view's access
check comes first, so a refused request checks no password. Each factor proved is recorded as
allauth records a re-authentication, so allauth's own re-authentication pages and these forms read
the same records; a password re-authentication counts only while the account keeps the password
that was checked (a keyed digest of its hash in the session), a code only while it keeps the
authenticator the code came from and when it was given after its newest app was added. Failures go
through the adapter and allauth's signals into the sign-in history, as below. The confirmation
fields never count as a changed field. Ending sessions does not ask. The confirmation is read
when the save is checked and not held through the save: a factor changed by another request
between that check and the commit does not stop that save. Tests run as confirmed unless marked
`confirmation` (the root and e2e `conftest.py`). `start_session` drops the re-authentication
records at every sign-in, even of the same account in the same browser, so a confirmation never
outlives the sign-in it was given in.
[Confirm it is you](../accounts/confirmation.py)

Where the laboratory turns it on (`core.models.RevealConfirmationRule`, one row written when an
administrator first saves it, so a database never saved asks nothing), the views that reveal a
patient-marked answer or a person-level key ask for the same confirmation once per browser session.
Each decides in the reveal's transaction, after holding the acting account and before reading
anything: `may_reveal` takes the rule's advisory lock shared (a save takes it exclusive), and passes
when the rule is off, the session carries this sign-in's mark, or `accounts.confirmation.current`
holds, which then sets the mark. The mark names the account and the sign-in's session row
(`accounts.sessions.SESSION_KEY`), so it lasts for that sign-in only: a sign-out empties the
session, and a new sign-in, even of the same account in the same browser, has a new row. Otherwise
the view answers with a redirect (`HX-Redirect` under HTMX) to `account-confirm-reveal`, which sets
the mark, without showing its form, when `current` holds, or once the confirmation is accepted, and
returns to the page on screen; the person reveals again.
[Confirm before revealing](../core/reveal_confirmation.py)

## Access records

A sensitive read leaves a `core.models.AccessRecord` ([core/access.py](../core/access.py)): the
account that made the request, as signed in when its view was called (`AccessBindMiddleware`
keeps it in `process_view`, so a page that signs the browser out while it is drawn is still
recorded for it; by id, no database constraint, as for the sign-in history), the capacity
(laboratory or client; an account's kind never changes), the kind of read,
the ticket's id, the file, answer or person-level link read (`object_type`, `object_id`, checked
against the kind by a constraint), the request ID that `core.request_logging` generates and, for a
read of a restricted ticket a staff account opened with emergency access, that use
(`emergency_use_id`, by id; a constraint allows it only on a laboratory record), never what was
shown. The views call `access.note` once access is decided and what they show is read:
the staff and portal ticket pages (also when drawn again after a refused entry or reply), the audit
history, Who opened it (`desk.views.request_access`, `desk.opened`, whose pager draws every page as
of the newest record when the first was drawn, so new records never move a row to the next page),
the Form details page and the complaint forms (`_action_form`'s `access_kind`), after the drawing;
a download after the file's bytes are read; a staff reveal of an answer or a person-level key after
it is read in the reveal's transaction; the `request_form_details` tag for each patient-marked
answer it draws for a portal account (`request_forms.selectors.client_values` gives each row's
value id and mark); the client timeline for each ticket whose entries its page shows; and Request
again for the ticket its answers come from (`request_forms.selectors.repeat_from`). Every access
record is about a ticket; a download of a nonconformance's file writes a row of its own table
instead (`nonconformance.models.FileDownload`), which `access.keep` binds to the answer in the same
way and which the audit review workspace does not read. A refusal raised before the note records nothing. `AccessBindMiddleware`, the innermost, moves what the view
noted onto the answer it returned, and drops it when the view raised (`process_exception`);
`AccessRecordMiddleware`, inside the request log middleware and outside the session middleware,
writes in one statement what the answer it is about to send carries, so a page drawn in
`one_reading` writes after its reading has ended, and an answer another layer put in the view's
place (Django's 400 when the session was deleted in another tab while the page was drawn) carries
nothing. A HEAD request and an answer of 500 or more record nothing; when the write fails, the
middleware raises and the answer becomes a server error, so nothing read is sent without its
record. The table is kept apart from `AuditEvent`, so a ticket's history lists its changes only; a
trigger (core migration 0009, `prevent_record_mutation`) refuses `UPDATE` and `DELETE`, and the
model has no permissions and no admin. Change events gain the same request ID
(`AuditEvent.request_ref`, filled from the request being served by the field's default, blank
outside one, with a database default so that a release still running during the migration keeps
inserting events). Not covered: a record whose write was under way, in another
request, when Who opened it drew its first page can still take a place in the later pages (ids are
given out before a write commits); its pages never show a record written after that, and only
records of the ticket. Request again decides from its reading of the earlier ticket whether it
copied something: a site deactivated before the form reads its sites again, or typing kept across a
sign-out given back over the copied answers (accounts.kept), leaves the notice and the record
although the form shows none of them. Code that signs another account in during a request (nothing in this
release does) does not change the account recorded. This release's views draw their pages at once;
a deployment's own template-response hook or post-render callback that replaces or rewrites a deferred page leaves the
records with the answer Django ends with, whatever it shows.
[Access records](../core/access.py)

## Assistant connections

A dedicated, stateless Model Context Protocol endpoint accepts a short-lived access token.
The authorization page uses the existing browser sign-in and confirmation. The endpoint
itself never accepts a browser session as authority. Each call intersects approved
look-ups, field classes and ticket actions with current laboratory settings, the client
registration, the account and the domain's current record scope. Tools use explicit
response fields and bounded pages. The [assistant guide](assistant-access.md) describes
the transport, registrations, consent and recovery.

Every ticket action needs its own OAuth scope and explicit consent. Its supporting look-ups
follow the same approval and current policy. The client directory still requires its own
look-up grant. Changes to existing tickets check the current ticket revision under lock. For a
portal reply the account needs current portal access, must have raised the ticket and the reply
must leave its status as it is.

Both intake actions use the browser's domain services. Staff intake checks the selected
category's terms under lock and verifies that the routed ticket remains in staff scope.
Portal intake checks that the form is still featured and offered to the account and checks
the definition token and field eligibility under the form's intake locks. Patient-marked
answers are excluded from both the form look-up and submission. Each successful action
commits its timeline entry, audit change, assistant activity and
append-only receipt together. The receipt binds a key and the validated call to a
connection using digests. An authorized retry of the same call returns the saved revision
without running the service again.

The audit review reads call outcomes from assistant activity. Ticket reads also use the
ticket access history. Patient disclosures require their own approval and access record.
Ticket changes name the approving account as actor and identify the connection in the
primary audit event. Request and response bodies and raw retry keys stay out of assistant
activity.

## Inbound API

The `inbound` app authenticates machine tokens independently of browser sessions. Each connected
external system has an account for attribution and a policy shared by its tokens. Transport holds
the current token, policy and applicable module authorization through the domain transaction.
Successful writes commit with an append-only receipt and activity. Activity review checks the
reviewer's current access to every target. [Inbound API reference](inbound-api.md)

## Outbound webhooks

`webhooks` uses the existing connected systems and ticket grants. Its outbox stores one
event per eligible receiver for a record change, in the same transaction as that change.
Nonconformance and CAPA eligibility derives from the system that opened the nonconformance
and the CAPA's current links to those records. The database keeps recorded event identities
and delivery attempts. Subscription changes have an attributed audit event with a reason.

The scheduled sender checks current record scope, connection eligibility and subscription
revision before each delivery. The receiver must still have the same system and exact URL in
deployment settings. The sender projects the stored event into a minimal payload and signs
it using a destination-specific key supplied to the scheduled process. Attempt history and
job summaries keep generic outcomes. [Outbound webhook reference](webhooks.md)

## Ticket email

Deployment chooses one inbound route and local mailbox policy gates its operation. An
administrator approves the POP3 mailbox identity. A change to the mailbox identity or a
switch between POP3 and webhook intake requires a new approval. The stateless HTTPS
endpoint bounds the request and verifies the SendGrid Inbound Parse signature and timestamp
window over the original multipart bytes before parsing. Automatic acceptance also requires
matching sender addresses and the signed provider's SPF and aligned DKIM results.

The scheduled poller uses a dedicated POP3 mailbox over verified implicit TLS. It uses
`UIDL` and `LIST` to identify unseen messages and check their advertised sizes before
retrieving bounded messages. It stores a digest of the mailbox identity and UIDL for each
recorded item and links it to the intake receipt in the same transaction. Server retention
controls which messages are available to read. All eligible polled messages require supervisor
release. Mailbox access authenticates the server and the mailbox login. A message's own
headers, including `Authentication-Results`, supply no trusted sender verdict for POP3 intake.
[RFC 8601, trust boundaries](https://www.rfc-editor.org/rfc/rfc8601.html#section-1.2).

Both route parsers accept plain text and inspect each file as a ticket upload. A reply resolves
against recorded, sent deliveries using `In-Reply-To`, then the newest known `References` entry,
then the signed reply address. SendGrid supplies the recipient in its signed envelope. The
poller uses the original visible `To` header. Recognized references must agree. An unresolved
reply is held. Only fresh mail to the configured base address can start a ticket. The directory
and ticket services recheck current contact, organization, site and category under lock. The
inactive **Ticket email** account records the intake with client capacity. Its authority is limited
to the enabled route. Ticket changes, files, clock and rule outcomes, receipt and audit
events commit together. Concurrent retries use one append-only receipt per normalized sender
and Message-ID. Without both identifiers, deduplication uses a digest of the received bytes
or the mailbox item digest for mail held without retrieval.

The held queue lists receipt metadata. Opening a message records a read.
Release is limited to a sender-verification hold with its original destination still
eligible. The decision locks the message and creates a separate append-only row. A
release writes the ticket and its decision in one transaction. The receipt and audit
events omit message content. Held material is stored separately in PostgreSQL, including
inspected file bytes for a message eligible for release.
[Ticket email sources](../ticket_mail/) and [operator setup](operations.md#ticket-email)

## Audit seals

The scheduled job checks the chain before appending to it. It serializes writers on the seal
tables. Each batch hashes up to 500 change events, access records, sign-in events or sign-offs,
including the stored attribution, in a versioned order. Membership identifies the exact records
covered. A later run still finds transactions committed out of sequence. Sealing does not rewrite
records, and ordinary activity can continue while a batch is being sealed.

Anyone able to change the database could replace a complete chain or remove its tail.
Operators can [verify a signed checkpoint](operations.md#verify-audit-seals) kept independently
to detect a change at or before that checkpoint. Pending records have no seal yet.

## Audit review workspace

The [source registry](../audit_review/sources.py) maps each activity list to its model and
filters. Viewing or exporting a list records a `WorkspaceUse`. Reviewers can sign a review,
add a note or set the schedule. Each write to `Review`, `ReviewNote` or `ReviewSchedule` includes
an `AuditEvent`. The views (`audit_review.views`) decide access, the filters' choices and the
rows in one reading (`one_reading`, `reading_account`): an active staff account with a laboratory
role and the `review_audit_records` capability (`audit_review.permissions`; `has_capability` reads
the grant on the account or a group). Each activity list orders by `(-occurred_at, -pk)`
and is read as of `upto` (`sources.newest`), which the pager's and the export's links carry and the view
clamps to what is newest now: the newest id for the tables whose ids follow the order rows are
written (a sign-out by a session limit is written with the earlier moment the limit passed, so a
time would let it into an earlier reading), and for `AuditEvent`, whose ids are random, the moment
by the application's clock, which also times each event, taken before the reading's snapshot. As
for Who opened it, a row whose write was under way in another request at that moment can still take
a place in the later pages; so can a change saved by a process whose clock runs behind. The
organization filter reads which accounts and tickets belong to the organization at each page and
export, so an account moved since the first page counts for its new organization. A day filter runs
from the day's first local midnight to the next day's (`sources._day_start`), so on a day whose
clocks went back across midnight the repeated hour's rows belong to the later day. The ticket and
organization filters on Changes match `object_type` and `object_id` against subqueries of the
ticket's parts (`TICKET_PARTS`) and the organization's records, cast to text. Rows are built from
ids and codes: names as they stand now, never `before`, `after` or `reason`; access rows reuse
`desk.opened.describe`, which names a file or an answer only when it belongs to the record's ticket.
The export is the same reading as CSV (UTF-8 with a byte order mark, formula-leading cells prefixed
with an apostrophe), at most `EXPORT_LIMIT` rows, built in memory. Each page shown and each export
hands a `WorkspaceUse` to `core.access.keep`, so it is written by `AccessRecordMiddleware` with the
answer on the access records' terms (none for a refusal, a redirect, HEAD or a 500, and a failed
write fails the answer); `core.access.write` writes each table in one statement, in one transaction
when there are several. A trigger (audit_review migration 0001) refuses `UPDATE` and `DELETE`. The
staff menu shows Audit review from `accounts.roles.roles_and_capabilities`, which reads the role groups
and the capabilities in one statement (`CAPABILITY_ITEMS` in `core.templatetags.navigation`).

`audit_review.hours` judges business hours in the database: it turns an active
`BusinessCalendar`'s opening intervals over the period (`service_levels.business_time.open_intervals`,
holidays closed, the day before included for an opening that runs past midnight) into a PostgreSQL
`tstzmultirange` literal, and `Outside` tests `occurred_at` against it, so an opening moment is
inside and a closing moment outside. The calendar is read when the page is drawn, at most
`MOST_DAYS` (366) days at a time. The lists' "Outside the hours of" filter and the People tab both
use it; the Event and What choices that stand for several kinds are `sources.GROUPS`.
`audit_review.people` draws the People tab: one grouped count per table (`SignInEvent`,
`AccessRecord`, `AuditEvent`) by account, each as of its own marker (the same `upto` the lists use,
carried as `upto_changes`, `upto_access` and `upto_sign_ins`), merged and sorted in Python and paged
50 at a time. Unlike the Changes list, the tab's Changes marker is the time of the newest change
its reading's snapshot holds that is not timed ahead of this server's clock, or 0 when there is
none since 1970 (`people.newest_change`, read after the reading's first query), so the three counts
come from one snapshot, and Changes is also held by that marker. Being held by a time, Changes can
still take on a later page a change saved while the first page was drawn, or by a server whose
clock is behind, ahead of or set back from this one's; a change timed ahead of this server's clock
counts from the time it names. Its own links also
carry the period and calendar the first page applied (`reading_from`, `reading_to`,
`reading_calendar`, which are not filters), so later pages and the export keep them past midnight
or a change of the calendars, and refuse a calendar no longer active. `people.link` gives each
count the address of its list with the person, period, marker, group and calendar, so the list
returns exactly the rows counted. Its pages and exports are
`WorkspaceUse` rows of the source `people`, which audit_review migration 0002 adds to the allowed
values without rewriting a row.

`audit_review.reviews` keeps the review period, lists examined (`EXAMINED`, a subset of
`Source`), other records examined, outcome, findings and follow-up. `sign_review` holds the acting
account, rechecks `may_review` and takes `SIGNING_LOCK` until commit, so numbers follow commit
order. It takes the next id from the sequence before signing so the number (`AR-` and at least
six digits) is part of what was signed. The review, its shared sign-off and the
`audit_review.signed` event commit together. The review keeps copies of the sign-off's signer,
meaning, time and checksum. For historical reviews with no linked sign-off, `intact` still
recomputes the original checksum from the review's own fields. For linked reviews it also
compares the review's signed facts and duplicated columns with the valid version 2 sign-off.
Both formats exclude later notes.
`ReviewNote` rows are added by `add_note` under a row lock on the review, refused when the page's
revision (1 plus the number of notes) is stale. Triggers from audit_review migration 0003 refuse
`UPDATE` and `DELETE` on both tables with core's `prevent_record_mutation`; `reset_demo`'s
`TRUNCATE` is not seen by row triggers. `ReviewSchedule` is one row (`id = 1`), written the first
time the interval is saved, with a `revision` checked under an advisory lock and the change
recorded as `audit_review.interval_changed` with a reason. `status()` works out where reviews stand
on each request: the last review is the one with the highest number (signed last, in the order
signings commit), and the next due day is the local date of its `signed_at` plus the interval, so
servers whose clocks disagree can give a later signing an earlier time; gaps are computed from
every review's period. The Reviews list is read as of the newest review
id (`upto`), like the other lists, and its pages, each review page and its export are
`WorkspaceUse` rows of the source `reviews`, which migration 0003 adds; the Changes list names a
review's events by its number.
[Audit review](../audit_review/views.py)

## Access review

`audit_review.access_report` draws the Access review section, mounted at `/access-review/` with
the namespace `access_review` (`audit_review.access_urls`, `audit_review.access_views`), for the
same holders as the workspace (`require_reviewer`). Each page and export runs in one reading
(`one_reading`, `reading_account`) and describes the accounts as they stand at that moment, not
as of a first page: `describe` reads a page's groups, direct capability grants, group grants,
teams, portal access, authenticators and the second-factor rule in a few queries per batch of 500
accounts. Whether the rule covers an account comes from `core.second_factor.covered_among`, which
answers `requires` for many active accounts in one statement. The scheduled jobs' account
(`jobs.actor.system_account_id`) is its own kind.

Who gave a role, capability or admin console access comes from `AuditEvent`, read in order of
`(occurred_at, id)` (`grant_history`): the time each change was recorded by the application's clock,
then its random id, so two changes recorded at the same moment, or by a server whose clock runs
behind another's, can be replayed in another order than they were made, and who gave a role can then
be shown wrongly or not at all. Account events `account.created`, `account.updated`,
`setup.account_created` and `setup.account_roles_added` carry `groups`, `permissions` and the
`is_active`, `is_staff` and `is_superuser` flags before and after; the seed's
`account.capability_granted` names one capability; group events `group.created`, `group.updated` and
`setup.group_created` carry a group's permissions and name. A `group.updated` that changes `name`
moves the memberships recorded under the old name to the new one. Known limit: the application never
removes a group, so a name belongs to one group; a group removed outside the application and
replaced under the same name is not told apart from it, and who gave a membership of the removed
group can be shown for the replacement. Every writer of an account's roles (the account page when
the save changes roles, the add-account page, `setup_lab`) names them from
`accounts.setup.held_role_names`, which reads them `FOR SHARE` as the change is recorded, and the
role group page holds the group's row before reading its values for the audit, so a rename or a
second save waits and the history names each grant in the order it was made; an account save that
does not change the account's roles names them as read, so a rename committed while it saves can
leave the earlier name in its event (no change of roles is read from it). Known limit, which
predates Access review: when the role group page takes a capability away, it reads the members whose
access gates it takes before it holds the group's row, so a member who joins, or a grant made, in
between is gated only by the removal's own signal (`accounts.acting`), after the row; were that
member's roles being changed at the same moment, PostgreSQL would refuse one of the two saves as a
deadlock. For each item held now the latest event that gave it, not taken away since, is shown;
otherwise "Not in the change history". A capability through a group names both the grant to the
group and the account's membership. Actor names are read as they stand now. `seed_demo` records an
`account.created` event (actor `demo_admin`, the account's snapshot without its email address:
`accounts.setup.seed_snapshot`) for each demonstration staff account it creates, so their roles are
attributed.

The Unused accounts list (`unused_accounts`) keeps active accounts, without the jobs' account, whose
`last_login` is before now minus the period, or that never signed in and whose `date_joined` is
before then, ordered by `Coalesce(last_login, date_joined)` (longest unused first), then id. The
period is `UnusedPeriod`, one row (`id = 1`, days null or 1 to 366, both checked by constraints)
written the first time it is saved, never by a migration. `set_period` holds the acting account,
takes `PERIOD_LOCK` (`pg_advisory_xact_lock(19565, 0)`), refuses a `revision` other than the one the
form showed, and records `access_review.unused_period_changed` with a reason; the form's own reading
takes the same lock shared. The two lists' pages and exports are `WorkspaceUse` rows of the sources
`accounts` and `unused`, which audit_review migration 0004 adds to the allowed values (the check
constraint is dropped and recreated, no row rewritten) along with the `UnusedPeriod` table.

`audit_review.access_reviews` keeps the signed access reviews (the Reviews tab,
`audit_review.access_review_views`). A review covers one `AccessScope`: active staff accounts
without the jobs' account, or active portal accounts, of every organization or of one; at most
`MOST_ACCOUNTS` accounts (their gates are held until it commits) and `MOST_GRANTS` grants (one form
field each, under Django's field limit). `read_grants` reads each account's grants as they stand:
the console flags, group memberships with the capabilities each group gives, capabilities given
directly whose end has not passed (with their last day), and a portal account with its
`PortalAccess` (its last day, or none once it has ended). An end passing before the signing reads
again is a changed grant. A grant's identity is its account, kind and
code; its form field is named from a digest of everything shown about it, so a decision is never
carried over to changed words, and the form posts a `fingerprint` of every grant it showed.
`sign_access_review` reads the ids of the accounts the scope covers before any lock, takes their
access gates shared with the signer's, in key order (`accounts.acting.share_access`, the order
`close_access` uses), before anything else it locks, then holds the acting account (`hold_actor`)
and checks `may_review` under the lock. It reads the accounts and grants
again and compares them, with the scope and organization, with the posted fingerprint; any
difference refuses the signing, and the view draws the form again over the new reading, keeping the
decisions whose field names are unchanged. Then it reads the signer's roles and takes the moment of
signing, so everything recorded was read before it. Until the review commits, what takes a reviewed
account's gate exclusively waits (the account's page, removing a role, a capability or a team
membership, portal access). Known limit, one rule: what changes without that gate goes on, such as
a name of a group, site or organization, a capability added to a group on its page, or an account
created or made active; such a change saved while the signing reads can be recorded as it was just
before.
Numbers (`AC-` and at least six digits) come from the table's sequence under the advisory lock
`(19566, 0)`, so they follow the order signings commit in. The review, an `AccessReviewItem` for each
grant with its decision, the shared sign-off and the `access_review.signed` event are written in
one transaction. The linked sign-off covers the review's fields, the ordered decisions and the
scope fingerprint. The adapter verifies those facts and the duplicated signature fields against
the linked sign-off. It still verifies the original checksum independently on historical rows.
Migration `audit_review.0009` adds nullable sign-off links and the access scope fingerprint
without backfilling or rewriting reviews. It refuses reversal once a linked review exists.
Triggers from audit_review migration 0005 refuse
`UPDATE` and `DELETE` on both tables with `prevent_record_mutation`; reversing the migration is
refused while any access review or a use of the tab is recorded. The review records decisions and
changes no account. `still_held` reads, when a review page or its export is drawn, whether each grant
decided for removal is still held: a deactivated or missing account holds nothing, and a portal
account is held while it is active in the organization it was reviewed in. The tab's pages, each
review page, both exports and each drawing of the form are `WorkspaceUse` rows of the source
`grant_review` ("Access review: reviews"), which migration 0005 adds to the allowed values.
[Access review](../audit_review/access_report.py)

`accounts.deactivation` keeps what an account held when a save deactivated it
(`accounts.models.Deactivation`, migration `accounts.0012`, whose trigger refuses `UPDATE` and
`DELETE`). `User.save` decides that it deactivates the account (the stored row active, the save
writing `is_active` false) once it holds the account's access gate and row; it reads `holdings`
(the access report's `describe` without history: kind, organization, console flags, roles,
capabilities with how each is held, teams and portal access, in words) before it writes anything,
and inserts the record after the account's row, in the same transaction, with `changed_by`, the
Deactivate page's reason, the tickets `desk.signals` returned and the database's clock. Every
deactivation through `save()` leaves one; `QuerySet.update`, raw SQL and deactivations before the
migration leave none. The Deactivate page (`AccountAdmin.deactivate_view`, `deactivate`) takes the
access gates of the owner and the account in id order (`close_access`), reads the owner again (an
active superuser with staff status), refuses the owner's own account, an inactive account and the
jobs' account, locks the account's row FOR NO KEY UPDATE, compares a fingerprint of `holdings`
with the one the page was drawn with, hands that reading to the save as the record's (so the
record is the list the page showed), then saves `is_active` alone and records `account.updated`
with the reason; two owners deactivating each other take turns and the second is refused. Known
limit: the reading sees what had committed when it was read, so an addition that takes no gate of the
account (a member added to a team or made its lead, a capability added to a group, code, the
database directly) and commits after it is not in the record and does not refuse the Deactivate
page's save; the account page, portal access and every removal take the gate.
[Deactivation](../accounts/deactivation.py)

## Emergency access

`desk.emergency` gives, for `MINUTES` (60, fixed in this release, not a setting), one of two things
on one ticket: to a staff account without `view_patient_information`, what that capability gives
there (reveals of the ticket's patient-marked answers and person-level key, one at a time); or, to
an account that cannot read a restricted ticket, opening it read-only (below). It is for an active staff account with a
laboratory role that holds `use_emergency_access` (`accounts.roles.EMERGENCY_CAPABILITY`,
`is_eligible`); accounts migration 0013 declares the permission and gives it to nobody, and
reversing it deletes the permission with its grants. `desk.models.EmergencyAccess` is one use: the
account by id without a database constraint (as for access records), its name, username and roles
(`audit_review.reviews.roles_label`) as they stood, the ticket (`PROTECT`), the kind
(`EmergencyKind`: `patient_information` or `restricted_ticket`), the reason as a code
(`EmergencyReason`), the explanation (at most 1,000 characters), `started_at`, `ends_at` and the
request ID. `EmergencyReview` is its review, keyed by the use: the reviewer by id and as they stood,
the outcome (`EmergencyOutcome`), the note (at most 2,000 characters) and `reviewed_at`. Check
constraints hold the kind, reason and outcome to their choices, `ends_at` after `started_at` and the
explanation and note non-empty. Neither model has permissions or an admin.

There is one clock, as for grant ends: `started_at` is `transaction_timestamp()`
(`accounts.grant_ends.TransactionTime`) and `ends_at` that plus `DURATION`, both computed by the
insert, and every check reads the use in the statement that compares `ends_at` with
`transaction_timestamp()`. `patient_grant(user, ticket_id)` is the one decision: `BY_CAPABILITY`
when `request_forms.selectors.may_see_patient_information` holds, otherwise the account's latest use
in force on the ticket (`in_force`) while `is_eligible` holds, otherwise None; the caller has
decided that the account may open the ticket (`openable_requests`). `revealable_value` (with `reveal_value`),
`staff_values`, the Form details page's earlier values, `links.services.reveal_person_key`,
`links.views._attachment_for(reveal=True)` and the Links section (`links.templatetags.record_links`)
ask it; under a use the Links section shows a current person-level row's masked label as text and
its Reveal key, without a link to the link page or the row's actions, and keeps removed person-level
rows as placeholders. Everything else stays on the capability (`may_see_patient_information`,
`can_see_person_links`): Find by patient key, the link pages (`person_link_readable`), removing,
adding or editing a person-level link, and entering or correcting a patient-information field
(`request_forms.definition`). When a use gave the grant, the reveal's event
(`request_form.value_revealed`, `external_link.person_revealed`) carries the use's id as `emergency`
in `after` (`emergency_marker`); the access record is the usual one. The reveal views hold the
acting account (`hold_actor`) and the check reads the capability and the role as the account holds
them in that transaction, so removing either, or deactivating the account, waits for a reveal under
way and stops what the use gives at once; nothing marks the use, so giving them back before its end
gives it again. A page drawn while a use was in force still offers Reveal; a reveal sent after the
end is refused as for anyone without the grant. The ticket page's banner and offer come from
`ticket_state`, read in the page's reading: the offer needs an eligible account with no grant on the
ticket and a current person-level link or a current patient-marked answer with a value, one the
ticket shows (a cleared answer shows nothing; `has_hidden_patient_information`).

`desk.emergency_views.request_emergency` (`desk:request-emergency`, a form dialog surface) draws its
page in one reading (`one_reading`, `reading_account`): 404 for a ticket `openable_requests` does not
return, 403 for an account `is_eligible` refuses, and no form for an account with the capability, a
use in force or a ticket with nothing hidden from it (`nothing_hidden`, Nothing to reveal).
`EmergencyAccessForm` mixes in `ConfirmIdentity`. A POST decides access before the form is built:
the ticket (`_openable_or_404`, 404) and `is_eligible` (403), so a refused request checks no
password; `start` then decides again under its locks. `start` holds the acting account, then takes
`START_LOCK`, the advisory lock `pg_advisory_xact_lock(19570, id)` keyed by the account (its id
modulo 2^31 - 1), so two starts by one person take turns; then it reads the account again
(`desk.services.current_staff`), checks the capability and the ticket through `openable_requests`,
refuses an account holding `view_patient_information`, one with a use already in force on the ticket
(`AlreadyInForce`, which the view answers with a redirect to the ticket) and a ticket with no
patient information hidden from it (`NOTHING_HIDDEN`, from `has_hidden_patient_information`), and
writes the use, the event `emergency_access.started` (`after`: the ticket, kind, reason code,
`started_at` and `ends_at`; never the explanation) and the notices in one transaction.

`told(use)` lists the active staff accounts in the supervisor or admin group and the active accounts
with a laboratory role holding `review_audit_records` (directly, through `direct_grants`, or through
a group), without the person and the scheduled jobs' account, that have an email address. Each gets
an outbox notice under the topic `desk.emergency` (`jobs.registry.NOTICE_TOPICS`), with the ticket
number as its reference, the event `emergency_access` and the use's id, given its first attempt
after the commit. At each attempt `prepare_emergency_notice` drops it when the use is gone, the
recipient is no longer an active staff account with an address, is the person, or is neither a
reviewer (`audit_review.permissions.may_review`) nor a supervisor
(`desk.permissions.is_supervisor`); otherwise it words it from `desk.notifications`' allow-list (the
ticket number, `PHRASES["emergency_access"]`, the laboratory's name and a sign-in link to
`access_review:emergency-use` for a reviewer, `desk:request-access` for a supervisor who is not
one). Before deciding, it holds without waiting the recipient's account row, its group memberships
(`jobs.locks.hold_group_names`, which give its roles) and its grants of `review_audit_records`, its
own in force and those of the groups held, until the notice is sent (`_hold_recipient`, the outbox's
contract), and decides from the rows it holds alone: a change to any of them under way leaves the
notice for a later attempt, and a grant given after the reading does not choose the review page. It reads no notice preference, so the notices go whatever the
recipients chose for their own email notices. The Scheduled jobs page
(`jobs.selectors.notices_needing_attention`) names the ticket of a failed or retrying emergency
notice through its use, to a reader who may read that ticket, with the event Emergency access used.

The Emergency access tab of Access review (`audit_review.emergency`, `audit_review.emergency_views`;
`access_review:emergency` and `access_review:emergency-use`, for `require_reviewer`) draws each page
in one reading. `uses()` works out `in_force` (against `TransactionTime`) and `reviewed` in the same
statement; the list is paged 50 at a time as of the newest use id when its first page was drawn
(`upto`), and the status filter is applied in each page's reading. `reveals(use)` reads the reveal
events whose `after` names the use and describes them by the answer's label or the link's record
type as they stand now, never by a value. `record_review` holds the acting account, locks the use's
row (`SELECT ... FOR UPDATE OF` the use) so two reviews of one use take turns, reads the account
again and checks `may_review`, that it is not the person who used the access, that there is no
review yet and that the use has ended by `transaction_timestamp()`, then writes the review
(`reviewed_at` from `TransactionTime`) and the event `emergency_access.reviewed` (`after`: the
outcome and `reviewed_at`; never the note) in one transaction. A refusal draws the page again from a
new reading. Each list page and each use page drawn is a `WorkspaceUse` of the source `emergency`
("Access review: emergency access"), which audit_review migration 0006 adds to the allowed values
(the check constraint dropped and recreated, no row rewritten). In the audit review workspace a use
is one of its ticket's parts (`TICKET_PARTS`, by `ticket_id`), so the Changes list's ticket and
organization filters take its events, named `Emergency access EA-000001 on` the ticket (the number
is `EA-` and at least six digits from the id), and the Workspace use list describes the tab's
filters `emergency_status` and `emergency_use` as the status's label and the use's number
(`audit_review.sources`).

Desk migration 0008 adds the two tables and their triggers: `emergency_access_immutable` and
`emergency_review_immutable` refuse `UPDATE` and `DELETE` with core's `prevent_record_mutation`, and
`emergency_review_allowed` refuses a review whose reviewer is the person who used the access or
whose use has not ended by `transaction_timestamp()`. Reversing it is refused once a use is
recorded; `reset_demo`'s `TRUNCATE` is not seen by the row triggers. Desk migration 0009 widens the
kind's check constraint to both kinds.

Opening a restricted ticket is a use of kind `restricted_ticket`. `openable_requests(user)` is
`staff_requests` plus `opened_ticket_ids(user)`: the tickets of the account's uses of that kind that have started and whose
`ends_at` has not passed by `transaction_timestamp()`, with `is_eligible` decided inside the same
subquery, read in the statement that decides, so removing the capability or the role, or deactivating the account,
stops it at once and giving them back before the end gives it again. Only the ticket's page
(`desk.views._openable_or_404`), its downloads (`attachments.services.readable_attachment`), the
form details it shows (`request_forms.selectors.staff_values`), the reveals
(`revealable`, `links.services.reveal_person_key`, `links.views._attachment_for(reveal=True)`) and
the patient-information start page read through it; the action routes, the Form details page, the
link pages, the complaint forms, the audit history and Who opened it keep `staff_requests`, so they
answer 404. A caller that records the read takes the use for `access.note(emergency_use=...)` from
the same reading as its access decision (`opening`, `open_grant`), so a record names the use exactly
when the use let the account in; an account that joins the team meanwhile reads it the usual way and
its records name none. The page drawn for a use (`ticket_state`'s `opened`, the template's `read_only`) draws no
action, composer, Edit form details, link action or link to a link page (`record_links`'
`can_change` and `link_pages`) and no complaint action, and shows the banner; patient information
stays on `patient_grant`, so a use of the other kind can be started on the opened ticket and its
reveal events name that use while their access records name the opening. `desk.opened` gives such a
row the use's number beside its capacity: Who opened it draws it under the capacity, and the Audit
review workspace's Access records list and export read `Laboratory staff, emergency access
EA-000012`.

`desk.emergency_views.request_emergency_open` (`desk:request-emergency-open`, a form dialog surface)
is reached from Find, which, for a number the account cannot open, offers it only when
`may_offer_opening` holds (an eligible account, a ticket that exists); to anyone else a ticket it
cannot open answers 404 there, as everywhere, and one it can read without the capability 403
(`_open_access`). The page shows the ticket's number and team only, Not needed when the account can
open it already and the end of a use in force; a POST decides access before the form is built, then
`start(kind=RESTRICTED_TICKET)` decides again under the same locks: an eligible account
(`view_patient_information` does not matter), a ticket that exists and that `staff_requests` does not
return (`OPEN_NOT_NEEDED` otherwise) and no use of that kind in force on it (`AlreadyInForce`). The
notices are those of the other kind with the event `emergency_ticket` (`PHRASES["emergency_ticket"]`;
the Scheduled jobs page's label Emergency access used to open a restricted ticket).
`audit_review.emergency.activity(use)` gives a use's page its reveals for the other kind and, for this
one, `opened(use)`: the access records naming the use, of its person and ticket, described by
`desk.opened.describe`. Core migration 0011 adds `AccessRecord.emergency_use_id` (nullable, no
database constraint to the use, as for the account), the check constraint
`access_record_emergency_staff` (null or a laboratory record) and a partial index on it with
`occurred_at`.
[Emergency access](../desk/emergency.py)

## Security settings

`core.security_settings` reads what protects sign-in, sessions and patient information from the
running configuration and the database on each request and stores nothing. Each fact describes
this release's configuration and follows the deployment settings read from the environment. The
code-level settings a fact depends on are listed with their release values (`RELEASE`), and the
settings module and the digests of `config/settings.py` and `config/logging.py` are pinned. The
settings record both digests while the configuration loads, through each module's own loader
(`config.digest`), so the comparison is of the configuration's source files as read while it
loads. It does not identify the bytecode Python ran: Python's cache can run older bytecode in rare
cases (bytecode compiled in unchecked-hash mode, or a source replaced within the same second at the
same size). The image writes no bytecode for its own source. When a deployment loads another settings module, the page names that module
instead of the files. When a deployment changes one, the fact says so and names it instead of
describing it. Whoever changes either file checks the
facts and updates the pinned digest (a test fails until then). Security settings and laboratory
profiles each read in one snapshot (`core.concurrency.one_reading`) and are drawn after it. A
deployment setting on Security settings is a row with a revision, written the first time it is
saved. Its change holds the acting account (`accounts.acting`), takes the setting's lock, checks the
submitted revision and the actor's role, requires a reason and records one audit event. The
session limits in `core.session_limits` follow this pattern. The page also reads
the signing policy and the persisted scheduled signature check results. It does not start a scan.
Only an administrator with access to every region can see the laboratory-wide check results.
[Security settings](../core/security_settings.py)

## Required second factor

`core.second_factor` holds the laboratory's rule (`SecondFactorRule`, one row, saved like the
session limits) and turns it into one condition on the accounts table, used both to decide for one
account and to count them, so the page and the sign-in agree. Roles are matched as
`effective_roles` counts them and the patient-information grant as `has_capability` does (on the
account, while its end has not passed, or a group). At sign-in, `accounts.sessions.start_session` records on the new
`AccountSession` row whether the rule covered the account then (`second_factor_required`).
`accounts.enrolment.EnrolmentMiddleware`, after `SessionLimitMiddleware`, reads in one statement
on each request that flag, whether the account has an authenticator of a type the deployment offers
(`MFA_SUPPORTED_TYPES`) other than recovery codes, and whether the rule as it stands still covers
the active account; while the flag is set, there is none and the rule covers it, only the setup
routes (`ALLOWED_VIEWS`) are reached. Other requests are sent to the setup page: redirected (the
first GET opened in the window is remembered for Continue: the start page when it is the setup
page itself, and the next one when it is another setup route), told to load it in the whole window
(HTMX and the form dialog) or refused with JSON for scripts. The setup page draws whether the
session waits, why, and the account's recovery codes from one snapshot. Deciding at sign-in keeps open sessions and
their unsaved forms going when the rule changes; deciding each request from the factor keeps a
session that removes its only authenticator held. The rule, the account, its groups and its grants are read in one
statement (`core.second_factor`: the setup page's reasons and the Security settings counts too).
Continue's page is kept in the browser's session, which Django writes as a whole, so two tabs
choosing Continue at the same moment can both go there (a strict xfail documents it).
An account can satisfy the rule with an authenticator app or a WebAuthn key when the deployment
offers that type. The challenge page directs people who cannot use any offered method to the
laboratory administrator. The account overview offers Generate when the account has an app or
key. If a required-enrollment session opens Generate before it has an app or key, the view
returns it to setup. If an account without a password has spent all its recovery codes and cannot confirm,
a superuser can remove the stored code record in the admin console (Authenticators). When a
confirmation resumes a factor change, Help follows the form on screen. The allauth
refusal to add an authenticator while an address record is unverified is off
(`MFA_ALLOW_UNVERIFIED_EMAIL`): sign-up is closed, and on a deployment without outgoing email a
required account holding an unverified address could otherwise never enrol (an account with no
address record was never refused).
[Required second factor](../accounts/enrolment.py)

## Passkeys and security keys

The application uses django-allauth and fido2 for WebAuthn registration and authentication.
The relying party ID follows the request hostname. Each browser starts its own challenge in
its session. Enrollment stores whether the person chose passwordless sign-in, and that
sign-in requires both the recorded choice and user verification by the authenticator. Local
sign-in with another method can use either kind of key at the second step. A key can count in
the enrollment gate and the second-factor check independently of its passwordless setting.
[Sign-in forms](../accounts/forms.py) and [deployment requirements](operations.md#passkeys-and-security-keys)

The management views use the same account locks as other factor changes. The views recheck
authorization and save the key change, any recovery-code change, the audit event and notice
together. An already identified sign-in rechecks the key used under the account lock before
creating a usable session. Standalone passkey failure produces no account history without a
verified account. The sign-in history keeps the key method used or refused, without the key's
name or credential data.
[Management views](../accounts/mfa_views.py) and [session creation](../accounts/sessions.py)

Sensitive forms use an allauth key reauthentication completed in a separate browser tab.
The proof must come from a still-enrolled key on the account, in the same session and within
the confirmation interval. A password is also checked if the account has a usable one.
An enrolled app or a recovery code can supply the second-factor proof where applicable.
Electronic signatures follow the separate signing policy.
[Confirmation](../accounts/confirmation.py) and [signing](../core/signing.py)

## Staff single sign-on

Staff single sign-on is enabled by a complete configuration for one OpenID Connect provider.
The POST from the local sign-in page initiates authorization code sign-in with PKCE S256 and
binds the state and nonce to the initiating browser session. The short-lived state is consumed
on callback. The return destination is checked as a local sign-in destination. The callback
validates the token's signature against the discovered signing keys and checks its issuer,
audience, expiry and nonce before reading the subject. Provider failures, canceled sign-ins and
missing links all return to the local sign-in page with the same general failure. The callback
uses the issuer and subject to look up an existing account. Account provisioning and profile
changes stay in the application.
[Sign-in endpoints](../accounts/staff_sso_views.py) and [provider code](../accounts/oidc.py)

`StaffIdentity` stores the exact issuer and subject linked to an account. Partial unique
constraints permit one active link per account and per issuer/subject pair. The PostgreSQL
history trigger permits only the first removal on a link and keeps removed rows. No account is
eligible for provider sign-in without an active staff account with a laboratory role, and
portal, machine, system and locked demonstration accounts are ineligible. Superusers confirm
their own identity before linking or removing another account's link and give a reason. The
service checks the page's link state again and writes the change and audit event in one
transaction. Removing the link ends open provider sessions for the account in that transaction.
[Staff identity links](../accounts/staff_identities.py)

The callback hands a matched account to the existing allauth sign-in flow. It passes the link's
internal ID and a digest of the provider configuration so session creation can recheck the link,
eligibility and provider configuration under
the session-ending and account/access locks, including when local MFA delays completion. A link
removal therefore either prevents the session from starting or ends it. With trust off, local
MFA checks and required enrollment apply. With trust on, a provider sign-in satisfies the local
second factor for that session. Confirmations and signing have separate local proofs, and a
password marked as compromised must still be replaced. The completed session uses a distinct
`SignInFactor` for staff single sign-on and for its local or trusted second factor, where
applicable. Provider tokens, raw subjects and claims stay out of sign-in and audit records.
[Staff sign-in completion](../accounts/staff_login.py) and [sessions](../accounts/sessions.py)

## Sessions

Each sign-in is an `AccountSession` row, created by Django's `user_logged_in` signal once every
sign-in step has passed and carried in the browser's session by its id
([accounts/sessions.py](../accounts/sessions.py)). `SessionLimitMiddleware` runs after the
session, authentication, message and locked-credentials middleware. Before anything acts for the
account it reads the row and the limits for the account's audience (staff or client portal, as
the account is when the request arrives) in one statement, by the database's clock. A missing,
foreign or ended row signs the browser out. A row past a limit is locked and read again: if it
had still passed a limit as of the request, by its values and the limits as they stand, it ends
with the limit passed first and the moment it passed, the browser is signed out and a notice is
kept for the sign-in page; if it had been extended or a limit lengthened meanwhile, the request
goes on. A request that goes on counts as activity once it reaches its view, after its CSRF check
and the locked-credentials check: one statement moves the last activity to the database's clock
at that moment (never back), with the limits read in the same statement, and matches only an open
row inside both limits. A row another transaction holds at that moment (another request of the
session, a change or an ending under way) is skipped, not waited for, except by Stay signed in.
The status address the page asks before warning is not activity. A page opened with GET then goes
on as a signed-out visitor and its sign-in returns to it; a form, a dialog or a script request is
answered at once, the sign-in set to return to the page the person was on, and so is any such
request a view sends to sign in and back to its own address while the browser is not signed in.
`NoStoreMiddleware`, the outermost layer, marks every answer to a signed-in session, and to a
request with a session cookie answered before that was known, `no-store`, except static files.
The laboratory's logo response also uses `no-store` so each fetch checks current availability.

A change that holds its acting account (`accounts.acting.hold_actor`) also holds the request's
session row `FOR SHARE` and is refused (`SessionEnded`, not a permission refusal, answered like a session found ended) once
the row has ended or passed a limit, so ending a session waits for such a change under way.
Deactivating an account ends all its rows in the same transaction (`accounts.models.User.save`);
any change of the stored password ends all of them except, when the account changes its own
password other than by an emailed reset and the request keeps Django's session valid, the row of
the request making the change. Rows are ended before the account's row is written, so a change
holding a session can still take the account's row. Rows a browser abandoned stay open until they
pass a limit; they are closed as expired, and logged, when the account next signs in or its
sessions are ended. The rows are kept after they end. The limits are rows of `core.SessionLimit`,
one per audience, absent until first saved.

Passwords are checked by the validators in `AUTH_PASSWORD_VALIDATORS` (`accounts.passwords`),
which every form that sets one runs, and `setup_lab`, `changepassword` (replaced by
`accounts.password_command`, which saves the password alone) and the demonstration's seed. The
checks read what they compare when the password is checked, just before the save: the length
reads the second-factor rule and the account in one statement (`core.second_factor.requires`),
and the account's names are read again (`current_account`), so a page drawn under one rule or
name is checked against the ones in force then. A rule saved between that check and the save
applies from the next password (a strict xfail documents it). The form's guidance is drawn when
the page is, and drawn again from the length a check used, so a refusal and the guidance beside
it name the same length. The checks against common and expected passwords compare the whole
password and take time proportional to its length. A reset link's token also covers whether the
account is a shared demonstration account (`accounts.tokens`). allauth's sign-in limits and its
other counters live in the database cache `core.cache.SharedCache` (`CACHES`, the table
`lab_ops_cache` created by `core` migration 0007, outside the models so that reset_demo neither
reads nor erases it); allauth serialises each count with a lock entry added to the same table,
and the table's primary key makes that addition atomic across processes. Keys are HMACs, every
write removes expired entries and never a live one, and an entry lasts at least as long as asked.
Two allauth behaviours remain, documented with strict xfails: a completed second factor, and a
password reset, clear the failures counted for their address; and giving back an attempt removes
every attempt recorded at the same clock reading.

A row records the browser's `User-Agent` (printable, cut to 300 characters) and the client address
at sign-in, by the trusted proxy settings the sign-in limits use; a release still running while the
migration applies goes on inserting rows through the column's database default. Where you are
signed in (`accounts.session_list`) lists the account's rows that are open and inside both limits
by the database's clock, and the person ends one other row or every other row; a superuser ends
every row of an account from the account administration, with a reason (on their own account,
every row but the one in use). Each of these endings takes, before anything else, a
session-ending advisory lock for the account whose rows it ends and for the acting account, in key
order, then holds the acting account (`hold_actor`, which holds the acting session `FOR SHARE`).
Two sessions ending each other therefore take turns, and the second is refused because its own row
has ended, instead of each holding its own row and waiting for the other's. Signing in again in
the same browser takes the account's session-ending lock too. A save of a new password alone,
which takes no access gate exclusively and ends the rows before writing the account's row (an
access change locks the account's row first), takes the session-ending lock and then the access
gate shared, so it takes turns with the person's own endings and with an access change, but not
with the person's other changes. Every ending of rows (these, a deactivation, a new password, signing in again in
the same browser, Sign out, the cleanup of expired rows) locks all its rows in one statement, in
id order, waiting for a change under way that holds one, then decides each in a new statement of
the same transaction, so that what committed during the wait counts: a row that has passed a limit
by the database's clock then ends as expired, at the moment its limit passed; any other ends as
asked. One `account.sessions_ended` audit event names the rows ended as asked, never their browser
or address. Every other row open when the change is saved ends, including rows that signed in
after the page was drawn; the confirmation counts those by their sign-in time against the
database's clock when the page read the rows.

Marking a password as compromised (`accounts.compromised`) takes the session-ending locks of the
superuser and the account, holds the superuser (`hold_actor`), then locks the account's row
`FOR NO KEY UPDATE`, so a password saved with the whole account (setup, a command) has committed
or waits; it decides from that reading, including a keyed fingerprint of the stored password that
the page was drawn with (`drawn_password`, an HMAC under the deployment's secret key), records a
`CompromisedPassword` row with a copy of the stored hash, ends the account's rows
(`password_compromised`) and records one `account.password_marked_compromised` event without the
hash. A sign-in takes the same session-ending lock in `start_session`, so it either started before
the mark and is ended by it, or reads the mark: a sign-in whose steps, as allauth recorded them in
the browser's session, include only the password inserts its row already ended. An
open row of a marked account has therefore proved more than the password, and
`PasswordChangeMiddleware` (after `EnrolmentMiddleware`, which goes first) holds it to Choose a new
password; the mark is read in the same statement as the second factor's hold
(`accounts.enrolment.holds`). The middleware also checks the sign-in's recorded steps again at each
request, before either hold, and ends a marked account's session that proved only the password, as
a process of an earlier release could have opened one. `User.save` lifts the open mark in the same
transaction when a password is chosen (`set_password`, `_password` set), not when Django upgrades
a hash at sign-in. Such a save for a marked account, from a request acting through a session of
that account, first holds that session (`hold_acting_session`, after the locks a mark takes) and is
refused when it has ended, so a change checked against the old password before the mark cannot
lift it. `MarkedPasswordValidator` compares a new password with each mark's hash. All of this runs
in the application: a process of an earlier release, still serving during a deployment or after a
rollback, neither enforces nor lifts a mark (docs/operations.md).

Each account's sign-in history is a `SignInEvent` row per entry
([accounts/signin_history.py](../accounts/signin_history.py)): the kind (signed in, sign-in
refused, sign-in failed, too many failed attempts, re-authentication failed, signed out), the
factor a sign-in proved or the step an attempt failed at (`SignInFactor`), the session ending, the
session's id (not a foreign key: the session row is state, this is history), and the browser and
address as `accounts.sessions.reported_by` gives them. Triggers added by `accounts` migration 0009
write a row for each `AccountSession` inserted (signed in, or sign-in refused for a row inserted
already ended, which is how a marked password alone is refused) and for each row whose `ended_at`
is first set (signed out), with the session row's own times, ending, browser and address, in the
statement that starts or ends the session. Every path that starts or ends a session, including a
release still running while the migration applies, therefore leaves its entry in the same
transaction; such a release's sessions carry no `factor` (the column's database default is blank),
and their sign-ins show the factor as not recorded. `start_session` stores the factor on the row
from the steps allauth recorded in the browser's session (`sign_in_factor`: the last password or
emailed code and the second factor after it, re-authentications left out), read when allauth
completes the sign-in. The factor can also identify staff single sign-on or a passwordless
passkey. After the account's session-ending lock it closes the browser's earlier
session and the abandoned ones (ending one waits for a change under way that holds it), then
holds the account's row and reads it as held: an account deactivated while the sign-in was under
way starts its session ended (`Account deactivated`), refused. A row past a limit is
ended at the moment its limit passed, so its sign-out entry carries that time even when it is
written later. The application writes the other kinds, through `accounts.signin_history.record`:
`accounts.adapter` a password not accepted at sign-in (`authentication_failed`) or on
re-authentication (`reauthenticate`, which decides it), one refused by the failed sign-in limit
(`pre_authenticate`) and the right password or emailed code of a deactivated account
(`pre_login`, for the account it was accepted for); `accounts.signin_log` an emailed code that
was entered, or a second factor, not accepted, from allauth's signals;
`accounts.forms.RecordedLockout` a second factor refused by the limit before it was checked; the
two Change password forms a current password not accepted. `core.signing` writes a separate
`signing_refused` entry and `signing.refused` change event for an authenticated signing refusal.
A refusal by the sign-in limit is written
only when none for the same account, step and address was written in the last minute, under an
advisory lock for the account (`SIGN_IN_LOCKOUTS`), so that two at once take turns; the second
step has no request limit of its own. A password checked by `reauthenticate` belongs to the
account being re-authenticated (the adapter marks the check, not whoever is signed in). A wrong
password at sign-in, or one the limit refused, is recorded only for the one account its username
or email address names in any letter case (`accounts.signin_log.accounts_named`, the sign-in
log's match), and not at all when it names none or several; a wrong code, or one refused at the
code step, belongs to the account already identified there; a refused sign-in to the account
whose password or code was accepted. No history entry holds a submitted identifier, password or
code (allauth keeps the identifier typed among the sign-in's steps in the browser's session until
it signs out). The factor is read by `ClosedSignupAdapter.login` before Django signs the browser
in; a Django `login()` called otherwise records none, and `accounts.compromised` then reads the
browser's session with the same reader. A third trigger refuses `UPDATE` and `DELETE`
on `accounts_signinevent`; `reset_demo` empties it with `TRUNCATE`, which row triggers do not see,
and the account reference has no database constraint (`db_constraint=False`, `DO_NOTHING`): an
entry outlives its account, and writing one inside a session's start or end takes no lock on the
account's row. The table has no model permissions and no admin; the
page (`accounts.session_views.sign_in_history_page`) reads the account's own rows of the last 90
days by the database's clock, at most 100, newest first, with whether the account is a shared
demonstration account in the same statement (`signin_history.recent`), and hides the browser and
address of every row but the current session's for such an account. Where you are signed in reads
that flag with its sessions in the same way (`session_list.reading`).

What a person was typing is kept across a sign-out by a limit ([accounts/kept.py](../accounts/kept.py)).
A full-page form drawn with `{% form_page keep=... %}` carries a hidden token signed for its
account, its session row, the form's key and the names of the fields that may be kept: visible
fields a person types in or chooses from, ticked lists and an item list's quantity boxes
included, never a file, a hidden value such as a revision or one the form lists as holding patient
information, and a list fetched as one types only where the form names it in `kept_fetched` (the
chosen record's id, given back only while the field's own records still hold it); a form with more
than 200 such fields gets no token.
Once the page learns that its session has ended it sends what is typed with the token to
`account/session/keep/`, which needs no session and no CSRF token (the signed token is the proof)
and is not activity. A form posted after its session ended is kept from its post: when the
middleware refuses it, when a view sends it to sign in (with or without a referrer), and when its
CSRF check fails because the person signed in again in another tab. A copy is inserted, in one
statement by the clock when it runs, only when the token's row ended by a limit less than 24 hours
earlier, the account is active, no Sign out came after (an ending recorded by any release, or the
account's discard moment), no copy for that form already given back in that browser came from a
later session, and a typed field holds text; the request form's own fields are read again first,
under a share lock on the form that a change of its fields takes first, and only names that still
exist and hold no patient information are kept. Each copy records the kind of control each value
came from. The first copy for a row and form stands. Each copy is bound to the browser by the
digest of a value in a cookie of its own (`lab_ops_kept`), set with every page that draws such a
form and with every answer that held a copy; a page drawn for a browser without it derives the
value from its session row with a keyed hash, so every answer of that session sets the same value
in whatever order they arrive, and a shared account never hands one person's typing to another.
The cookie lasts as long as a page's token (48 hours). Not covered: in a browser that has no
cookie yet, answers of two different sign-ins arriving in either order leave one sign-in's value,
and a copy kept under the other is not given back; and if the cookie is deleted while two pages of
an ended session send their typing, each gets its own value and only one copy comes back (nothing
on the server can tell which answer the browser kept, and the cookie is HttpOnly). The same form drawn for the same account in that browser on a page opened
with GET (not a prefetch) is drawn with the newest eligible copy as its initial values, before
its fields render, so nothing depends on scripts; a ticked box takes a value only from a ticked
box and only the value a ticked box posts, one answer carries between one choice and several, a
date its input cannot hold (still being typed, or impossible) is handed to the date editor as text
(without scripts the page says it was not put back), and a choice no longer offered or a field no
longer on the form, also one left out when the copy was kept, is left as drawn, and the page says
so (also when nothing could be put back). The copies for that form are locked `FOR UPDATE SKIP LOCKED` and
emptied in a savepoint of the page's reading, so the opted-in pages draw inside a reading and a
page that fails rolls the take back: a page that finds the newest copy held by another page gives
nothing back (never an older copy), and one whose reading began before another committed the take
gets a serialization refusal, rolled back to the savepoint, and gives nothing back either. Discard is a link that opens the page again. A refused
save drawn again gives nothing back. Sign out, and Sign out arriving just after the session passed
a limit with its CSRF check passed, records the account's discard moment and removes its copies after taking a per-account
advisory lock that keeping takes shared, so no copy from an earlier session is inserted
afterwards. The scheduled job removes copies 24 hours after their session ended, skipping one a
page holds at that moment. Copies have no audit event and are never logged. The two addresses a
refused reply is drawn at (`desk:request-entry`, `portal:request-reply`) send a GET on to their
ticket with the list it was opened from, so signing in again from such a page opens the ticket;
the composer posts to an address that carries its queue.

The desk's new ticket keeps its own fields, the ticket form picker and the chosen ticket form's
fields as one copy (`accounts.kept.Parts`, key `staff-ticket`). Its marker is drawn in the category
section, so the htmx request that draws the section again for another category or form issues a
new token naming that form's fields; a section request never gives a copy back. The ticket form's
recheck names the picker as its chooser: a copy whose picker value is not the form whose fields the
token drew (the picker changed and the session ended before the section came back), or whose form
is gone, keeps none of that form's fields (Some required details are not known yet included) and
keeps the rest; without a chooser (the portal's request form page, which is the form's own) a copy
of a form that is gone is not kept. The page takes the copy before it draws anything (`take`), draws
the ticket's own fields from it (`draw`), decides the category, the organization and the ticket form
from what was drawn, as the section would (`request_forms.intake.slot`), and then works out the
marker and draws the copy in every part (`prepare` with the copy taken). The page is drawn in one
reading with the account read in it (the view is not atomic for the request; a save keeps the
request's transaction where the deployment sets ATOMIC_REQUESTS); when PostgreSQL refuses one of the ticket form's share locks
because the row changed after the reading began, the reading is rolled back, the take with it, and
drawn once more. The section is not drawn in one reading (nor in a request's transaction), so that
a change of a ticket form never waits for it: the slot reads the list of forms once, chooses from it,
reads the chosen form's definition after it, and draws that list (a form the definition shows
retired, moved or withdrawn is neither drawn nor listed, and the chosen form is labelled from its
definition, as read between two equal lists). A submission reads the list before and after its
picker and form in the same way, and a refused save is drawn again from that moment (the list, the
form and its category as read then, nothing read again), less a form removed since or not offered
to the request's organization, which the picker then names as the reason for No form. "Some
required details are not known yet" is kept only while the form would draw it. Not covered: a
setup change and its reversal both committed between two reads of one page (a form retired and
restored with other instructions) look like no change, so that page can show the list of one
moment with the instructions of the other; the next submit is checked against the current
definition as always. A refused save uses the current organization to rebuild the picker.
Staff can start with a category, but a form with a restricted catalog needs a known,
eligible organization before it appears. A change to the organization, site or contact
redraws the picker and keeps values for a form that stays eligible and selected.
When three readings in a row each see a setup change, the form is not drawn and the page
shows the last reading's list with the category as read at its start. A page drawn in its own
reading makes its small writes (the first What's new visit) once
the reading has ended, so a failure of such a write comes after a copy of kept typing was taken. A copy taken for a form grown past 200 fields since is still
drawn, with its notice, without a token. The new ticket is a dedicated form page in the shared form
dialog. A copy held for a form in the dialog makes signing in again open that form's own page: the
keep address answers, for each form sent, whether a copy is held, and the page sends
`data-vr-form-url` of the dialog's page as `next` for a form held; a form posted after its session
ended and kept from its post, from the dialog or from a page the browser does not name, is answered
with a sign-in that returns to the address it was posted to. An htmx request that finds the session
ended (401 `{"signed_in": false}`) no longer goes to sign in at once: the page sends what is typed
first, as at the end of its countdown, also when the element that asked has left the page by then
(the refusal, like the keep address for each form, says whether what that form sent is the copy
held: stored now, or the same answers from the same controls stored before, so another tab's copy
never lets this page go),
and it goes to the sign-in address the server gave when it has no dialog form of its own to return
to (only this site's sign-in page with a `next` on this site). While the dialog has a form
disabled for a request (taken as under way when it is sent, with each control's state from when it
was asked for), the page collects the controls the dialog disabled; while the dialog loads another
page over the form (Discard, a link) it collects nothing of that form; a chosen option disabled by
itself or its group is not collected, as the form would not send it. The kept notice comes from the request that stored
a copy and is not added while it already waits. Not covered: a copy of another form stored after
the sign-in page has shown the notice is announced again, and a repeated delivery whose first
answer was lost is not announced. Once a copy is held for the dialog's
form the dialog lets the page go without asking, and the composer only for its own copy; a refusal
leaves the dialog's question in place until then. An answer without `held` (an earlier release)
counts every form held only when its count covers them all. The dialog announces when it has set up its form (`vr:form-ready`), and the
page's script notes how the form was drawn then and after each htmx swap; a page that held unsent
text when it was drawn counts as unsent after the section is drawn again; Discard inside the dialog
loads the form again in place and puts the focus in its first text box. A Discard load that fails offers Try
again, which repeats it, asking first when the form was edited since; one that answers with no form
(Not found, or the record because the form is no longer offered) opens its address as a page. Not
covered: after a Discard load failed, a Close or a save that is then abandoned (Keep editing, a save
cancelled before it is sent) drops the focus rule, so Try again's form takes the dialog's own focus.

The nonconformance forms keep the revision they post
([nonconformance/views.py](../nonconformance/views.py)). A form that posts the revision of the
record it was drawn from names that hidden field in `kept_revision`; its token carries the revision
as drawn (on a refused save, as posted; a form whose revision is not a whole number gets no token),
and the copy keeps it (`KeptDraft.revision`). A page giving such a copy back draws that revision in
the field instead of the one it read, draws its token again with it, and says when the two differ,
so the save is checked against the record as it stood when the person typed and is refused as
changed since, with the typing kept, when the record changed after it. The copy's revision is drawn
whenever a copy is given back, also when nothing of it fits the form any more; a copy none of whose
answers can be drawn leaves the whole form as it starts (no emptied answer is put back unannounced).
Two deliveries of the same answers count as the same copy whether it was stored without a revision
or with 0. A copy that holds no revision (kept by the
previous release while both ran during an upgrade) is drawn with 0, which no record has, and its
token carries 0, so its save is refused, the page says the version is not known, and the typing can
be kept again. A revision is a whole number up to what the column stores. Each form is kept under a key naming the form and
its record (`nc-12-edit`, `nc-12-action-4-done`, `nc-12-link-3-remove`, `nc-from-ticket-7` with the
ticket's revision, `nc-new` with none). A form page opened with GET is drawn in one reading with the
account read in it and takes its copy before it decides what to draw: a copy typed against an
earlier revision is drawn like a form posted from an earlier reading, also where this reading no
longer allows the change or offers the form (a closed record, a finished action, a removed link, a
complaint whose record was opened or reviewed meanwhile), and the service answers its save; any
other copy is given back only where the form is drawn anyway. A page not drawn after all (a
redirect or a refusal) rolls the take back, so the copy waits for a later visit. A POST is not drawn
in a reading: its service takes its own locks.

## Optional modules

An optional module's switch lives in `core.modules`. Its pages and reads start from selectors
that answer 404 while it is off, and menu and page links check the same switch. Each write holds
a shared lock on the switch, so turning a module off waits for writes already under way. A
module's records stay in place while it is off. [Optional modules](../core/modules.py)

### Change control

The `documents.changes` package uses the Controlled documents switch and deployment-wide access
for active human supervisors and administrators. The same check gates pages, choices, services
and the shared record history. An optional origin refers to an eligible CAPA action. Creating a
change rechecks that action under the CAPA authorization and locks. The origin is fixed on the
change, and the CAPA action retains its own lifecycle.

The record holds the lifecycle revision. Draft edits append a full plan and its document and
training rows. The approval service locks the record, binds the named approver's sign-off to the
plan and the reviewed history boundary, and commits the transition with the audit and history
entries. Optional independence checks the creator and every plan author. Approval preserves the
plan, including its document identity snapshots and training topic text. Closure rechecks the
effective date, the approval and the eligible versions and training revisions shown at review.
It saves evidence references in the same transaction as the transition. PostgreSQL guards the
history, the lifecycle and the ability to attach evidence. The history projection includes
planned topic wording and shows training evidence only while Training records is on. The change
detail links to the CAPA origin when the module and the reader's access allow it.

### Privacy records

Privacy records builds on ordinary staff ticket access, which checks team and location scope.
The privacy intake preset adds a separate patient-information check to the desk ticket itself.
That check applies to existing tickets even while the privacy pages are off. Neither emergency
access nor approval or task assignment can expand privacy scope. Configuration is limited to
administrators, and incidents also require supervisor access. Standalone incidents require
unrestricted regional access.

Request and check corrections, disclosure corrections and incident revisions append attributed
records. Privacy services recheck the switch, actor and relevant ticket or record revision,
and commit with metadata-only audit events. Identity and authority checks can reference one
logged contact on their ticket. A disclosure accounting is scoped to an exact current
person-record link and current entries on authorized tickets. Incident references to corrective
work follow that module's switch and the linked record's access.

Audit review applies current privacy scope to changes, access rows, filter choices, exports and
People counts. Private record events need the current module and access to the underlying
record, including checks and disclosures on ordinary tickets. Existing private desk tickets
remain subject to their grant and ordinary scope. See [privacy permissions](../privacy/permissions.py)
and [audit review sources](../audit_review/sources.py).

### Management reviews

The register, mutation services and record history share a gate for active human supervisors
and administrators with access to every region. The current assignee can read and complete an
action within its own boundary. Keep review fields and revision details out of assignee responses,
including forms and history exports. Aggregate reads use the current authorization and a consistent
database snapshot. Live counts and source identifiers stay outside the saved record and its history.
[Access selectors](../management_reviews/selectors.py)
[Review services](../management_reviews/services.py)
[Live counts](../management_reviews/summary.py)

### Software validation

The software system revision serializes changes to the version, plan, results and
decisions. Approval binds a particular plan revision to its requirements and evidence.
Coverage is computed from that plan and the current results. Corrections preserve the
original result. The release proposal binds both signers to the same set of facts and
file checksums. A change before confirmation requires another proposal.

The evidence package is built for one approved version, including its original signatures.
The archive contains a manifest for checking its files. A new evaluation can reuse the
previous plan without inheriting its approval. Review dates use the organization’s day.
The document and nonconformance modules have separate switches. Hiding a linked module
never erases its history.

### Recurring checklists

Checklist access requires an active staff account and the module switch. Supervisors and
administrators with access to every region manage templates and see every run. Other staff
see their own runs and runs assigned to their active teams. Due, record history and exports
use current checklist scope. Performing laboratory identifies the work and the document link
uses current controlled-document access. Neither the document contents nor linked follow-up
details enter the signed record.

Templates are fixed at creation and may be retired once. Generation uses the deployment's
calendar day and the original first date as the schedule's anchor. Bounded catch-up and
uniqueness by template and due date allow scheduler retries without duplicate runs.
The scheduler records created runs under the scheduled jobs account. Turning the module off
pauses generation, and retirement stops a template's future generation.

Run mutations recheck current access and the submitted revision under locks. Result entries
are append-only and the latest entry per item supplies the current outcome. Sign-off binds the
previewed facts and signing policy in the same transaction as the run change and its history.
Canceling or signing closes result entry. Follow-up rechecks the current failed entry in the
same transaction that opens the target and records the link. The target remains subject to its
own module and visibility rules. General audit events use references without checklist text.

[Checklist services](../checklists/services.py) [Run generation](../checklists/schedule.py)
[Run signing](../checklists/signing.py) [Follow-up](../checklists/followups.py)

### Client onboarding checklists

Client onboarding uses the Checklists switch and the staff client directory's current
organization scope. Client managers can read and manage runs in that scope. Other active
staff must also have a current assignment on the run to read it and can only record or correct
their own steps. The run, its record history and exports, and the assigned work in Due all
use current access. A run contains a client organization reference and its own administrative
steps. Portal accounts and machine callers have no access.

A manager starts the run explicitly for an active client organization. The title, purpose
and ordered step definitions are fixed at creation. Each step has a date, an active assignee
with current organization access at assignment, and an optional result until closure. Managers can
change pending assignments. Finishing requires all results, and cancellation requires a
reason. Closed runs retain their recorded state. Deactivating the client blocks new runs.

Writes recheck the module, current access and the expected revision under locks. Creation
uses the client revision and subsequent changes use the run revision. A transaction records
the new state with its attributable audit event and history snapshot. Corrections and
reassignment keep the earlier values and the stated reason. Initial definitions and
closed records are protected by database invariants.

[Onboarding selectors](../checklists/onboarding/selectors.py)
[Onboarding services](../checklists/onboarding/services.py)
[Onboarding history](../checklists/onboarding/history.py)

### Equipment register

The Equipment switch gates the register, event forms, record history and dated work. Active
human staff can read the register across performing laboratories. Supervisors and administrators
need access to every region to register, edit or retire equipment. The current custodian can
record and correct events on their assigned equipment, as can staff who manage the register.
An equipment record's performing laboratory identifies the equipment independently of access.

Writes recheck the module, actor, access and record revision under locks. PostgreSQL protects
equipment and event identity and retention. Equipment and event changes commit with the
attributed history. Event order is independent for calibration and maintenance. Each new
event sets or clears the current date for its type. A correction can change the current date
only when it changes the latest event's next date and the stored due date still matches the
previous next date on that event. Other corrections preserve the current date.

Link changes belong to the nonconformance's revision and history and use its current work
permissions. Both modules must be on to see or change the links. Link changes recheck both
switches under locks. An existing link survives equipment retirement. The history projects
equipment link changes only while both modules are on.

[Equipment selectors](../equipment/selectors.py)
[Equipment services](../equipment/services.py)
[Equipment history](../equipment/history.py)

### Service disruptions and continuity exercises

The Service disruptions switch gates both registers at `/continuity/`, their record histories,
and links on staff notices. They use the client notice manager audience, active human staff
supervisors and administrators with access to every region. The same scope applies to lists,
forms, notice choices, history and exports. The client portal reads notices independently
of the registers.

A disruption can reference a previously posted notice, regardless of its current status.
It keeps its own identity and timeline, and notice actions stay in `client_notices`. The
laboratory time zone governs entry and display of disruption times and the current date for
exercise forms. Disruption status is derived from the presence of an end time.

Mutations recheck access, the switch and any notice reference inside the write transaction.
Updates check the record revision under lock. Each save commits the current record with its
attributed history and an audit event. The general audit event carries record and revision
metadata. The record history retains the details and correction reasons. PostgreSQL protects
record identity and requires a corresponding history revision for each write. Audit review
applies current module and manager access to changes, counts, exports and saved action filters.

[Continuity selectors](../continuity/selectors.py)
[Continuity services](../continuity/services.py)
[Continuity history](../continuity/history.py)

### Suppliers and referral laboratories

The Suppliers and agreements switch gates the supplier register and its agreements, including
history, exports and file downloads. Active human supervisors and administrators with access to
every region can read and manage suppliers. A supplier belongs to the deployment. Its register
number is stable across approval changes, evaluations and retirement. Retirement blocks new
agreements on that supplier. Existing agreements follow their own end state.

An agreement belongs to exactly one supplier or client organization for its lifetime. The
service checks the parent revision when adding an agreement and the agreement revision on
subsequent writes. Transactions recheck access and state under locks and store the change with
its attributed audit event and history snapshot. PostgreSQL protects record identity, revisions
and file history. New uploads pass through attachment inspection. Each accepted version has
its own digest, and downloading any version rechecks current access and file integrity.

[Register services](../agreements/suppliers.py) [Agreement services](../agreements/services.py)
[File downloads](../agreements/evidence.py)

### Client agreements and their review

Client agreements use the same switch and the staff client directory's current organization
scope. Within that scope, staff client managers manage agreements and current named reviewers
can read their assignments and record outcomes. A manager who is the named reviewer can record
the outcome under that same rule. History, exports and downloads require current access to the
agreement. Portal and machine accounts have no access.

Creation requires an active organization, an eligible reviewer, a due date and an inspected
file. Deactivating the client blocks creation. Explicit ending closes an agreement. The term
dates and the review outcome are recorded separately from that action. Each stored review
keeps its reviewer, review date, outcome and note, the file version and any next due date.
Record history retains the attributed changes, and general audit events use record metadata.
Due and reminders follow current reviewer and agreement access.

[Agreement selectors](../agreements/selectors.py) [Agreement history](../agreements/history.py)

## Ticket queues and split view

`desk.queues.queue_counts` counts the system queues and the reader's visible saved views
together. It starts with the same scoped queryset as the list. A saved choice is checked
against its allowed keys in the statement. A stale choice contributes zero. Counts use the
same reading time as the list, including its service clocks. Counts are refreshed with the
list, so leaving the page open issues no polling requests.

The pane uses the ticket detail view. Its request records an opening just as a full-page
request does. The highlighted row stays in the browser. A saved preference enables each
of the pane and the shortcuts. The open ticket travels in the list address, and the
conversation uses the ticket revision shown. A form refused after another person's save
keeps its input. After an accepted change the list is read again through the current
account's filters. The portal keeps its own in-page section links.

## Dashboards

The Dashboard's pages are declared in `core.dashboards`: each dashboard with who sees it, the
modules it needs and its rows, and each row with the list it opens, the filters it opens it with
and that list's own query (the `*_query` function the list's page passes to
`core.lists.list_response`). A row is counted through `core.lists.list_rows`, the filter form and
the narrowing the list's page runs, so a figure cannot be scoped or filtered differently from its
list. Its count, its parts and its oldest come from one aggregate statement, after the scope
helpers' own reads of the account's roles and of the module's switch. The page is counted in one
reading (`one_reading`, `reading_account`) as at one moment, the one it shows: the ticket rows
read their service clocks at it (`desk.lists.list_query(user, now=...)`), the dated rows count by
the organization's day of it for organization-wide dates and the performing laboratory's day
for local ticket ages and waits. The page's timestamps use the reader's display zone. Each row is counted inside a savepoint: a row that fails, in what it declares to count
or in its query, is rolled back alone and shown as not counted, and the log keeps the row's key
and the error's class, never the database's message. A row's or a dashboard's audience is
decided from the page's reading alone (the account's roles, the switches): a check that tries to
query is refused before its statement is sent, so it cannot fail in the database and spoil the
reading for the rows after it. One whose check fails is left out, logged the same way: nobody is
shown a row on a guess, and an address that
names a dashboard left out, or the Dashboard of an account left with none, answers Not found. A list's own page
likewise reads one moment, or one laboratory day, for everything on it that depends on the time:
the ticket list for its view picker's counts and its table, the two action lists for their
Overdue view and their due pills. Nothing is cached, and the response is marked not to be
stored. A worker of an earlier release, still serving during a deployment or after a code
rollback, draws its own dashboard and does not know the filters this one opens its lists with
(Our answer, Waiting on client since before, No decision recorded, Mine, response overdue): a
row's link answered by such a worker is refused as an invalid filter or opens the list without
that filter, until every worker runs this release.

The dashboard reading also captures staff capabilities, lead memberships and whether the
account owns an active organization. Audience checks use this snapshot. Additional panels
share the reading and have their own savepoint. Team and member totals use grouped queries.
Desk performance groups clocks and status events by laboratory week. A drill-down from event
counts returns distinct tickets. Portal queues use the account's own ticket opening records
and the portal ticket scope. An opening by another account never clears a reply.

Apply core migration 0014 before replacing the application workers. It adds the complaint
interval to the same settings record, with a starting value of five days. A rollback drops
the interval but keeps the audit events.

The dashboards' settings are one row (`core.DashboardSettings`, id 1), written the first time an
administrator saves them and never by a migration. A save
(`core.dashboard_settings.save_settings`) holds the acting account first (`accounts.acting`),
then takes the advisory lock `(19567, 0)` and the row, checks the role as the account is held and
the revision the form showed, and commits the change with its audit event
(`lab.dashboard_settings_changed`). [Dashboards](../core/dashboards.py)

## Record history

[History adapters](../core/history.py) explicitly register the records and fields available to the
shared reader. Each adapter checks the current account, enabled module and record scope. A reader
receives the authorized projection before a diff, comparison or export is made. An adapter can
also hide events whose linked records are out of scope. Ticket form history uses its existing
[immutable answer rows and audit events](../request_forms/record_history.py) as the source.
It checks ordinary staff access and omits fields marked as patient information at capture or now.
The adapter also reads staff approval signatures by their immutable decision links, verifies the
expected decision and sign-off together, and blocks export on missing or invalid evidence.

The domain service tracks the record under its existing write lock and commits the mutation, its
attributed audit events, any sign-offs and the new `RecordRevision` together. The revision indexes
those event and signature IDs and stores the actor's display name, the reason and the before and
after differences of allowlisted fields. A change without an event or a required reason fails the
transaction. A reason is stored as text. Edits to a saved suggestion cannot revise that history.
PostgreSQL refuses updates or deletions of `RecordRevision` rows. Existing records keep any
available legacy events, with only the values recorded in those events that the reader may see.
The first indexed edit takes its baseline under the record lock so comparisons can replay from
known values. The page reports incomplete history where the available data has gaps.

Signing forms on covered records bind an opaque history marker to the record the signer reviewed.
The preview starts after the latest applicable verified signature with a recorded revision. The
service rechecks the marker with the record locked before signing, in addition to the workflow's
existing signature checks. An export rechecks the same read permissions, verifies the available
signatures and commits a separate `record_history.exported` audit event containing the format and
SHA-256 of the rendered output before serving the file. Export events leave the signing marker
and revision sequence unchanged. [History views](../core/record_history_views.py)

## Sign-offs and controlled documents

`core.signoffs.sign` writes one person's signature on one record. The record type and id bind it
to the module's record. The meaning is Approved, Reviewed, Acknowledged, Verified or Rejected.
The canonical JSON includes the signed facts, record identity, meaning, signer's id, printed
name, username and roles, and the timestamp in UTC. It is stored with a SHA-256 checksum.
`intact` compares that checksum and the signature columns with the JSON. A module can also
check how the sign-off is linked to its own record or revision. The database trigger
`sign_off_immutable` (migration `core.0012`) refuses updates and deletions.

Original sign-offs use version 1. They keep the original unversioned JSON and checksum.
Version 2 adds the signature kind, the record and policy revisions, the signing origin, the
kinds of credentials checked and the session's sign-in method. Real web signatures record
username and password, with an authenticator code when required. Offline seeds and tests can
write internal signatures with no credential evidence. The internal path is unavailable in
HTTP requests. Migration `core.0017` gives old inserts version 1 defaults and adds a database
constraint for the two formats.

`core.signing_forms.SigningForm` checks fresh credentials in a short transaction before the
module's mutation. `core.signing` checks the current staff account's username and password,
and optionally its authenticator app code, against the revision of the signing policy on the form.
The per-account `SigningAttempts` row serializes wrong credentials and starts a signing pause
at the configured limit. It resets on successful verification or after the pause. Refusals
record one `signing_refused` sign-in event and one `signing.refused` change event per authenticated
request. A stale or ineligible request records the refusal without adding to the credential
counter. The history stores no submitted credentials.

The check issues a proof used once in that request. The module holds its acting account and
record under its usual locks, checks eligibility and the revision or facts shown, and passes the
proof to `sign`. The signing service checks the policy revision again and binds the proof to the
request, session, signer, signature kind and current credential state. Signature, record link,
state transition and audit event commit together. Signing refusals from the record service
are written after its transaction rolls back. A shared advisory lock orders signing policy reads
against a policy save, which requires the administrator role, confirmation, a reason and the
expected policy revision. A changed policy records `lab.signing_policy_changed`.

Each workflow passes the people who contributed to the signed work. The policy can require a
signer outside that set. The starting policy covers document decisions, CAPA plan decisions and
closing, CAPA action verification decisions and internal audit reports. Existing role, capability,
scope and workflow checks still apply, including the disqualification of a CAPA owner from closing,
of an action's assignee and finisher from verification, and of a named audit manager from report
approval. Audit and access reviews have no separate preparer.

A ticket staff approval pins the template step’s optional signature flag on the ticket’s slot.
[Approval decisions](../approvals/workflow.py) use the same locked transition for signed and
unsigned steps. A signed transition rechecks access, the current attempt and ticket revision, the
current signing policy and the [review boundary](../approvals/signing.py) of the form answers.
When required by policy, independence excludes the ticket creator and all ticket form answer
authors, including those whose answers were superseded, cleared or withheld.
The sign-off binds the attempt, pinned step, decision and displayed revision to evidence of the
disclosed answers without storing raw answer values or signing credentials in the payload.
The optional link from the immutable approval ending is written with the decision and its audit
event. The PostgreSQL trigger `approval_end_signature` requires a matching sign-off on a signed
staff decision and rejects signature links on other endings. The shared checks include these
sign-offs and the trigger. Existing unsigned decisions keep their original evidence.

The `documents` app is the optional module `documents`. A `Document` holds the laboratory's number
(unique ignoring case), title, type, owner team, its retirement (day, who and why, set once) and a
`revision`. A `Version` holds one upload: its label (unique within the document, ignoring case,
among versions not withdrawn), change summary and the file's inspected facts, a stored state
(`draft`, `in_review`, `approved`, `withdrawn`), and who did each step and when: sent for approval,
the approval or signed return (one-to-one links to `SignOff`), withdrawal with a reason, the effective date and
the retirement day. The bytes are in `VersionFile`, a table of their own, so no query on versions
loads them. `Version.status(today)` works out Approved, Approved effective later, Effective and
Retired from the dates by the deployment's calendar, so no job runs on the day. Partial unique
constraints keep one version on its way per document (`document_one_open_version`: a draft, one in
review or one approved without a date; the services also count one approved for a later day) and
one version with an effective date and no retirement day (`document_one_unretired_version`); the
next effective date, or the document's retirement, sets that version's retirement day. Triggers
from documents migration 0001 refuse deleting a document, a version or a file; changing a
document's number, type or creator, or its retirement once set; changing a version's file, label,
change summary or uploader; changing a withdrawn version; going back a step (from approved to
anything but withdrawn, from in review to draft); changing a step once recorded; and changing a
file's bytes. Reversing the migration is refused while a document exists.

`Version.needs_reading` records whether people need to read the version: true or false for every
version uploaded since documents migration 0003, null for one uploaded before (shown as Not
recorded: uploaded before this was asked; nothing is presumed for it). `services.add_version` takes
it as a boolean, yes by default, and the upload form records yes unless No new reading needed is
chosen, a form sent without the question included. The migration adds the column without a
default, so earlier rows stay null, and then gives it the database default true for later inserts:
a worker of the previous release, still serving during a deployment or after a code rollback,
leaves the column out and uploads a version that people need to read instead of failing. Its
trigger `document_version_reading` refuses a version inserted with null and any change to the
answer, and refuses an approval whose sign-off's signed version facts carry another answer than the
version's, or carry none for a version that needs no new reading. A worker of the previous release
signs without the answer: it can still approve a version that people need to read (that approval's
signed facts leave the answer out), and its approval of a version that needs no new reading is
refused, so that request fails and nothing is saved; the approval succeeds on the new release.
Reversing the migration is refused once any version has an answer. The answer is in the
`document.version_added` event's values when this release uploads the version, and in what this
release's approver signs. The history's Version uploaded line names the event's answer, or, for an
event the previous release wrote without it, the version's recorded answer, which is set when the
row is inserted and never changes. An upload form drawn by this release and sent to the previous
one during a deployment records yes whatever it chose (the previous release does not read the
field and the column's default applies): this fails towards asking people to read, this release's
document page shows the answer recorded (the previous release's pages do not show it), and the
upload help tells the supervisor to check it once the upgrade has finished and to upload again
when it is not their choice
(`documents/tests/test_review_master_list_round2_workers.py`, a strict xfail).

Periodic review adds `Document.review_months` (null for no review period, otherwise 1 to 60 by the
check constraint `document_review_months`) and the `Review` model: the document, the version, the
outcome (`no_change` or `revision_needed`), a note that the check constraint
`document_review_revision_noted` requires for a revision, `reviewed_on` (the laboratory's date at
the decision) and a one-to-one link to its `SignOff`. Documents migration 0002 adds the column, the
table and two triggers: `document_review_immutable` refuses `UPDATE` and `DELETE`
(`prevent_record_mutation`), and `document_review_insert` accepts a row only for a version of its
own document, the document with no retirement day, the version approved and in effect on
`reviewed_on`, and a sign-off of record type `documents.version` for that version with the meaning
`reviewed` whose signed `record.review` outcome and note equal the row's. Reversing the migration is
refused while a review or a review period exists. Nothing about the next review is stored:
`selectors.with_review`, applied after `with_current`, works it out in SQL on each reading as the
review period after the later of the version in effect's effective date and its latest review that
found no change needed (`PlusMonths`, PostgreSQL's date plus a month interval, so 31 January plus one
month is the last day of February; `services.add_months` is the same in Python). It is null without
a period, without a version in effect or once `retired_on` is set. `review_code` gives the state on
the laboratory's today: `revision_needed` when the latest review of the version in effect found one,
whatever the date; then `overdue`, `due` (within `services.REVIEW_DUE_DAYS`, 30) or `not_due`;
`review_rank` sorts the list's Next review column with undated documents last, and `review_due`
is the list's Review due view. `services.set_review_period` (supervisors, with a reason, records
`document.review_period_set`) and `services.review_version` (approvers of the type) refuse a
document with a retirement day. `review_version` takes its locks in the same order as
`approve_version`: the acting account, the module's switch, then the document; it then reads the
signer again (both services do, so a name committed while they waited for the document is the name
compared and signed), checks the capability, the revision and that the version
is in effect today (`review_refusal`), and signs with the meaning Reviewed over
`services.review_facts` (the document's id, number, title and type; the version's id, label,
effective date and file checksum, size and type; the outcome, the note and the review period).
`reviewed_on` is the laboratory's day of the signature's time, and `review_refusal` is asked again
for that day, so a review signed just after midnight is of that day's version or is refused with
its signature undone. It then writes the review, advances the revision and records
`document.reviewed` with coded values and the sign-off's id, meaning, roles, time and checksum,
never the note. No scheduled job runs and no setting is added.

Every change goes through `documents.services` in one transaction, which takes its locks in one
order: the acting account first (`hold_actor`), deciding from the account as held; then the
module's switch, shared (`core.modules.lock_enabled`), so turning the module off waits for changes
under way and refuses later ones; then the document's row, and a version's row after it. The
document's `revision` advances with every change to the document or any of its versions, and each
form posts the revision its page showed, so it is the stale-edit check of every form of the
document's page: a different revision is refused with the input kept and the form drawn again as
the document now stands. A title changed after the approval form was drawn therefore refuses the
signing. Each change records a `document.*` audit event on the document with the values before
and after. A file's name never reaches an event. Both approval and signed return use the shared
proof and the current approval eligibility. They sign `services.signed_facts` covering the document's number, title and type, and the version's label, change
summary, `needs_reading` (null for a version uploaded before it was asked) and file checksum, size
and type, so the answer is part of the checksummed content of every approval this release signs
(see `Version.needs_reading` above for a worker of the previous release). A signed return adds
the reason and sets the version Withdrawn in the same transaction. Migration `documents.0006`
checks that its linked rejection is for that version and matches the withdrawal metadata and
file. An administrative withdrawal records an audit event and has no rejection link.

Reads start from `documents.selectors`. `staff_documents` needs the module on (404 otherwise, for
every audience) and a laboratory role (403 for a signed-in account without one). Every staff role reads every document and its version in effect; supervisors and
holders of the approval capability for the document's type read every version
(`reads_every_version`), and `readable_version` answers 404 for any other version, its download
included. A page, and a form opened with GET, is drawn in one reading with the account read in it
(`core.concurrency.one_reading`) on one laboratory day (`services.one_day`: every
`laboratory_today()` inside answers the day the drawing started on), so its facts, its controls and
the revision its forms post come from one moment; the list's count and rows too. A form refused and
drawn again reads the document, and what the form shows of it, in a new reading and posts that
reading's revision. A signing drawn from an earlier revision, of a version whose state no longer allows it, or
showing other facts or another signer's name than it would now (`shown_digest`), is refused before
its credentials are checked. The service rechecks under the record lock and refuses changes
committed during the credential check. The download serves the stored bytes as an attachment under a generated name (the
document's number and the version's label), with the type decided at upload, `nosniff`, a sandboxing
content security policy and no caching.

The master list (`views.master_list`, `documents:master-list`, GET only, never cached) reads in one
reading on one laboratory day, like the list, and both start from `views._listed`:
`staff_documents` with `with_current`, `with_review` and `selectors.with_approval`, which adds the
version in effect's approval as signed (`current_approver`, the sign-off's `signer_name`, and
`current_approved_on`, the laboratory's day of its `signed_at`, whatever zone a request has
activated). The list's export button carries only the filter form's fields
(`views._filter_query`), never its page, page size or sort; the export validates them with
`DocumentFilter`, applies the list's search, filters and Show view (`views._refine`) and orders by
number and id. A filter the form refuses redirects to the list with the same query, which shows the
error. It reads at most `EXPORT_LIMIT` (10,000) plus one rows; more redirects to the list with an
error message. The CSV (UTF-8 with a byte order mark) holds only what every staff role reads: the
version in effect, its approval, the review period, the latest review's day and outcome of that
version (never its note), the next review and its state, and the retirement day; Status never says
a version is in review. Free-text cells that start with a character in `views.CELL_STARTS`
(`dataimport.importing.FORMULA_STARTS` and a line feed), also after leading spaces or other white
space (any but a tab, carriage return or line feed, which are among those characters), get an
apostrophe in front. The file name's stamp is the time the export starts, in the
deployment's zone, and the rows are read on that moment's laboratory day (`services.one_day(day)`),
so an export that passes midnight names the day of its rows. The list shows the same approval and last review as hidden columns; the grid's
version is 2, so layouts saved for version 1 are not applied.

Reading (`documents.reading`, its pages in `documents.reading_views`) adds two models in
documents migration 0004. A `ReadingAssignment` names a document and exactly one of a person, a
team or a laboratory role (`role`, one of `accounts.roles.ROLES` by its fixed name, "" otherwise;
added by migration 0005), checked by `document_reading_one_target`, with who added it and when, and
its removal (who, when and a reason, all or none: `document_reading_removal_complete`); partial
unique constraints allow one active assignment per document and person, per document and team and
per document and role (`document_reading_role_once`). A `ReadingRequest` asks one
person to read one version from a laboratory day `asked_on`, once per version and person
(`document_reading_request_once`), and holds the acknowledgement: `acknowledged_at` and a one-to-one
`sign_off`, both or neither. Team membership and role membership are read at each moment, never
copied: who is assigned now (`assigned_people`, `assigned_now`) is the people named plus the members
of assigned teams plus the accounts in the `Group` of an assigned role. Only that group counts: the
Administrator role, which `accounts.roles.has_role` lets do the operational roles' work elsewhere,
does not make its holders holders of those roles here.

Requests are written at the moments that decide them, in the transaction of the change, so no job
runs on the day a version takes effect. `services.schedule_version` calls `ask_on_schedule` once
the effective date is saved: everyone assigned then, from that day. `assign` asks everyone assigned
after the new assignment, and `teams.services.add_member` calls `ask_team_member` once the
membership is saved (the module's switch is not read there, so the requests exist when the module is
switched on again): each person to read the version in effect from today and the version due to
take effect from its day (`_versions_to_ask`). A role given is caught by an `m2m_changed` receiver
on `User.groups.through` (`_on_roles_given`, connected in `DocumentsConfig.ready`), so every change
that writes a role membership through Django (the account administration page, a new account,
`setup_lab`, the demonstration seed) calls `ask_role_holders` once the membership is written, from
either side of the relation. Its actor is the account's `changed_by`, which the account
administration sets; without one, each account given the role is the actor of its own requests,
with the event's reason `ROLE_GIVEN_WITHOUT_ACTOR` ("Role given; no actor was recorded on the
change"). Only a membership written is caught: a path that bypasses the relation's manager
(`queryset.update`, raw SQL), or a group that comes to bear a role's name after the role's own group
was deleted (the role group page refuses renaming a built-in role group, and `setup_lab` creates a
missing one empty), asks nobody until the next assignment or effective date reads who holds the
role. `_ask` leaves out those already asked and, for a
version with `needs_reading` false, those excused (`_excused`): people with an acknowledged request
on a version in `_chain`, the versions it follows back to the last one that needed reading, by
effective date. It bulk-creates the rest and records `document.reading_asked` on the document with
the version, the people, the day and what caused it (for a role given, `because: role` and the
roles). Nothing is asked for a document with
`retired_on` set. Each writer takes the transaction-scoped advisory lock `AUDIENCE_LOCK`
(`hold_audience`, `pg_advisory_xact_lock`) after writing its own rows (the assignment, the
membership, the effective date; a role given takes it before its role membership, below) and
before
reading the other side (who is assigned, which versions are in effect or due). Two such changes at the same moment are then ordered by the lock, and the
second, at READ COMMITTED, sees what the first committed, so an assignment, a member added to an
assigned team, a role given and an effective date set together each ask the people the others add. Django's
foreign keys are checked when the transaction commits, so a writer must not need, after taking the
lock, a row another writer holds while it waits for the lock. Each writer therefore takes its locks
in one order: the acting account (`hold_actor`), then who is assigned (a team FOR SHARE, which a
member being added, who holds the team FOR UPDATE, and an edit of the team wait for or make wait;
a person as a ticket's assignee is held, the account FOR NO KEY UPDATE and the role memberships FOR
KEY SHARE; a role holds nothing, since its name never changes), then the document, then the lock. Adding a team member (`teams.services.add_member`)
holds the acting account, then the member as a ticket's assignment holds its assignee and in the
same order (before the team), then the team FOR UPDATE; it writes the membership, takes the lock and
reads each document assigned to the team in turn without holding it (`ask_team_member`): a document
retired, an assignment removed or a version acknowledged by the member at that moment may be read
on either side of that change, document by document, and the request then shows as it stands
(Lapsed, No longer assigned, or asked although that acknowledgement excused them). Giving a role
takes the lock before the role membership is written (the receiver's `pre_add`), so two changes
giving one account one role (the account page and `setup_lab`, say) never each hold what the other
waits for, the membership's unique entry and the lock. Whether a group is a role is read from its
name as stored, not from the instance the caller loaded, with the group's row held FOR SHARE until
the change commits (`accounts.setup.held_role_names`): a rename on the role group page committed
before is read and one started meanwhile waits, so the name cannot change between the lock and the
request. A group that is not a role takes no lock on who is asked. The groups' rows come before
that lock: a change that names an account's groups (the account page, `setup_lab`) holds every
group it names, those the account holds and those it adds, FOR SHARE in one reading in id order
before it writes a membership, after the account's access gate when the account already exists,
and each later reading of them in that change (the receiver's, the audit's) finds them held.
Known limit: a transaction that holds a group's row for a change (a rename or a permission
edit) and then takes an account's gate or gives a role, or that holds several groups' rows in
another order, can deadlock with these; PostgreSQL then refuses one of the two, which changes
nothing and can be done again. Once the membership is written, the receiver asks for each document
assigned to those roles in turn without holding it (`ask_role_holders`), with the same limits as
`ask_team_member`, reading the laboratory day once for everyone the change names. A change
that holds the account's row more strongly than FOR NO KEY UPDATE before giving it a role must take
the lock first. The account administration page does: when its save gives a laboratory role, its
form check (`accounts.admin.AccessRules._check_drawn`) holds the rows of the groups the account
holds and the groups posted (one reading in id order) and takes `hold_audience` right after locking
the account's row FOR NO KEY UPDATE and before the save updates the row, because a writer holding the
lock that asks this person checks its requests' foreign key to the account at COMMIT (FOR KEY
SHARE), which the row's update (FOR UPDATE strength: the save names unique columns and the table has
an update trigger) would make wait while this save waited for the lock. Known limit: the page
reads which of the groups it adds are roles when its form is checked, and holds no group's row
then unless one of them is a role (a save adding only custom groups holds their rows once it names
its groups, after the account's row is updated), so a group renamed to a role's name after that
check, which needs the role's own group deleted first, is seen as a role only when its membership
is written; the lock is then taken after the account's row was updated, and a change asking that
person at that moment can end with PostgreSQL refusing one of the two as a deadlock, which changes
nothing and can be done again. The request's
own row is taken FOR UPDATE alone (`of`), so acknowledging never locks the document more strongly
than FOR SHARE.

`acknowledge` holds the acting account first, then the module's switch, then the document's row FOR
SHARE (`jobs.locks.share_lock`), so acknowledgements go side by side while an effective date or a
retirement, which lock the document FOR UPDATE, waits for them and they for it; then the request FOR
UPDATE. It reads the signer again and checks the laboratory role,
`acknowledge_refusal` (acknowledged already, not in effect yet or asked from a later day, no longer
in effect) and the form's `shown_digest` of `reading_facts` (the document's id, number, title and
type; the version's id, label, effective date and file checksum, size and type) with the signer's
name, then signs with the meaning Acknowledged and record type `documents.reading` for the request.
`acknowledge_refusal` is asked again for the laboratory day of the signature's time, so a signing
that passes midnight onto a day the version is no longer in effect is undone. It records
`document.reading_acknowledged` on the request. An acknowledgement does not advance the document's
revision, so it never makes a supervisor's open form stale. `remove_assignment` sets the removal,
advances the revision and records `document.reading_unassigned`; the requests stay as written.

Where a request stands is worked out on each reading (`request_status`, after `with_standing`
annotates whether the document is assigned now to the person and whether they are an active staff
account with a laboratory role): Acknowledged; Lapsed once the version's `retired_on` has come;
No longer assigned; Asked from a later day; otherwise Not yet acknowledged. `to_read` and the To
read tab's default view list the requests not acknowledged, of a version in effect, asked from today
or earlier, still assigned. `version_reading` and its CSV (`version_reading_export`, the master
list's cell guard and stamp rules) are read by those who read every version of the document
(`reads_every_version`), 404 for other staff (an account without a laboratory role or a portal
account is refused before, by `staff_documents`); the document's page adds the reader's own request and,
for them, the assignments and counts by status for each version with an effective date
(`page_context`). Reading gates nothing else.

Migration 0004's trigger `document_reading_assignment_guard` refuses deleting an assignment,
changing its document, person, team, adder or time, and changing a removal once recorded.
`document_reading_request_guard` refuses deleting a request; inserting one for a version without an
effective date, or with `asked_on` before it, or already acknowledged; changing its version, person,
day or creation time; changing an acknowledgement once set; and setting one whose sign-off is not
signed by the request's person, with the meaning `acknowledged`, record type `documents.reading`,
this request's id and this version in its signed facts, at the moment stored in `acknowledged_at`.
Reversing the migration is refused while any assignment or request exists. Migration 0005 adds the
`role` column with a database default of "", so an instance of the previous release still serving
during the upgrade adds team and person assignments as before; it makes `document_reading_one_target`
three-way (a person, a team or a role), adds `document_reading_role_once`, and replaces the guard's
function so an assignment's role never changes either. Reversing 0005 is refused while any
assignment names a role. Requests are written by this release's services, so while an upgrade runs,
a worker of the previous release asks named people and team members as before when it gives a
version its effective date or adds a team member, but not someone assigned only through a role (its
`assigned_people` knows no role), a role it gives asks nobody (that release has no
`_on_roles_given`), the previous release's
document page and assignment forms fail with a server error for a document assigned to a role (its
`assignment_name` expects a team or a person), and its `assigned_now` does not count a role, so it
shows requests made through a role as no longer assigned and leaves them off the To read list;
later assignments, members added and
roles given are asked as usual. `_excused` reads acknowledgements when a request is written: whether
someone is asked to read a version needing no new reading is decided from what they had
acknowledged when it was given its effective date, or when they were assigned, and an
acknowledgement made after that does not take a request back.

Managing needs the supervisor role, which the admin role
includes (`may_manage`); approving needs a laboratory role and the type's capability
(`may_approve`). The demonstration seed (`documents.seed`) switches the module on, gives
`demo_technical` the four capabilities and writes five synthetic documents through the services,
three with a review period and two reviews that found a revision needed, assigns four of them
for reading to teams and the analyser's operator's manual to the Technical staff role (nobody is
asked for it yet, since no version of it is in effect) and has some people acknowledge versions in effect, leaving the retired
procedure's request lapsed. The demonstration leaves the original performing laboratory's director
unnamed. A form refused and drawn again rereads the document, the version and the account on that
day's date. It says the document changed when its revision has moved on from the submitted revision. Under `ATOMIC_REQUESTS`, which this project does not use, the list and a redrawn form
read inside the request's transaction at READ COMMITTED, so their parts can come from different
moments; every save is still decided under the document's lock against the revision it posts. [Controlled documents](../documents/services.py) and [sign-offs](../core/signoffs.py)

## Internal audits

The `internal_audits` app is the optional module `internal_audits`, mounted at `/audits/`. Its
tables: `Audit` (number `AUD-` and six digits, scope, criteria, planned dates, team responsible,
manager, status, the steps taken with who and when, the report's summary, the report's and the
acknowledgement's sign-offs by id, and a `revision`); `AuditAuditor` (each person named, the lead
flagged, their statement with whether they belonged to the team responsible and the reason, and
removal kept on the row); `ChecklistQuestion` (numbered in the audit, its answer and note, removal
kept); `Finding` (numbered in the audit, its class as chosen with whether that class needed
corrective action, the response date, withdrawal and closing each with who, when and why);
`FindingLink` (exactly one nonconformance or CAPA, whether it was opened from the finding, removal
with a reason); and `AuditSettings` (one row: the two lists of finding classes and their own
revision). Check constraints keep each status with exactly the steps it has taken and each
recorded step complete. Triggers from internal_audits migration 0001 refuse deleting an audit, an
auditor, a question, a finding, a link or the settings row; changing an
audit's number or creator, a step once recorded or a status going back; changing the plan, the
auditors, the questions or the findings as reported once the report is signed, or adding an
auditor, a question or a finding to it (each check holds the audit's row FOR SHARE), and the
manager once the report is acknowledged; and changing a statement, a removal, a withdrawal, a
closing or a link once set, a link only being removable once. Reversing the migration is refused
while an audit exists. accounts migration 0015 adds the capability Can conduct internal audits
(`accounts.roles.AUDIT_CAPABILITY`), granted to nobody, and nonconformance migration 0011 adds the
CAPA origin Audit finding.

internal_audits migration 0002 adds what was examined. `ExaminedRecord` names exactly one target by
its `kind` (a check constraint): a ticket, a nonconformance, a CAPA, a controlled document with the
`documents.Version` in effect on the laboratory's date when it was added (or none), or a
`links.ExternalRecordLink`, with a note; a partial unique constraint lists each target once per
audit among the rows not removed, and removal keeps who, when and the reason on the row. `AuditFile`
holds a file's description, name, type, size and SHA-256 (inspected with `attachments.inspection`,
as a nonconformance's files are) and its withdrawal; its bytes are in `AuditFileBlob`, read only by
the download, and `AuditFileDownload` records each download (account, time, file, request ID) with
the answer it is about (`core.access.keep`). Its triggers refuse deleting a record examined or a
file; changing a record examined except to remove it once, and a file except for a withdrawal once,
which is allowed whatever the audit's state; adding or removing a record examined, or adding a file,
once the audit is reported (`internal_audits_reported`); a person-level link examined (the link held
FOR SHARE while the row is inserted); a version that is not of the document examined; changing or
deleting a file's bytes or a download row; and changing the record type or person-level flag of a
link an audit examined, now or once. A further trigger on the audit (on insert and update) refuses a
report or an acknowledgement, set from that migration on, whose sign-off is not of this audit with
the step's meaning (Approved, Acknowledged) or whose signed facts lack what was examined and the
files, so a worker of the previous release, still serving during a deployment, cannot sign one that
leaves them out; what the two sections hold is computed by the services, not checked there.
Reversing the migration is refused while a record examined or a file exists; it locks the audits
table, then the links table, then both tables before it checks, in the order every change takes
them, so an addition or a signing under way commits first and is seen, none starts after the check,
and the reversal holds nothing such a change still needs. Reversing it is a maintenance step, run
with the application stopped: beside live traffic, a page that reads records in other systems and
then audits (a nonconformance's page) can meet it in the other order, and PostgreSQL then ends one
of the two as a deadlock victim; nothing is lost, and the reversal can be run again. A document's
version is the one in effect on the laboratory's date of the moment the row records as its time (one
reading of the clock). A record examined is removed as its number or identifier names it: its
ticket's subject, its title or its label, changed elsewhere after the Remove form was drawn, does
not make the form stale. A form whose record left the reader's reach (gone) is drawn again with the
audit alone: no notes, and titles that name no record. The Examined table's links are touch targets
in the phone layout, as every table's links are; at wider layouts a coarse pointer gets the text's
own height.

Every change goes through `internal_audits.services` in one transaction, with its locks in the
order the module's docstring states: the acting account, the module's switch, the audit, then what
the change touches (an auditor, a question, a finding, a link, a record examined, a file), the
people it names, a ticket examined, and last the nonconformance or controlled documents module's
switch and its records, or an external system and its link (`links.services`). A ticket is listed
only when the auditor may open it (`desk.selectors.staff_requests`), and it is held FOR SHARE while
it is added, so a move to another team or category waits for the change; a document is held FOR
SHARE while the version in effect is read. A supervisor's withdrawal of a file takes the audit's
lock in any state. The audit's `revision` advances with every change to
it, its auditors, questions, findings and links, so it is the stale-edit check of every form on
the audit's page. Raising a nonconformance or starting a CAPA from a finding calls
`nonconformance.services` and `capa_services`, which decide who may open one. Each change records
an `internal_audit.*` audit event on the audit with the values before and after. The report and
the acknowledgement sign through `core.signoffs`. The lead auditor first saves the summary in a
separate preparation step. `services.prepared` checks the saved summary and the current audit
revision against the current lead's `internal_audit.report_prepared` event. A change to the audit
requires preparation again with a reason. Approval signs the saved summary along with the facts
shown. The view carries a digest of those facts (`nonconformance.signing.facts_digest`). The
service holds the relevant people, checks the facts again under the locks and consumes the
signing proof. The same recheck applies to acknowledgement, which also binds the report
signature. The facts include what was examined and the files
(`services.examined_facts`): records by number, never a title or subject that can change, a
document with its version's label, and a record in another system with its system, type, scheme,
identifier and label, whose links and systems the signing holds FOR SHARE
(`nonconformance.signing.hold_links`); the tickets in them are those the signer may open, as read
at signing, and the acknowledgement's those the manager may open.

Reads start from `internal_audits.selectors`: the module on (404 otherwise) and a laboratory role
(403 otherwise); every staff role reads every audit and finding. `answering_links` gives the
nonconformance and CAPA pages the findings a record answers, while this module is on.
`examined_rows` leaves out a ticket the reader may not open now, and the audit's history leaves out
the events about it; `readable_file` refuses a withdrawn file to anyone but a supervisor;
`examining` gives a link's own page the audits that examined it. Views draw a page and its forms in
one reading and use the nonconformance module's form helpers. The demonstration seed
(`internal_audits.seed`) switches the module on once, writes the example finding classes and four
synthetic audits in different states through the services, one finding linking a seeded
nonconformance and one a seeded CAPA, lists documents and a story ticket seeded in the same run (by
identity, from `core.seeding.SeedContext.created`, never by a number a laboratory may have used) and
an accession of the example LIS whose link it creates itself (`only_new`, decided under the system's
lock; left out otherwise) as examined and adds a synthetic temperature record as a file, and gives
nobody the capability. It is written for the demonstration's database, which `reset_demo` empties
before seeding. The examples' text names the example laboratory's procedures by number. The
reception example looks up its nonconformance by title; the complaint example looks for the
implementing courier CAPA by title and otherwise uses the first CAPA not closed, whatever its title.
The signed summaries refer to the example quality records even when the seed creates or links none
(the nonconformance module off). Run for the first time on a database where people had entered
records, the examples can name or link those records; only what it lists as examined is taken by
identity. [Internal audits](../internal_audits/services.py)

internal_audits migration 0003 adds the audit programme. `Programme` holds the number (`PRG-` and
six digits), title, period (at most 1,096 days, checked by the service), approach, a stored status
(`draft`, `approved`, `changed`) with `approved_revision` (0 before the first approval, a check
constraint keeping the two consistent) and its own `revision`; `ProgrammeItem` holds an item
numbered in the programme, its text, `audits_due` (1 to 12), the factors chosen, the reason,
`approved_in` (the revision that first approved it, null until then) and removal with who, when
and the reason; `ProgrammeApproval` holds each approved revision's number and its sign-off by id;
and `AuditCoverage` names an item an audit's plan is planned from, taken off the plan with who and
when on the row. Its triggers refuse deleting any of these rows or changing their ids; a new
programme with an approved revision, or a new item approved or removed; changing a programme's
number, author or creation time, or moving its approved revision anywhere but to the next approval
written for it; changing an item's programme, number, author or first approval, setting that
first approval to an approval of its programme whose signed facts do not list it, or changing
anything of a removed item; an approval that is not the programme's next revision or whose sign-off
is not of this programme and this revision with the meaning Approved, or that commits without the
programme advanced to it and every item it signed as new approved in it (a deferred check);
changing an approval; and changing a coverage row except to take it off
once. These checks hold what the services write together; a writer with direct database access
who writes a consistent sign-off of their own (its checksum is not keyed) is outside what they can
tell apart. A coverage row is inserted only for an item that is not
removed and that an approval has included (the item held FOR SHARE), and is neither inserted nor
taken off once the audit is reported (`internal_audits_reported`). Reversing the migration is
refused while a programme exists; it locks the audits table, then the programme tables, in the
order every change takes them.

Changes to a programme go through `internal_audits.programme_services`, with its locks in the order
its docstring states: the acting account, the module's switch, the programme, the signer's account
(an approval), then its items; a change to an item locks the programme first, so the programme's
`revision` is the stale-edit check of every form on its page. Each change records an
`audit_programme.*` audit event on the programme. The original timeline shows the coded event
values and reason. The shared record history also shows the authorized text and field values
from indexed revisions. An approval signs `approval_facts` through `core.signoffs` (record type `internal_audits.programme`)
as the report does, with the digest of what the page showed (the signer read again for each
drawing of the page), and sets `approved_in` on the items it includes first. A revision's page draws
what was signed from the sign-off, and one whose sign-off is not intact, not Approved, not of this
programme and revision, or missing a value an approval writes is not shown as signed. A change to an
item that was removed meanwhile is refused with that reason before the stale-edit check, and an
item's forms read it with its programme in one statement, so a form posted from before a removal
says so also when a field is invalid. An
audit's plan (`services.create_audit`, `update_plan`) holds the items it names FOR SHARE after the
people, so a removal or an approval of one waits for the plan, and accepts a new item only when it
is live and approved; `plan_payload` records `programme_item_ids`. A plan form posts
`items_offered` with the field; a form without it (the release before, still serving during a
deployment) is read as naming the plan's items as they stand, so saving it leaves them as they are
and a form drawn again after a refusal shows them ticked. The coverage on the programme's
page (`internal_audits.coverage`) is computed on each read from the items, the audits planned from
them and their findings' counts; nothing of it is stored. The demonstration seed writes the
example programme through the services, approved twice, with the four example audits planned from
its items, only when no programme exists.

The audit summary (`internal_audits.summary`, drawn by `summary_views.summary_page` in one reading,
GET and HEAD only) counts over the last twelve laboratory months, this one included, in
`settings.TIME_ZONE` (`nonconformance.summary.period`): each programme whose period has started by today and has not
ended before the first of those months, with its items' parts by state
from `coverage.programme_coverage`, audits started and reported by month with the split by a live
`AuditCoverage` row, the findings of the reports signed by class and by item area, and open
findings past their response date by class and band. It reads the laboratory's date before its
one reading of the records, then reads the account, counts and renders the page in that reading,
and writes no audit, finding, programme or history record.

A finding's class is posted as the form offered it, with the rule it was offered with
(`services.class_choice`). The service refuses a newly chosen class that the list has since moved
to the other rule; keeping the finding's own class keeps the rule it was recorded with. Limit of this design, pinned by a strict xfail in the adopted review tests: a form refused
as stale (the audit changed after it was drawn) says so, and the moved-class message it adds is
worked out from the finding as it stands when the form is posted, not as it stood when it was
drawn, so a form whose finding was meanwhile given the same class by someone else does not also
say that the class moved. Nothing is saved, the typing is kept, and the form drawn again from the
latest reading offers the classes as they stand.

### External assessments

The Internal audits switch also controls the external assessment register. An external finding
uses its assessment's laboratory and revision. Keep the register separate from internal audit
signatures, summary and programme coverage. Creating a linked nonconformance or CAPA requires
both modules. Its own access rules still apply. Changes to the assessment, its findings and their
links commit with the attributed audit event and the assessment revision snapshot.

## Services and hooks

The ticket service owns the transaction for a new ticket or entry. It checks scope, revision and
state before writing. Its `on_created` callback lets the forms and attachment services store data
with the ticket and its opening entry. A callback error rolls back the creation. The service also
calls the clock and notification hooks. [Ticket services](../desk/services.py)

A change that locks a person's rows and tickets locks the person's rows first. An assignment
locks the assignee's account, roles and team membership, then the tickets, then the team, and
decides from what it read once the acting account is read again; while it waits for a busy
ticket it holds up only work about the same person. A new ticket naming an assignee locks that
person's account, roles and membership of the ticket's team before anything else, its category
and a request form's definition included; if the team changes in between, the ticket is refused
and nothing is saved. Deactivating an account locks the account FOR NO KEY UPDATE, then the
person's open tickets, and then updates the account and returns those tickets to their queues
([desk/signals.py](../desk/signals.py)); removing a member locks the membership and then those
tickets. When an assignment and the end of the assignee's work meet, the second waits for the
person's rows and then decides on what the first saved: the assignment is refused, or the
deactivation or removal finds the new assignment and returns it to the queue. Neither fails with
a deadlock. A change that names an assignee without locking the account, such as a client's
reply that records a notice to the assignee, is checked against that account only when it
commits, with a key-share lock. The deactivation's no-key lock does not block that check. Its
update of the account does, until it commits: a full save names the unique username and email,
and with an update trigger on the table PostgreSQL then locks the row as FOR UPDATE does. The
tickets are locked before that update, so a reply holding one commits while the deactivation
waits for it. A reply that comes second waits for the ticket and, as the release changed the
ticket, is refused as changed; sent again, it finds the ticket unassigned. A nonconformance
names people (its owner, an action's assignee) by locking the record and then the person, and
never locks a ticket after
the person it names. An organization's new account owner is locked as an assignee is (the account
FOR NO KEY UPDATE, then its roles), after the directory lock and before any organization's row,
and checked on that reading ([clients/services.py](../clients/services.py) `hold_owners`): a
deactivation or role removal either committed before and refuses the owner, or waits for the
save. The edit form keeps showing a current owner who has since left, so saving other details
keeps them, and offers only active staff with a laboratory role; an import decides each row's
owner from the reading it held before the rows, and the rows' services use that reading
(`clients.services.owners_scope`) and lock nothing of the owner again. A ticket created naming that person as its assignee holds the account and checks the
organization when it commits, so the two wait for each other one way; an import holds every
owner its file names, in id order, before it reads the rows that lock organizations.

A ticket is locked by its id and the reader's scope is read again after the lock
(`desk.selectors.locked_in_scope`), so a change that waited while a colleague recategorized the
ticket is refused as changed, not answered as a missing ticket. A category is locked the same
way, by its id, with its group held after it, and both are read after the locks. Every change
reads the acting account again after its last lock and takes its checks of roles and
capabilities from that reading: the ticket services through `settle`, a list's bulk action right
after its tickets' locks, a new ticket's creation before it is written, the nonconformance module
through its own recheck, and file withdrawal, links and form corrections through `settle` or
`desk.services.locked_staff_request`; who asks is answered before anything about the ticket.

Each of these changes, and an import of external identifiers, holds the acting account from
before its first other lock until it commits ([accounts/acting.py](../accounts/acting.py)): first
the account's access gate, a transaction-level advisory lock, shared; then the rows its decisions
rest on, FOR KEY SHARE (the account, its roles, its capability grants and its team memberships,
or for a portal account its access and the sites it grants). The database checks the rows a
change names, such as its author and its creator, only when it commits, and that check can wait,
so a reading taken after the locks would not be enough on its own. What takes access away takes
the gate of each account it affects exclusively, before any row it locks: a save that
deactivates the account or moves a portal account to another organization (which then locks the
account FOR NO KEY UPDATE), the account page before its check of the remaining owners, the role group
page, a portal access change, setting or moving the end of a capability given directly, and every
removal of a role, a capability, a team membership or a portal site. It waits for that person's changes under way. The gate queues in order, as row
share locks do not, so a change the person starts meanwhile waits behind it, then reads the new
state and is refused. An access change that affects several accounts, such as the role group
page, takes their gates one at a time in id order: a member it has not reached yet can still
start a change, which is saved before it. Because a person's own change holds their account before any ticket, it and
that person's deactivation or removal from a team wait for each other one way, never in a cycle.
Updates that take no access away, such as the email notice preference or a capability added to a
role, do not wait for the gate. A sign-in takes it shared, after the account's session-ending
lock, so that it and a deactivation never hold what the other needs: it waits for an access change
of that account under way (such as `setup_lab` giving the account a role), and an access change
that starts meanwhile waits for it; the person's own changes, which hold it shared too, are not
waited for (a sign-in that upgrades the stored password hash saves a new password, and waits as a
password change does; an update of the account's row still waits a moment for
a change that holds that row, such as an assignment of a ticket to the person or a notice being
sent to them; `setup_lab`, giving an existing account a role it lacks, takes the gate as the account
page does, so each records only its own additions; a role given at that moment by a path that
takes no gate can be recorded by `setup_lab` as its own too); a save on the account's page and every save of a portal account's
access take the gate and wait for the person's change under way. A password change, by the
person or on the account's password page, saves the password only: a full save of the account
as read when the request began would put back a deactivation committed meanwhile. It takes the
gate shared, so it waits for an access change under way but not for the person's own change. A save that names only other columns (a sign-in's time) leaves the organization as stored
and never compares it with the copy of the account it read earlier
([clients/signals.py](../clients/signals.py)). The account page carries the account as it was
drawn (a fingerprint of the values it draws: names, email, organization, flags, the roles and
capabilities it holds and the ends of those given directly, `accounts.admin.PAGE_FIELDS`; a role renamed on its own page changes no
account). After the gate and the remaining owners' rows it
locks the account's row FOR NO KEY UPDATE, so any other change of the account under way, an
email corrected on its own included, commits first, and refuses the save when what it reads
then differs from what the page showed. It writes only the columns it edits, so a password or
sign-in time recorded meanwhile is kept, and saves roles and capability grants as the
difference from that reading, so a role added by other means afterwards (nothing locks an
addition) is kept and the audit records only what this save added or removed, naming each role
from one reading. Setup changes (teams, categories,
forms, calendars and the like) do not hold their actor, except creating or changing a client
organization, a site or a contact, which can wait for the directory lock or an organization an
import holds, and hold their actor as an import does. An import holds its actor for the whole of its work
(`accounts.acting.holding`), and the demonstration seed the accounts it acts as that exist when
it begins (`accounts.acting.scope`); the services they call get that reading and lock nothing
again. The services that reveal patient
information read the account again after the hold.

A link change locks the ticket first, then the link's system, then the link; a link on an
organization locks the organization in the ticket's place. Attaching a link to a ticket, removing
it, and showing it to the client or hiding it are changes to the ticket and advance its revision;
Show to client and Hide from client, and a ticket's Add link and Remove link pages, send the
ticket's revision of the page they came from; it is checked right after the acting account (and
the capability for a person-level link) is read again, so any change to the ticket since is
refused as stale. A correction of a link's own label or address is a change to the link (its own
revision), not to the tickets that carry it; an organization's link pages carry no such check. A
nonconformance's linked record locks the record in the ticket's place, then the system, then the
link (`links.services.quality_reference`), and reads the acting account again after the link. A
link between two nonconformances locks both records in number order, whichever page it comes
from, so two changes to one pair wait for each other instead of deadlocking
(`nonconformance.services._work_pair`). A change that touches a CAPA and a nonconformance (a link
added or removed from either page, and the CAPA decision it sets or clears) locks the CAPA first
and the nonconformance after it (`nonconformance.capa_services`); starting a CAPA from a
nonconformance locks the nonconformance and then creates the CAPA, which no other change can hold
yet. An import of external identifiers
locks all of the file's organizations, in the order the file names them, then their systems,
before its first row, so it and a link added at the same moment wait for each other one way.
Whatever changes how an import finds or checks records, or may lock several organizations in an
order of its own, first takes the organization directory lock, a transaction-level advisory lock
([clients/services.py](../clients/services.py) `hold_directory`), after holding its actor:
every import, before it reads the file; creating an organization; changing an organization's
name, account code or parent (which locks the organization and then walks up the new parent's
chain); changing a site's code; adding a contact or changing a contact's email or name; and the
demonstration seed, which first takes a lock of its own (one seed or reset at a time) and holds
the accounts it acts as. They take their turns: the second waits for the first to commit and
decides on what it saved, so a parent that would now close a loop is refused, a code taken
meanwhile is refused as a duplicate, and an import reads names, codes and emails as the change
before it left them. An organization change decides whether it needs the lock from a reading before its
locks; the revision check makes that reading the saved state for every change made through the
services. Changing an organization's other details, taking it out of its group, a site's or a
contact's other details and links do not take that lock. A sites or contacts file locks its
organizations FOR NO KEY UPDATE in file order before its first row, and a contact's served sites are held and
checked as read under that hold, so a file and a contact saved at the same moment wait for each
other one way. Should the database still end an import's locks to break a
deadlock, the file is refused with nothing imported.

Clock hooks update a ticket's first-response and resolution times inside that transaction.
A clock copies the applicable target, and business time uses the deployment zone and calendar.
Queries use the same clock states for lists and counts. The notification hooks record one
notice per recipient in the outbox inside the change's transaction, holding ids, event codes and
the ticket number only. After commit each notice gets its first attempt. At every attempt the
topic's handler takes shared locks on the rows its decision rests on (the ticket, the account and
the category; for a client, the account's portal grants; for staff, its roles, read and held in
one statement so the decision takes them from that reading, the team, held only against members
and leads changing, and the account's membership of it; for a passed target, all of the team's
memberships), decides from that reading whether the notice still applies, and builds the email
from the ticket number, fixed event text, the laboratory name and a sign-in URL. The notices one
transaction records get their first attempt together after it commits, sharing one wait for the
mail server and stopping at its first refusal; a savepoint that rolls back takes its notices and
their first attempt with it. The locks hold until the notice
is sent, so a change to those
rows waits; the ticket is waited for briefly and the rest are taken without waiting
([jobs/locks.py](../jobs/locks.py)), so an attempt never waits while holding a lock a writer
needs. A failed attempt is counted and retried later; delivery is
at least once. [Service clocks](../service_levels/hooks.py), [notifications](../desk/notifications.py)
and [the outbox](../jobs/outbox.py)

An eligible staff reply can also create one contact delivery in the outbox. The delivery keeps
a stable Message-ID, opaque thread reference, contact revision and keyed address digest.
The outbox references the reply and decides the recipient and text from current records before
each send. Text must be eligible both when queued and when sent. The staff reply must still be
client-visible. A portal notice for the same reply and address waits for that contact outcome,
and the contact delivery can carry the same highest-priority event. The portal still
checks other recipients' access independently. SMTP acceptance is the record of sending. Another
attempt can deliver a duplicate if acceptance occurred before the attempt could be recorded.
[Contact delivery](../ticket_mail/outbound.py)

Notices about a person's sign-in factors use the same outbox under the topic `accounts.security`:
the compromised mark, the admin console's authenticator removal and the person's own two-factor
pages record one notice per change, with event codes, the actor kind, factor types and the time,
and the reference "Account". allauth's Activate, Generate and Deactivate views are served by
`accounts.mfa_views` at allauth's paths and names (`accounts/mfa_urls.py`, included before
allauth's URLs), running allauth's flow in one transaction that locks the account's row first and
records the audit event and the notice with it. At each attempt the handler holds the account's
row shared and sends only while it exists, is active and has an email address, worded from a fixed
allow-list with the original performing laboratory's security contact read then. Account security
notices are sent independently of the person's notice preferences.
[Security notices](../accounts/security_notices.py) and [two-factor views](../accounts/mfa_views.py)

## Ticket events and decisions

Placement and ordinary ticket rules share `routing.engine`, rule revisions and run history.
The placement editor and its CSV import publish ordered **Ticket raised** rules. The engine
checks these before ordinary intake rules and stops at the first matching placement with an
active destination. Publication orders the placement predicates by country or region, then
category or group, then whether an answer is tested. The original publication order breaks
ties. Retirement removes the rule from future evaluation and preserves its revisions and runs.
Placement trials evaluate invented facts through the same engine as intake.

An ordinary rule can have several alternative triggers. A trigger can require an actual
change to a particular value before the rule tests its shared conditions. When a single
ticket edit matches several triggers, the first matching trigger determines the recorded
event. The rule has one position, one run and one set of actions for that edit. A revision
with a single event from before this change keeps that event and any timing settings.

`routing.actions` runs inside the ticket transaction, after the change's own permission
and revision checks. Intake reads the saved form before the service clocks start. An edit
that affects service targets uses the final category and priority. The ticket, entries,
run history, notices and audit events commit together. Busy destinations refuse the save
so the caller can retry. Rules have no operation that submits another ticket event. Post-intake
rules cannot change laboratories. A user-initiated transfer or placement exception records
its reason and prevents assignment rules from replacing its destination.

A transaction-scoped advisory lock holds one publication for each pass. Editors take the
exclusive lock after locking their account. Readers take its shared side. They evaluate a
fixed set of typed facts once, then apply the result. A rule keeps a current revision
pointer and a position. PostgreSQL checks the pointers and protects earlier revisions,
table rows and runs. A table lookup admits at most one row. A published version is kept
even when a later import no longer contains that row.

The timer job locks each ticket and reads the state or target again. The event that began
the wait identifies the occurrence. Recalculating a deadline or running the job again
cannot consume the same occurrence twice. Several thresholds for the same rule and state
share that occurrence. A new entry into the state or a reopened target starts another
occurrence. After intake the actor for automated actions is **Automation
rules**, tracked separately from **Scheduled jobs**. Delivery rechecks the recipient against
the saved ticket.

The selected team determines the ticket's laboratory before `service_levels` starts its clocks.
Target matching uses the stored laboratory and region before category and priority. A business
clock saves the calendar's effective time zone. On transfer, `service_levels.clocks.transfer`
carries forward the elapsed duration and any previous breach, applies the destination target
when available and includes the clock change in the transfer audit event.

### Duplicate tickets

A duplicate is a closed ticket with a protected reference to the ticket that continues.
The confirmation binds both ticket revisions to the reviewed pair. The service locks
both ticket rows in primary-key order, rechecks ordinary change access and both revisions,
and applies the closure and recorded link together. A ticket with inbound duplicate
links cannot become a duplicate itself. This keeps the links one level deep. Closure
checks, attributed history, clock and rule effects, and the queued notice commit with
the change.

Ticket detail reads project the relationship within the reader's current ordinary ticket
scope. The staff and portal pages link to the related ticket, where its own read and file
permissions apply. The notice goes through the ticket outbox and names the closed ticket
only. Its delivery checks the original creator's access and notice eligibility again.
[Ticket service](../desk/services.py), [confirmation](../desk/duplicates.py) and
[ticket notices](../desk/notifications.py)

### Ticket record export

The export requires ordinary access to one ticket by an active staff member. It checks the
ticket revision and current scope under the acting-account and ticket locks. The printable
HTML and ZIP share the authorized record projection. They apply the normal visibility rules
to the conversation and files, use the authorized form history and include only verified
signature summaries. A supervisor receives the ticket's scoped audit history. The export reads
one ticket without following its links to other records.

The ordinary projection omits patient-marked answers at capture or now, protected correction
history and full person-level keys. An explicit request, the patient-information capability and
the existing reveal confirmation policy are required for the current protected values.
The export uses the normal reveal services and records access to the protected answers and keys
supplied. Both formats retain authorized file metadata and current scan status. The ZIP omits
originals for files awaiting scan or quarantined. Included originals use generated paths and
verified attachment bytes. Failure to verify an eligible attachment blocks the ZIP.

A successful export audit event records who made it, the format, the ticket revision, counts,
the patient-information choice and a checksum of the full output. Ticket history stays
append-only and exporting does not advance the ticket revision. Access records capture the
ticket and the authorized sections and files supplied, without the contents.
[Ticket export service](../desk/record/service.py)

## Approval and task history

Ticket intake records the applicable form definitions after routing. Approval slots and
task plans belong to that ticket. An approval attempt records its inputs and the selected
recipients. Its ending records the outcome, reason and answers at the decision. A separate
current state points to the active attempt. One ticket can have at most one waiting step.
Corrections re-evaluate affected, undecided steps and approved client steps with a
margin. A changed selection or a newly required earlier step can replace the current
wait without rewriting the original record. For a client step with a margin, the exact
current value is compared with the answer captured by the last approved ending.
A repeat can join the order if the saved conditions still apply and the increase
exceeds the margin.

Decision, correction, withdrawal and resolution take the ticket lock and recheck the
applicable revision. A transition of the whole plan to approved starts outstanding form
tasks once, even when a corrected answer removed the last remaining wait. Task completion
and resolution use the same lock. A temporary assignment is checked on each read and
action and does not become general edit access. A client step has no staff approver
source. The portal uses the combined approval result and a dedicated projection of
the one current client request, limited to its client-facing title, instructions and
eligible amount. Reading the ticket and acting on its client step are separate checks.
Approval grants must hold for the same client organization and effective site scope.
The commit checks the ticket revision and current attempt, rechecks portal access
and approver eligibility, and applies the ordinary approval transition in the same
transaction. A decision received elsewhere additionally requires ordinary staff
access and the absence of an eligible portal approver. Who gave that decision and
how it arrived are kept in the ending with the staff actor. These decisions do not
write a signature. A one-off client request appends a ticket-owned slot and joins the
same state machine as the form's slots.

The reminder job records a unique occurrence for the request and elapsed interval.
A delayed run sends only the latest missed reminder. The overdue notice has its own
occurrence. Portal approval asks and reminders carry the ticket number and a sign-in link.
Delivery checks the current step and recipient again. Overdue escalation remains staff work.

## Ticket time records

`work_time` uses ordinary staff ticket scope for the panel, list and write paths. A
`TimeEntry` records the worker separately from the actor. Corrections append a row to the
current version and preserve the worker, ticket and optional staff conversation entry.
PostgreSQL enforces one successor per row, checks those links and refuses updates and
deletes. The panel and list totals sum the last row in each chain. A cancelled entry
contributes zero. Elapsed time is derived separately from the ticket's creation and current
resolution timestamps.

Standalone recording and corrections lock the ticket, recheck scope and revision, and commit
the new row, audit event and revision together. They leave the ticket's last-updated timestamp
alone. Time entered in the composer shares the conversation entry's transaction and revision.
Ticket audit events identify the rows. Work notes and correction reasons stay on the time
records, outside the conversation and client-facing reads.

Resolution checks the applicable time policy after approval and task checks, while holding
the ticket lock and a shared transaction lock on the policy. A policy save takes the exclusive
lock, checks its revision and commits the selected categories with the audit event. The lock
also covers resolution before the first policy is saved. Resolution checks for a current
positive entry. A later time correction leaves the status history intact.

## Dated work

[Due](../due/sources.py) combines authorized sources in one database reading. Each module
defines the rows, date, overdue rule and destination for its work. The view projects those
queries into a common row shape and sorts and pages them in PostgreSQL. The My work dashboard
uses the same projection for its Due count, overdue part and earliest date. Changes to
the source records therefore flow through both views without a separate copy of the work.

The [access review schedules](../audit_review/access_review_schedule.py) are separate from
signed reviews. The first date applies until a full review is signed. After that, the full
scope's latest signing day and the configured interval determine the date. An access review
for one organization cannot move the all-portal date. Schedule writes recheck authorization,
check the revision and commit the change and reason with the audit event.

The [Due reminders job](../due/reminders.py) selects from those same sources. It uses an
item's type, identity and date to record one supervisor escalation and to track personal
notices by recipient and interval. A reminder record, outbox notice and change event commit
together. Delivery checks the current policy, work, access and notice preferences again.
Ticket approvals keep their separate reminder job.

## Scheduled jobs

`manage.py run_scheduled_jobs` runs every job in [the registry](../jobs/registry.py) once, in
order, holding a PostgreSQL advisory lock so two runs never overlap. Each job works in short
transactions and locks each record it changes the way the services do, skipping a record another
transaction holds until the next run, so people working are never kept waiting. A job that fails
is logged with its error's class and frames, and the remaining jobs still run. The command exits
with an error when any job failed. Each job's last run is kept in `JobState` for the Scheduled
jobs page.

`core.signature_integrity` reads all stored sign-offs and both historical and linked review
formats in one database snapshot, including records from disabled modules. It checks sign-off
envelopes, historical review checksums and the facts linked by audit and access reviews. Its scope is the
stored signature and review rows. `check_signatures` stores the latest scheduled attempt and the
last full result in `jobs.SignatureCheckState`, with counts and up to ten discrepancy row ids per
group. An interrupted run retains the last full result and reports the partial run separately.
A full result with discrepancies is recorded as such. The standalone management command runs
the same scan without updating that job state.

Outside ticket rules, a job that changes a record acts as a dedicated "Scheduled jobs" account ([jobs/actor.py](../jobs/actor.py)),
created on first use, inactive, with no usable password, role or deliverable address. Its id is
stored in the job settings, not looked up by name. Its name and address are a base name with a
random suffix drawn when it is created, so a person's account saved at that moment meets neither,
in any letter case, unless it is given that very suffix, which nobody can know before it is
drawn: the old base name or address being registered never delays the first run. A job decides
from records read under its own
locks: the automatic close locks the settings row and then the ticket, and the breach notice
locks the ticket and then its clock, the same order as the ticket services, and then, without
waiting, the access gates of everyone the rule names, shared
(`accounts.acting.try_hold_access`), and their accounts and its own FOR KEY SHARE, before
reading who may be told, and their email notice setting locks
(`desk.notifications.try_hold_notice_settings`; the setting's page takes its lock exclusively): a
deactivation, a removal of a role or a team membership, or a change of the notice setting
committed before is seen, one under way leaves the ticket for the next run, and one that starts
afterwards waits for the job.
A sign-in or an assignment of the same person does not wait for it. The job's account is looked
up without the settings row's lock once it exists; a first breach run that meets the settings
being saved leaves its work to the next run, while the automatic close waits for the save, as
each of its closes does, because it decides from the period in force. Each breach run has its own identifier, which a
waiting notice must still match when it is sent. The trend count (`count_trends`, described with
the trends above) runs before `send_notices`, so the notices of a trend it reaches are sent in the
same run. Possible recurrences (`nonconformance.recurrence`, below) add a notice topic and no
periodic work. Later items add their periodic work and their notice topics to the registry.

### Standing pickups

Schedule reads require ordinary staff access to the client directory. With region access on,
site access also requires scope over the site's country, using the client country when the site
has none. Client managers in that scope can create or stop schedules. Creation locks the site
to check for duplicates. Generation and stopping share the schedule lock. The schedule, its
stop, generated occurrences and pickup decisions are append-only.

Each schedule's IANA time zone defines its service dates. Calendar evaluation uses the first
occurrence of a repeated clock time and moves a skipped clock time forward by the gap. If the
adjustment would collapse the window, the window keeps its original duration in clock minutes.
An occurrence stores the resolved start and end instants. Schedule and date uniquely identify
an occurrence. Automated opening uses the Scheduled jobs account and ordinary internal ticket
intake. Ticket, occurrence and change history commit together. A job can retry a busy schedule
or an interrupted transaction without opening a second ticket for that date.

Recording a pickup outcome locks the ticket and checks ordinary staff access and the ticket's
revision. The outcome revision and attributed ticket event commit together. Reasons remain
on the pickup records. The pickup decision leaves ticket status and service clocks alone.
The portal reads the associated pickup window and outcome through its ordinary ticket scope.

Miss detection locks the ticket and occurrence and records each missed window once.
A collection or cancellation recorded before the window ends prevents escalation while that
decision stands. A late decision preserves the miss and suppresses new notices for a pickup
already resolved. A miss and any staff outbox notices commit together. The outbox checks the
recipient's current responsibility, access and notice preferences, and whether the pickup is
still pending. A miss can have no eligible recipients. A notice refers to the ticket number
with a fixed message and a sign-in link.
[Scheduling](../pickups/calendar.py) · [Generation](../pickups/jobs.py) ·
[Outcomes](../pickups/outcomes.py) · [Escalation](../pickups/escalation.py)

## Ticket forms

A form belongs to a category. Its fields define types, validation, catalog choices and who may
read or enter a value. A signed token binds the submitted form to the definition that the user
saw. The services recheck the definition, its availability and the account's permitted fields
when saving. A change that invalidates the definition requires a fresh form. Exact quantities
are validated as decimals. [Form definitions](../request_forms/definition.py)

A form's offer combines named organizations and selected organization types. Both lists
empty means the form can be used with or without a client. Otherwise a ticket must have
an organization that meets either restriction. The pickers and portal use the organization's
current stored type. Capture checks again after locking the ticket's organization, so a
reclassification and a ticket save have an unambiguous order. Portal intake checks against
the account's organization. Setup history records changes to the offer. Only named organizations within the staff
member's scope are shown. Changing the named list or copying the form requires access to
every named organization. A catalog may also name organizations. New-ticket intake
requires the organization's eligibility for the form and its active catalogs, including
catalogs used by staff-only fields. The offer is rechecked at capture. The signed
definition binds catalog eligibility alongside the catalog choices. Changing an offer
keeps existing answer snapshots. A correction may retain, reduce or remove a line from
a catalog that no longer admits the organization.
[Offer selectors](../request_forms/selectors.py) and [intake services](../request_forms/services.py)

A filled ticket keeps snapshots of field labels, types, audiences and patient marks. A correction
adds a replacement record with a reason. It preserves the earlier value. Visibility follows the
stricter of the recorded and current field rules. A staff reveal of a protected answer requires
a scoped ticket and a current value. It writes an audit event without the answer and returns a
response marked `no-store`. [Form services](../request_forms/services.py) and
[value visibility](../request_forms/selectors.py)

## Order fulfilment

Fulfilment changes are append-only ticket records bound to the current nonempty,
client-visible item-answer records that carry quantities and have no patient-information
mark. Eligibility follows both the captured and current field rules. Each change checks
ordinary ticket mutation access and the ticket revision under locks and commits with its
audit event. A fill decision requires applicable approval decisions for those same answer
records. A changed answer set starts at Requested and requires explicit
review of earlier supplies. An immutable line links each supplied total to its decision,
catalog item and answer. The answer preserves the original unit. A replacement answer
can carry a total forward only for the same field, item and unit. No quantities are
inferred from decisions without lines. The portal sees current balances only. Supervisors
can compare earlier totals under the same captured and current visibility checks.
[Qualifying orders](../desk/fulfilment.py) and [line balances](../desk/fulfilment_lines.py)

## Internal inventory

The [Inventory ledger](../inventory/services.py) belongs to one performing laboratory per
item. It has no order or client links. The switch, current staff role and unrestricted region
access govern the register and its history. Writers hold the switch and location gate and
check the item or lot revision under a row lock. Each change commits with its audit event.

[PostgreSQL guards](../inventory/migrations/0001_initial.py) preserve item and lot identity
and the movement sequence. A deferred check requires a matching movement for each balance
revision. A change of location or expiry advances that same revision without changing the
balance. Edits to names and minimums keep prior values in the item history.
After the first item, disable the module to withdraw it from use. Reversing the
initial migration would destroy history and is refused.

## Stock counts for client supplies

A stock observation belongs to the catalog item and performing laboratory. It records an exact
decimal count, optional minimum, count date, catalog unit, time and actor. A correction references
the preceding observation and records a reason. The same transaction appends the observation
and its audit event. A database trigger protects observations from edits and deletions.

Writes hold the acting account and their membership rows before the location configuration, team
and catalog. A demotion takes an exclusive row lock on the membership, and removal closes the
account’s access gate. The count service locks the item before comparing the submitted state
with the current team, laboratory, item revision and last observation. The item lock also orders two first observations. Reads of the current stock
on an order require ordinary ticket access and membership in the active responsible team at the
ticket’s recorded performing laboratory. The latest observation is current when its unit equals
both the catalog unit and the unit recorded on the order. A placement change switches which
laboratory’s stock a team member can see. Stock stays separate from the fulfilment ledger and the
portal read model. [Stock service](../desk/supply_stock.py) and [history](../request_forms/stock_models.py)

## Field encryption at rest

An optional deployment key encrypts stored authenticator and recovery-code data, pending
authenticator setup secrets in database sessions, person-level link keys, and all filled ticket
form answers and their correction notes. Protecting all answers covers append-only history if
a field is later marked as patient information. The application reads the values for authorized
workflows. Staff and portal permissions still govern what is shown.

`core.protection` uses versioned AES-GCM ciphertext with a key ID and a random nonce. It derives
separate keys for each purpose and for search. Person-level links keep an indexed keyed digest
for exact lookup and natural-key uniqueness, and separate ciphertext for authorized reveals.
The digest exposes equality within a key generation. Attachments, ordinary ticket text,
labels and record metadata rely on host storage protections. The application and its runtime
secrets remain within the deployment's trust boundary.

Migration `core.0020_data_encryption` and `rotate_data_key` use the same conversion procedure.
It locks the affected tables and commits the protected rows, person-key digests and database
key check together. Maintenance temporarily suspends the form-history trigger inside that
transaction to rewrite storage while preserving the recorded history. The trigger is restored
before commit. Web and scheduled-job startup check the active key against the database before
serving requests or starting jobs. Use the
[offline procedure](operations.md#activate-field-encryption-at-rest) to activate or rotate.

## Stored records and files

Operational entries present the conversation and state changes. Audit events record who acted,
when and why. Database triggers protect history, including audit rows, ticket entries, form
values, attachment bytes, sign-offs, controlled documents with their versions and files,
nonconformance files with their bytes, a nonconformance's linked records and links to other
nonconformances, and a CAPA's links to nonconformances, approved plan revisions and requests for
more time for its actions. A
withdrawal or correction preserves prior material. Database administrators with control of the
tables and triggers remain within the deployment's trust boundary. [Backup and restore](operations.md)

Logos, attachments and the files of controlled documents and of nonconformances live in PostgreSQL
with their hashes and metadata, so a database backup includes the files. Lists read metadata
separately from file contents. Attachment intake, which a controlled document's version and a
nonconformance's file go through too, checks size, count, file extension and type-specific
properties of the bytes. That inspection is a format check. Downloads pass through a permission
check on each request, and every download is answered by `attachments.downloads.file_response`: the
stored bytes as an attachment under a generated name, with the type decided at upload, `nosniff`, a
sandboxing content security policy, `Cache-Control: private, no-store` and
`Cross-Origin-Resource-Policy: same-origin`, so a browser never renders a file in the application's
origin. [Attachment inspection](../attachments/inspection.py), [file access](../attachments/services.py)
and [the download answer](../attachments/downloads.py)

### Attachment scanning

Scan requests and final results are append-only PostgreSQL records tied to the owning file
metadata row. The request captures a size and SHA-256 checksum. New uploads register in the
same transaction as the application record when scanning is enabled. Earlier uploads without a
request are held as soon as scanning is enabled. The scheduled job registers them and processes
queued requests in bounded batches. It checks the stored bytes against the request before
sending them over the local socket. A definitive result and its audit event are committed
together. Scanner errors leave the request pending. Turning scanning off never removes requests
or results.

List and history views read scan status from metadata. Byte-serving routes recheck the current
hold and the size and checksum after applying ordinary access rules. Successful downloads
record access only after the file checks pass. Scan results are separate from signed snapshots
and earlier audit facts. [Scan access rules](../attachments/scanning.py),
[scan job](../attachments/scan_job.py) and [scanner setup](operations.md#attachment-scanning).

A nonconformance's file (`nonconformance.models.RecordFile`) keeps its description, its own name
for display, the inspected facts, who added it and when, and its withdrawal (when, by whom and why,
set together, once). Its bytes are in `RecordFileBlob`, a table of their own, read one file at a time for a scan or download. `nonconformance.services.add_files` and `withdraw_file` hold the
module's switch and lock the record as the module's other changes do, compare the revision the form
posted, record `nonconformance.file_added` or `nonconformance.file_withdrawn` on the record with the
file's id, size, type and checksum in its values (never its name, description or content; a
withdrawal keeps its reason, which may name the file), and advance the
record's revision; `add_files` inspects each file again under the limits in force
(`attachments.services.check_batch`). `nonconformance.selectors.readable_file` decides a download:
a staff role (403 otherwise), the module on and the file under the record in the address (404
otherwise), and the supervisor role for a withdrawn file (403). Each download it allows writes a
`FileDownload` row (the account by id without a database constraint, as for access records, the
record, the file, the request ID and the database's time) through `core.access.keep`, so the file
is not sent when the row cannot be written; `views.file_downloads` lists them for supervisors, 25 a
page, every page as of the newest row when the first was drawn. Not covered, as on a ticket's Who
opened it: a download whose row was being written, in another request, when the first page was
drawn can still join the later pages and move a row to the next one (ids are given out before a
write commits), and under `ATOMIC_REQUESTS`, which this project does not use, neither this page
nor the record page is read at one moment. The row is written after the file is read, by the ids
of the account, the record and the file: on the demonstration, a reset that falls between the two
(it restarts the ids) can leave a row that names whatever account, record and file hold those ids
afterwards. The triggers
`nonconformance_file_immutable`, `nonconformance_file_blob_immutable` and
`nonconformance_file_download_immutable` (nonconformance migration 0002, the last with core's
`prevent_record_mutation`) refuse deleting a file, its bytes or a download row, changing the bytes
or a download row, and any update of a file but its one withdrawal; reversing the migration is
refused while a file exists, and `reset_demo`'s `TRUNCATE` is not seen by row triggers.
[Nonconformance services](../nonconformance/services.py)

A nonconformance's linked record (`nonconformance.models.ExternalLink`) joins the record to a
shared `links.ExternalRecordLink`, found by its natural key or created as a ticket's link is
(`links.services.quality_reference`, which refuses person-level types), with its role (involved,
reviewed, affected or corrected), who added it and when, and its removal (when, by whom and why,
set together, once); a partial unique constraint allows one current row per record and link. A
link between two nonconformances (`Relation`) is stored once for the pair, `earlier` being the
lower number (a check constraint), with its kind (related or recurrence), who added it, when, and
its removal; a partial unique constraint allows one current row per pair. `link_record`,
`unlink_record`, `add_relation` and `remove_relation` hold the module's switch, lock the record
(both records, for a relation), compare the revision the form posted and advance the revision of
each record they change. Their change events, `nonconformance.record_linked` and
`record_unlinked` on the record, and `relation_added` and `relation_removed` on both records, keep
ids and codes only (the row, the link's id, record type and role; or the row, both records and the
kind), never an identifier or a label, with the reason of a removal; a new link's own
`external_link.created` event keeps its identifier and label, as on a ticket. The record page
names a linked record by its link as the link reads now. The list's search matches a current
link's identifier exactly, ignoring case (`nonconformance.selectors.matching`), and the link's page
lists the rows that carry it while the module is on for the reader (`selectors.carrying`). The
triggers `nonconformance_external_link_history` and `nonconformance_relation_history`
(nonconformance migration 0003) refuse deleting a row and any update but its one removal, and the
first also refuses inserting a row whose link does not exist yet or is person-level, holding the
link `FOR SHARE` until the transaction ends; its third trigger,
`nonconformance_carried_link_type` on `links_externalrecordlink`, refuses changing the record type
or the person-level flag of a link a nonconformance carries or once carried. Reversing the
migration is refused while either table holds a row.

A CAPA (`nonconformance.models.Capa`, numbered `CAPA-` and six digits from its id) holds its
problem, origin, owner, investigation, effectiveness check and closing, a `revision`, and for its
plan `approved_revision` (0 before the first approval), `plan_changed` and its planned check
(`check_plan` and `check_from`, both or neither: `capa_check_planned_complete`). An action
(`CapaAction`) is `planned` (waiting for an approval of its current wording, `approved_in` empty),
`open`, `done` (marked done, to verify), `verified` or `removed`, kept with who removed it, why and
`removed_after`, the approved revision current at its removal; check constraints keep each state's
columns complete (a closed CAPA's closing note, a recorded check's note and time, a done or verified
action's note (`capa_action_finished_complete`), a verification's verifier and time
(`capa_action_verified_complete`, which also refuses a verifier who is the action's person or who
marked it done), the last return to Open with who, when, its reason and what was done as it was marked then
(`capa_action_return_complete`: all four empty, or all set with a non-blank reason and note) and a
removal's reason, each
note and reason holding a character that is not whitespace, by the whitespace the application trims
(`models.NOT_BLANK`, whatever the database's locale), as must a link's removal reason and a "no CAPA
needed" reason), and
`capa_closed_by_other` refuses a closer who is the owner. `capa_services.verify_action` records a
done action as verified, or not verified with a reason, which sets it back to `open`, clears its
finishing columns and fills `returned_by`, `returned_at`, `return_reason` and
`returned_finish_note`, the finish note as it was, which the plan and the Mark done form show while
the action is open again; the change event also keeps the cleared columns in its `before`, so
earlier returns stay recorded. A return on a CAPA in `effectiveness_check` (reached with actions
done before 0005) also moves it to `implementing` and clears its check, as leaving the status by
`change_status` does (a `capa.status_changed` event with a fixed reason), and
`record_effectiveness` takes only a CAPA in that status with every action verified or removed,
from its `check_from` (`check_refusal`). The owner or a supervisor verifies (`can_work`), and
`verify_refusal` refuses a closed CAPA, an action not `done`, its own person and whoever marked it
done. A request for more time (`CapaActionExtension`) holds the action, the due date when asked
(`due_on_before`), the date asked for, the reason, who asked and when, and its state: `asked`,
`granted`, `refused` or `lapsed`, with who decided, when and a note (required to refuse). Its
constraints allow one `asked` row per action (`capa_extension_one_waiting`), a date after the due
date when asked, a non-blank reason, complete decision columns and a decider other than the asker
for a grant or refusal (`capa_extension_decided_by_other`). `ask_extension` takes an open action
of a CAPA that is not closed, from its person, the owner or a supervisor, and a date after the due
date and not before the laboratory's today; `decide_extension` takes a supervisor who did not ask
and is not the action's person (`decide_refusal`), refuses to grant a date that has passed, and on
a grant sets the action's `due_on` without marking the plan changed. `finish_action`,
`update_action` and `remove_action` mark a waiting request `lapsed`, with the acting account as its
decider. Each step is a `capa_action.*` event on the action (`verified`, `not_verified`,
`extension_asked`, `extension_granted`, `extension_refused`, `extension_lapsed`; the extension
events keep its id, state and two dates, the reason or note as the event's reason).
`unverified_count` joins `unfinished_count` in `effectiveness_refusal` and `close_refusal`, so a
CAPA moves to Effectiveness check and closes only with every action verified or removed. A link to a nonconformance
(`CapaLink`) is removed once, with who and why; a partial unique constraint allows one current row
per pair. An approved revision (`PlanApproval`) holds its number and its sign-off by id
(`sign_off_id`, unique, without a foreign key, as sign-offs name their records): approving signs
`capa_services.signed_facts` (the CAPA's details and investigation, the revision's number, each
action not removed with its kind, text, person, due date, what will show it is done and state, and
each action the last approved revision signed that is removed since, in that revision's wording,
read from its signed content by `capa_services.plan_actions`, and the planned check as
`effectiveness_check`, what and from) as `nonconformance.capa`.
`capa_selectors.approvals` shows each one, with every signed fact (an action's state when signed
included), only when `capa_selectors.approval_holds`: `intact()`, the meaning Approved, this CAPA
(in the sign-off and in its signed facts) and this revision's number; `plan_actions` trusts the last revision's signed content on the same
terms. The service consumes the signing proof under lock. `approve_refusal` also checks under
the lock that the root
cause is recorded, the plan has an action not removed and its check is planned
(`check_plan_refusal`). The approval form posts the CAPA's
revision and `signing.facts_digest` of the facts the page showed and of the signer's id and
name as it named them (a person's name can change without the CAPA's revision). The view refuses a
posted checksum that differs from the page it would draw now before checking credentials, and the
service refuses a signing whose facts or signer differ, so the sign-off's signer name, read as it
stands when signing, is the one the page showed. A refusal for changed facts draws the page with
the new revision and checksum. A supervisor's signed rejection keeps the plan snapshot and reason
and returns the submission for changes without advancing the approved revision. An owner or
supervisor can also withdraw a waiting plan for changes through a separate audit event. A
nonconformance's CAPA decision
(`NonconformanceCapaDecision`: needed, not needed with a note, or none) is a one-to-one table of its
own, kept apart from the nonconformance's table, which the migration leaves unchanged;
`services.close_refusal` reads it and refuses a decision that does not fit the current links
(CAPA needed with none linked, no CAPA needed with one linked), and `services.reopen` brings it in
line with them (`_reconcile_capa_decision`), since a closed record's decision does not change when a
CAPA is linked or removed. Removing a link also posts the nonconformance's revision, since what the
removal does depends on whether that record is open, and what a session limit keeps of that form is
kept under both revisions (its key names the nonconformance revision the form carries, the posted
one after a refused save), so typing against an earlier revision of the nonconformance is not given
back. An edit of a linked nonconformance itself advances only
its own revision, not the CAPA's. The laboratory's lists are one `CapaSettings` row (pk 1, created
at the first save) holding two JSON lists and a revision, which starts at 1 before that save; a risk level or method is checked against
them under a `FOR NO KEY UPDATE` lock of that row, so a change to the lists waits for it, and a
CAPA keeps the value it recorded. Every change goes through `nonconformance.capa_services` in one
transaction that holds the acting account, then the module's switch, locks the CAPA, compares the
revision the form posted, reads the account again, writes the change with its `capa.*` or
`capa_action.*` audit event and advances the CAPA's revision; a change to an action or a link
advances it too, so one revision guards everything the CAPA's page shows. Linking an open
nonconformance or removing its link also needs its owner or a supervisor, read on the locked
nonconformance, since it changes that record's CAPA decision. A change that touches a
nonconformance also advances its revision and records `nonconformance.capa_linked`,
`capa_unlinked`, `capa_decision_recorded` or `capa_decision_cleared` on it. Reads start from
`nonconformance.capa_selectors` (a staff role, the module on). The triggers
`nonconformance_capa_link_history` and `nonconformance_plan_approval_history` (nonconformance
migration 0004) refuse deleting a link and any update but its one removal, and any update or
deletion of an approved revision. Reversing the migration is refused while a CAPA, a CAPA decision
or the lists row exists, and `reset_demo`'s `TRUNCATE` is not seen by row triggers. Migration 0005
adds the verification and return columns (`returned_finish_note` included), the `verified` state and the extensions table, whose
trigger `nonconformance_capa_extension_history` refuses deleting a request and any update but its
one decision, from `asked` to a decided state with every other column unchanged. It rewrites no
row, so actions already `done` wait to be verified on CAPAs not closed (`capa_selectors.to_verify`
lists only those; a closed CAPA keeps its `done` actions); reversing it is refused while an extension, a
verified action or a returned one exists. The
demonstration seed (`nonconformance.seed`) writes example lists, unless the laboratory has saved
its own, and two CAPAs through the services; an example risk level or method not on the lists is
left unrecorded. On the first CAPA one action is verified, with an evidence file and a linked
record, one was given more time and a request for more time for the third waits for
`demo_supervisor`; both CAPAs plan their effectiveness check, the first in its approved revision.
The recurrence example and the Quality work example add two more CAPAs. The latter
includes an action ready for verification and a revised plan awaiting approval.

A CAPA's effectiveness checks (nonconformance migration 0008) are rows of `CapaCheck`: the CAPA
(`PROTECT`), a number from 1 (unique per CAPA), the approved revision checked (`plan_revision`), the
check that revision planned as it stood (`planned`, `planned_from`, both or neither), the result,
the note, who and when. The trigger `capa_check_immutable` refuses any update or deletion.
`capa_services.plan_check` sets `check_plan` and `check_from` for the owner or a supervisor while
the plan can change (`plan_refusal`): a changed day today or later and, when the CAPA's latest check
found the plan not effective (`latest_failure`, whichever revisions were approved since), after
that check's laboratory date (`check_day`); a reason once a revision is approved, when it also sets
`plan_changed`; a `capa.check_planned` event. `submit_refusal` and `approve_refusal` refuse a plan
whose check is not planned or not planned after that failure (`check_plan_refusal`).
`failed_check` is the latest failure when it is of the revision approved now:
`effectiveness_refusal` refuses moving to Effectiveness check while it stands, and `check_refusal`
refuses recording before `check_from` (the laboratory's date) and while it stands (only a check
copied by the migration, or written by the release before, can leave one in Effectiveness check).
`record_effectiveness` inserts a row each time, before it saves the CAPA: effective also fills the
CAPA's effectiveness columns, which `close_refusal` reads; not effective clears them and moves the
CAPA to `implementing`, its `capa.effectiveness_recorded` event adding the check's number and
result to its `after`. The views pass `failure` and `failed`, read with the CAPA, to each refusal.

The migration keeps the release before working while both run during an upgrade, as the deployment
section asks: `check_plan` has a database default, so a CAPA that release opens is saved, and the
trigger `capa_check_kept` adds a row for a check written to a CAPA's effectiveness columns that the
CAPA's latest row does not match (result, note, who, when and revision), as that release records
one (two checks of one revision with the same result, note, person and time to the microsecond,
written one after the other by it, read as one),
numbered next, of the approved revision and with the planned check. Compatible means that release
keeps working and loses nothing; it still works by its own rules, which know nothing of planned
checks: while both run, it records a check on any day and after a failed one, approves a plan
without signing its planned check, closes a CAPA without signing the planned check and the checks
before, and writes history entries with no check number. This release keeps what it wrote as
written and reads it so; it does not refuse or redo it afterwards. The migration copies each CAPA's recorded check (its
effectiveness columns) as its check 1 with no planned check, since earlier checks are in its
history only. Reversing it locks both tables, then is refused while a CAPA has a planned check or a
check exists that is not that copy (number 1, of the approved revision, no planned check, and the
columns' result, note, person and time); `reset_demo`'s `TRUNCATE` is not seen by the triggers.

An action's evidence (nonconformance migration 0007) is files (`CapaEvidenceFile`, with its bytes
in `CapaEvidenceFileBlob`, read only by the download), records in other systems
(`CapaEvidenceLink`, a shared `links.ExternalRecordLink` reused through
`links.services.quality_reference`) and downloads (`CapaEvidenceDownload`, written with the answer
through `core.access.keep`). Files are inspected and checksummed as a nonconformance's files are,
and named in a download by the CAPA's number and the file's id. `capa_services` adds files, links
and removes records for whoever may mark the action done, on an `open` or `done` action of a CAPA
that is not closed (`evidence_refusal`); a supervisor withdraws a file in any state. Each change
locks the CAPA, then the action, records a `capa_action.*` event on the action with ids, sizes,
checksums and codes only, never a name, label or identifier, and advances the CAPA's revision, so
a Verify form drawn before evidence changed is refused as stale. A linked record's label and its
system's name change without the CAPA's revision, so the Verify form also carries
`capa_services.evidence_digest` of the evidence it shows, and `verify_action` holds the action's
links (`signing.hold_links`) and refuses a verification whose evidence no longer matches. The
form computes that checksum from the same rows it draws (`evidence_digest_of`), so a response carries
the checksum of the evidence it shows. The service also checks the complete verification snapshot
and consumes the signing proof. It stores each Verified or Rejected decision in a protected
`CapaDecisionSignature` row, the same history table used for signed plan rejections. A record's identifier,
which holds no line break or control character (`links.identifiers.clean_identifier`), is shown
with every space kept (`.vr-verbatim`); its label and scheme are shown as text, so runs of spaces
and line breaks inside them show as one space. Values that differ only in such spacing, or in
characters that look alike (letters of different alphabets, different kinds of space), look alike
on a page; the signature keeps each exactly as stored. The triggers
`capa_evidence_file_immutable` and `capa_evidence_link_history` refuse deletion and any update but
one withdrawal or one removal, the second also an insert of a link that is missing or person-level
(holding it `FOR SHARE`); `capa_evidence_file_blob_immutable` and
`capa_evidence_download_immutable` refuse any update or deletion; and
`nonconformance_carried_link_guard` now also keeps the record type and person-level flag of a link
a CAPA action carries or carried. Reversing the migration is refused while an evidence file or
record exists. `capa_selectors.carrying` lists a link's CAPA actions on its page.
`capa_views.capa_evidence_downloads` lists the downloads for supervisors as `views.file_downloads`
does, with the same limit: a download whose row was being written when the first page was drawn
can still join the later pages and move a row to the next one.
[CAPA services](../nonconformance/capa_services.py)

Closing a CAPA or a nonconformance is a sign-off by the supervisor who closes it, of
`nonconformance.capa` or `nonconformance.nonconformance`, over what the closing page showed:
`capa_services.closing_facts` (the CAPA's details and investigation, its approved revision, every
action with its kind, text, person, due date, granted extensions counted with the first due date,
what will show it is done, state, marking done, verification or removal and its evidence (files
with size and SHA-256, withdrawn ones marked, and the records linked now), the effectiveness check,
the check its plan planned (`planned_check`), the checks recorded before the one signed
(`earlier_checks`), the nonconformances linked now with their status, and the closing's number) or
`services.closing_facts` (the record, the decision on reported results and the client notice, its
actions, the effectiveness check, the CAPA decision with the CAPAs linked now, its linked records,
related nonconformances and files with their checksums, and the closing's number; never its linked
tickets, which not every reader may open), with the closing note added. Facts hold what the page
showed in words, people by id and name, dates as `YYYY-MM-DD` and times as ISO 8601 in UTC.
`nonconformance/signing.py` holds what the module's signatures share: these helpers,
`facts_digest` (SHA-256 of the facts and the signer's id and name, as the plan approval uses it
too), the refusal messages, and `closing_holds`/`closings`, which show a stored closing as signed
only when its sign-off is `intact()`, means Approved, names this record (in the sign-off and in its
facts) and carries the closing's number. Each closing is a row of `CapaClosing` or
`NonconformanceClosing`: the record (`PROTECT`), its number (from 1, one more at each closing,
unique per record) and its sign-off by id (`sign_off_id`, unique, without a foreign key). Both
pages go through `views._closing_response`, which draws the facts, the record and the signer in
one reading and posts the record's revision and the facts' digest; a posted revision or digest
that differs from a new reading is refused before checking credentials. The refreshed page and
typing kept by the session limit can carry the closing note and exclude signing credentials.
`close` locks the record, checks the role, applies `close_refusal`, locks linked records, recomputes
the facts and checks their digest. It then consumes the proof, inserts the closing row
and sets `closed_at` to the sign-off's time, in one transaction. The CAPA side of a link is always
locked first: a CAPA's closing locks the CAPA, then its linked nonconformances in id order; a
nonconformance's closing locks its linked CAPAs in id order, then the nonconformance (a link
added or removed in between advances the record's revision, which its lock then refuses). So a
CAPA and its nonconformance closing at the same moment take turns, and the second signs the first
as closed or is refused as changed. The people the facts name (owners, action persons, whoever
marked done, verified, removed, checked or decided) and the signer are then held `FOR SHARE` in id
order (the signer's own hold, `FOR KEY SHARE`, lets a save of their name through), and the record,
its people and the signer are read again, never from a relation cached by the first reading, so a
name signed stays the person's name until the closing commits (a rename waits for it). After
them `signing.hold_links` holds the records the facts link (a nonconformance's linked records, a
CAPA's current evidence records) `FOR SHARE`, their systems first and then the links, each in id
order as `links.services` locks them, so an edit of a label or a system's name waits for the
closing, and one committed before it is read by the facts computed again (a signing whose facts
then differ is refused). Related nonconformances' titles are read as they stand when the closing
reads them. A closing is shown as signed only when its sign-off holds every value
a closing of its kind writes, each of its JSON kind (`signing.CLOSING_SHAPES`: the closing note,
the effectiveness result and each action's text never blank, times and dates that parse, nothing
null that closing requires) and agrees with the rules that let it close (`signing._complete`:
action statuses and their history, the effectiveness result, the client notice and its details,
the CAPA decision and the CAPAs linked). An action's evidence has the shape `signing.Since`: absent
from CAPA closings signed before 0007, which still show as signed, and of its shape wherever
present; `_complete` refuses a closing that holds it for some actions but not all. A linked
record's identifier scheme (two records can share a number under different schemes) is signed the
same way: on every evidence record, and on every linked record of a nonconformance closing signed
since 0007 (`Since`; all or none). A CAPA closing's `planned_check` and `earlier_checks` are `Since`
0008 too, and `_complete` requires both or neither, what and from both set or both blank, and each
earlier check's result one of the result labels. A CAPA closing's `recurrence_watch`
(`signing.RECURRENCE_WATCH`, the period in days, 0 when none was set) and the `area` and `source`
of each linked nonconformance are `Since` 0010, and `_complete` requires both or neither: the pairs
the watch watches for are those items with an area (`recurrence.signed_pairs`). A file's checksum
is 64 lowercase hexadecimal digits. The order of its times is not checked: each was read from
the clock of the server process that recorded it, clocks can disagree by a moment, and a genuine
closing must never be hidden. Content this reader cannot read shows as not matching; the page
still draws. The checksum is not keyed, so whoever can rewrite a sign-off can write a well-formed
false one. The audit seal check can detect a rewrite of a sealed record against an independently
retained checkpoint. The `capa.closed` and `nonconformance.closed` events add to their `after` the
closing's number (`closing`), the sign-off's id (`sign_off`), its `meaning`, `signer_roles`,
`signed_at` and `checksum`; the history shows them as Signed closing N. Reopening clears the
record's closing columns and keeps its closing rows. The triggers
`nonconformance_capa_closing_history` and `nonconformance_closing_history` (nonconformance
migration 0006) refuse any update or deletion of a closing; reversing the migration is refused
while one exists, and `reset_demo`'s `TRUNCATE` is not seen by row triggers. A record closed before
0006 has no closing row, and its page says that no signature is kept for that closing. The
demonstration seed's closed nonconformance is closed through `services.close`, so it carries a
signed closing by `demo_supervisor`.

Trend rules and trends (nonconformance migration 0009) live in
[nonconformance/trends.py](../nonconformance/trends.py), with their pages in
`nonconformance.trend_views` under `/quality/trends/`. A `TrendRule` holds its name, the sources it
counts (an empty list: every source), its grouping (`all`, `area`, `source`, `area_source`), its
period (1 to 365 days) and threshold (2 to 999), who wrote it, and its retirement with a reason;
`changed_at`, the moment the services last wrote, changed or retired it. The services compare a
new or changed name with those of the rules in use (`models.compared`: NFKC, spaces collapsed,
`casefold`) under a transaction-level advisory lock (`trends.NAMES_LOCK`), so two saves of one name
take turns and the second is refused; the database itself does not compare names. A `Trend`
(numbered `TRD-` and six digits from its id) copies the rule's revision, name, sources, grouping,
period and threshold when it is reached, with the group (`group_key`, text, compares;
`group_source`, and `group_area` as written on the oldest record counted), the first laboratory day
counted (`counted_from`), `reached_at`, the count and the account that reached it, and later its
decision: `capa_opened` or `capa_linked` with the CAPA, or `no_capa` with a non-blank note
(`trend_decision_complete`). The trend's page says the rule changed since when the rule's revision
is no longer the one copied, even if a change was undone. A partial unique constraint allows one
trend waiting for its decision per rule and group (`trend_one_waiting`). Each record counted is a
`TrendCount` row that repeats the rule, unique per rule and nonconformance
(`trend_counted_once_per_rule`), so the database counts a record once per rule.

`count_rule` reads the nonconformances raised from midnight in the laboratory's zone (`TIME_ZONE`,
whatever zone a caller activated) at the start of `period_start(today, period_days)` (today being
the last day of the period) up to the moment of counting, of the rule's sources, any status, not
yet counted by the rule, groups them (`area_key`, the same comparison as rule names; a blank area is
left out of an area grouping), skips a group with a trend waiting, and records a trend for each
group at or above the threshold with its `TrendCount` rows, a `trend.reached` event (ids and codes
only) and its notices. A count sees the rule's groups as they stood at its clock: a
group whose trend is still waiting, or was decided after that moment, reaches no trend in it, so the
next trend of a group is counted, and dated, after the decision on the one before it. `create_rule` and `change_rule`
count the rule in their own transaction; the scheduled job `count_trends`, which runs before
`send_notices` in [the registry](../jobs/registry.py), counts each rule not retired in a transaction
of its own as the jobs' account, holding the module's switch and locking the rule without waiting,
so a rule someone is saving is left for the next run, as is a rule written or changed after the
run read its clock (its own save counted it then); a rule retired meanwhile is not counted; and it
does nothing while the module is off. A new rule is counted at the moment it was written
(`created_at`, read after the names' lock), so its first trend never comes before it.

Limits of this design, each pinned by a strict xfail in the adopted review tests: a run reads each
record's source and area as they stand when it counts the rule, a moment after its clock, so a
correction committed in between is counted in a trend dated at the run's clock; the times come from
the server's clock, which is assumed not to move backwards (one stepped back can order a revision, a
retirement or a trend before the one it follows); a rule written outside the services has no
`changed_at` and a run counts it as it stands; and the names' lock decides only for services running
at PostgreSQL's default READ COMMITTED isolation, as the application does (a writer at REPEATABLE
READ, or one writing rules outside the services at the same moment, can leave two rules in use with
one name).
Every change holds the acting account, then the module's switch, then locks the rule, or for a
decision the trend; linking a CAPA locks the CAPA first and then the trend, as every change touching
a CAPA and another record does, advances the CAPA's revision and records `capa.trend_linked` on it
(the CAPA's history shows Trend linked). Opening a CAPA for a trend creates it with the origin
Trend through `capa_services`, without linking the nonconformances counted. Each change compares
the revision the form posted and decides from the account read again under those locks: a
supervisor (`desk.permissions.is_supervisor`) writes rules and records decisions, and every staff
role can read the rules and trends visible in its scope. Rule changes are `trend_rule.created`, `trend_rule.changed` and
`trend_rule.retired` events, with the reason; decisions are `trend.decided`.

A trend reached records an outbox notice under the topic `nonconformance.trend`
(`jobs.registry.NOTICE_TOPICS`) for each active staff supervisor or admin with an address, enabled notices and access to
the trend, except the account that reached it and the jobs' account, with the trend's number as its
reference and the event `trend_reached`. At each attempt `prepare_trend_notice` holds the module's
switch, the trend `FOR SHARE` and, without waiting, the recipient's account and roles, and drops the
notice when the module is off, the trend is decided or gone, or the recipient is no longer an active
staff supervisor with an address, notices enabled and access to the trend. It sends the number,
a fixed sentence,
the laboratory's name and a sign-in link to the trend's page. The Scheduled jobs page names the
trend of such a notice, as `Trend reached`, while the module is on and the reader may read trends
(`jobs.selectors.notices_needing_attention`). The release before this one, still serving during an
upgrade, does not know the topic: its send job counts a failed attempt on such a notice and leaves
it to be retried, which this release then sends.

The triggers `nonconformance_trend_rule_history` (a rule is never deleted, its sources, grouping and
author never change, a retired rule never changes), `nonconformance_trend_history` (a trend is never
deleted, what it counted never changes, its decision is written once) and
`nonconformance_trend_count_history` (no update or deletion; an inserted row repeats its trend's
rule, and a trend takes no more rows than its count, read with the trend locked) and the deferred
constraint trigger `nonconformance_trend_complete` (a trend commits with exactly its count of rows,
so none is added after the transaction that recorded it) keep this history.
Reversing the migration is refused while a rule exists, checked with the three tables locked so a
rule being saved is waited for. The demonstration seed (`seed_trends`) writes three rules
as `demo_supervisor` once every example record exists, which counts them as they are saved, and
records No CAPA on the trend of the first.

Nonconformance migration 0012 extends the same records to complaints and tickets.
Apply it before replacing the web and job processes. Finish replacing **all** old processes
before creating a ticket rule. Older workers cannot apply the ticket visibility checks.
Reversal is refused once a ticket rule exists.

A counted ticket keeps its category at the time of counting. Every rule excludes restricted
tickets for every role. A counted ticket's original and current categories must both be
unrestricted. The historical count stays recorded. For each reader, the count of eligible
tickets in their current scope determines whether the trend remains available on lists, CAPAs
and dashboards. The decision
form identifies the set shown by a keyed digest. Decisions and delivery recheck eligibility
while holding the relevant rows. An organization-wide recount below threshold withdraws a
pending trend at the count's time, permitting a later group to reach the threshold. Audit events, notification
text and suggested CAPA descriptions omit the counted ticket identifiers.

Recurrence watches (nonconformance migration 0010) live in
[nonconformance/recurrence.py](../nonconformance/recurrence.py), whose module docstring is their
specification, with their pages in `nonconformance.recurrence_views` under `/quality/recurrences/`
and panels on the CAPA's and the nonconformance's pages. `CapaSettings.recurrence_watch_days` is
the laboratory's period, empty (no watch) or 1 to 730 (`models.WATCH_LIMITS`,
`capa_settings_watch_days`); the product ships no value. `capa_services.close` signs
`recurrence.watch_facts` with the closing and then calls `start_watch`, which writes a
`RecurrenceWatch` for the `CapaClosing` (one per closing) when the period is set and a linked
nonconformance has an area: the period, `started_at` (the sign-off's `signed_at`), `ends_on`
(the closing's laboratory day plus the period, in `TIME_ZONE` whatever zone a caller activated),
`ends_at` (the start of the day after `ends_on` in that zone, fixed at closing), `zone` (that zone,
in which the pages show the watch's days) and `pairs`, the (area as written, `compared` key, source) of the nonconformances linked then,
earliest link first, each pair once. `capa_services.reopen` calls `end_watch` before the CAPA leaves Closed,
which records `ended_at` and `ended_by` on the watch still in force; the trigger
`nonconformance_capa_reopen_ends_watch` ends a watch still running, with `ended_by` empty, when a
CAPA leaves Closed any other way (a release before 0010 still serving during an upgrade). A watch is
in force at a moment from `started_at` and before `ends_at` and `ended_at`: moments only, so a
later change of `TIME_ZONE` changes no match. The CAPA page shows the last day watched
(`RecurrenceWatch.ended_on`: `ends_on`, or the day of the last moment before an early end).

`services._create` (raising a record, also from a complaint) and `services.update_details` (a
change of area or source) call `mark`: for each watch in force when the record was raised whose
pairs contain its `compared` area and source, except a watch of a CAPA the record is linked to now
and one that marked it before, it writes a `PossibleRecurrence` (unique per watch and record,
`recurrence_marked_once`) with the area and source as they stood and who marked it, a
`nonconformance.possible_recurrence` event on the record and `capa.possible_recurrence` on the
CAPA (ids and numbers only), and the owner's notice. Marking advances neither record's revision.
`decide` locks the CAPA, then the mark, compares the mark's revision, and decides from the account
read again under those locks: the CAPA's owner or a supervisor (`can_decide`). It writes the
decision (`recurrence` or `not_recurrence`) with a non-blank note (`recurrence_decision_complete`),
who and when, and records `nonconformance.recurrence_decided` and `capa.recurrence_decided` with the
note as the reason. Every staff role reads the watches and marks; the pages answer Not found while
the module is off. A watch's start and end are `capa.recurrence_watch_started` and
`capa.recurrence_watch_ended` events; an end the trigger records (a reopening by a release before
0010) names nobody and writes no event, the reopening's own `capa.reopened` event being its
record.

An older release serving during an upgrade may still change the owner or reopen a CAPA
without the watches' lock. When a legacy writer holds the CAPA row, the new writer refuses
the save and asks for a retry. Once a correction holds the row, a concurrent owner change
waits. An earlier writer that commits between the watch read and the row lock can still leave
a stale reading. Stop old workers before starting new ones to avoid that overlap. Event
times assume the server clocks do not move backwards.

Reversing 0010 is a maintenance step, run with the application stopped:
beside live traffic (a decision, a notice being sent, any CAPA change) PostgreSQL can choose it as
a deadlock victim, and it then rolls back whole, changing nothing, and can be run again.

The watches' lock (`recurrence.WATCH_LOCK`, a transaction-level advisory lock) orders a closing
against a record raised at the same moment. Closing and reopening a CAPA, changing its owner and
saving the CAPA lists hold it exclusively, raising or correcting a nonconformance shared, each right
after the module's switch and before any row it locks. So a record is raised wholly before a
closing's watch begins (and is not marked) or after it commits (and is marked), and wholly before or
after a reopening ends a watch; a closing signs the period as saved; and the CAPA's owner a mark's
notice goes to stands until the mark commits. A CAPA lists form without the period field (drawn by the
release before) is given the period read when it is posted, saved only at the revision that form
showed, so it keeps the period, also when it is drawn again after a refusal. An early end falls
from the watch's start to before its natural end (`recurrence_watch_ended_while_running`).
Reversing 0010 takes the watches' lock and then the CAPA table before the others, as the changes
that write watches do.

A mark records an outbox notice under the topic `nonconformance.recurrence` (event
`possible_recurrence`, the CAPA's number as its reference) to the CAPA's owner when an active staff
account with an address who wants notices, other than the account that raised or corrected the
record and the jobs' account. At each attempt `prepare_recurrence_notice` holds the module's switch,
the mark `FOR SHARE` and, without waiting, the CAPA, the recipient's account and roles, and drops
the notice when the module is off, the mark is decided, or the recipient is no longer the CAPA's
owner and an active staff account with an address who wants notices; otherwise it sends the two
numbers, a fixed sentence, the laboratory's name and a sign-in link to the CAPA's page. The
Scheduled jobs page names the CAPA of such a notice, as `Possible recurrence of a closed CAPA`, on
the same terms as a trend's.

The triggers `nonconformance_recurrence_watch_history` (a watch is never deleted, belongs to its
closing's CAPA, what it watches, its id included, never changes and its end is recorded once) and
`nonconformance_possible_recurrence_history` (a mark is never deleted, what was marked, its id
included, never changes and its decision is recorded once) keep this history. Migration 0010 rewrites no row and
leaves the period empty; reversing it is refused while a watch exists or a period is set, checked
with the three tables locked. The demonstration seed (`seed_capas`, `seed_recurrence`) sets a period
of 180 days and, when no watch exists yet, works a labelling CAPA in specimen reception through to a
closing about 170 days ago, whose watch marks a record raised 40 days ago in the same area and
source, left waiting for its owner's decision.

The directory import validates CSV rows and presents their proposed changes. On confirmation it
checks the preview against current records and applies the file atomically with audit history.
The import does not provision accounts. [Importer](../dataimport/importing.py)

### Quality indicators

Indicator reads and writes require an active human staff account with the supervisor or admin
role and access to every region, with the nonconformance module enabled. The same gate covers
the owner lookup, Due, history and exports. Ticket-derived figures begin with ordinary staff
ticket scope and explicitly exclude restricted categories on every read, including readings of
past months. The application serves the resulting aggregates and keeps ticket identifiers and
computed figures out of indicator history. [Indicator services](../nonconformance/indicators.py)
[Monthly readings](../nonconformance/indicator_readings.py)

The first month and interval anchor the schedule in the deployment time zone. Retirement includes
the retirement month and shortens the final period when needed. Manual entries and reviews are
unique per indicator and month or period. Later saves lock the indicator and checks its revision
so another change to the indicator, a value or a review can invalidate an open form. A correction
updates the current row and commits a new record revision and attributed audit event together.
PostgreSQL protects each record's identity, the original measurement settings and the revision
sequence. The Due query selects the earliest completed period awaiting review for each eligible
indicator under the same schedule. [Review periods](../nonconformance/indicator_periods.py)
[History adapters](../nonconformance/indicator_history.py) [Due source](../due/indicators.py)

### Service risk reviews

The assignment and reviews are append-only. The parent risk is the lock shared by reviews and
Due reminder delivery. A reviewer reads the latest decision after acquiring the lock, since
appending a review leaves the parent row unchanged. A retirement has no next date. Only a risk
with no reviews uses the first date. Each scheduled review has its own reminder identity even
when a later review reuses a date. CAPA eligibility is checked under lock when the link is added.
[Service risks](../nonconformance/risks.py) and [Due source](../due/quality.py).

### Proficiency testing register

The register records external program events under the nonconformance module. It keeps the
supplied score as text and the supervisor's outcome as a separate field. Existing quality role
checks and signing services govern writes. Changes check the event revision and record history in
the same transaction. The signed facts identify the event, assignments and performing laboratory.
The director's review also binds the analyst's attestation. A change to an event before evaluation
clears its current sign-off references. The original receipts remain in the record's history.
The first unacceptable evaluation opens its linked nonconformance in the same transaction.
Subsequent evaluation corrections keep that link.

[Register services](../nonconformance/proficiency.py) and
[record history](../nonconformance/proficiency_history.py).

### Personnel records

Personnel reads, writes, file downloads, history and Due share the Training module gate
and check the person's current access. Active human staff can read their own records.
Administrators can read any personnel record. Supervisors can read the records of staff
assigned to them while they hold the supervisor role. Existing training and competency
visibility follows its own policy. The Controlled documents switch and per-version access
also govern whether a position link is visible in the record and its history.

Only administrators change supervisor assignments. Administrators and the assigned supervisor
maintain credentials and position descriptions. Mutations recheck current access and revisions
and save the change with its attributed history in one transaction. Earlier credential evidence
remains stored when the current file changes. Downloads scope the file to its credential and
person, verify the stored digest and record access. General change and access records use
references that omit personnel details.

[Personnel services](../training/personnel/services.py)
[Access and selectors](../training/personnel/selectors.py)
[Record history](../training/personnel/history.py)
[Evidence downloads](../training/personnel/evidence.py)

### Staff declarations

Declarations share the personnel scope and Training switch. Current scope applies to every
route into the record, including comparisons and exports. A manager can create one assignment
per selected person in one transaction. Services recheck account eligibility, the module switch,
the named supervisor and the assignment revision before saving changes with their audit events.

Each assignment fixes the wording and interval. A response binds the signed content, the
signer's identity and the dates to a receipt. Responses and reviews are append-only. A later
response or stopping the assignment preserves the need to review an earlier disclosure.
The next signing date appears in Due for eligible active assignments. The register holds
private review work, and general audit rows use record references without declaration text.

[Declaration services](../training/declarations/services.py)
[Signing](../training/declarations/signing.py)
[Record history](../training/declarations/history.py)

## User experience

Django forms and template components provide the same labels, error feedback and keyboard
behavior across pages. List filtering, sorting and pagination run on the authorized queryset.
DataTables manages column presentation. Favorite and recent menu destinations use only known
staff navigation keys, never record links or queries. The menu resolves each shortcut against
the destinations available in the current response. Table layout and other presentation preferences belong
to individual accounts: stored in the database ([core/preferences.py](../core/preferences.py)),
read once for each request and never copied into the session, because two tabs of one sign-in
can answer at the same moment and each saves its whole session as it ends. A change made in the
page (a column shown or hidden, a favorite added or removed) is posted at once (`static/js/preferences.js`,
with `keepalive`, so that it completes when the page is left); two changes of one setting made
within a moment of each other, in one tab or two, each write the setting as they are handled: the one
written last is kept, which can differ from the order they were made, and a refusal answered late
can still say a setting was not saved after a later save of it succeeded. Every save compares
with what is stored, not with what the request read: a list's page size and sort, and the What's
new mark, are combined with the stored value holding its row, and a list saves only the page
size and sort it applied with valid filters, once the response is ready (not a sort it does not
offer, not with refused filters, nothing for a lookup or an error). A list's links and forms
re-send only what the person chose on that page, not values added from their saved settings,
so they put back no value the person did not choose there; an empty page size or sort (a filter
form's unset field) counts as not chosen. The staff queue's ticket links and its Save view add
the order the queue showed (`order` in their `list` value), which Previous, Next and the stored
view use, while every way back from the ticket drops it. A sort the queue offers takes precedence
over `order` (in a value the queue builds they are the same); an older address with a typed
`order` and a missing or retired sort follows the `order`. A ticket page carries no `list` value
over 4,000 characters, or with more parameters than a request may carry besides the one `order`;
Save view takes the whole value and stores only valid filters. The queue's own links assume
Django's limit of 1,000 parameters, which this project does not change: a deployment that lowers
it below the queue's filters plus a saved view's id gets refusals from those links. Changes to
several tickets post to the queue's address as chosen and return to it; a refused change is drawn
as a GET of that address after the change (the saved page size and sort, the saved views and the
teams read then), saving nothing. A saved view's order
is applied by the queue, not sent as a sort, so opening the view saves no sort for the person
(an address from before this change that carries the sort is a choice, as it was), and a way
back to the view applies its order again unless the person chose a sort there. The order shown is
the sort chosen on the address, else a saved view's offered order, else the person's saved sort,
else the list's default; a chosen sort the list does not offer shows the default. Saved views' audit events written from this change on record that a view
keeps a search, not its text; events written earlier keep theirs (history is not rewritten). A person keeps at most 300; an
addition counts and inserts holding that person's additions lock, a transaction-level advisory
lock keyed like the access gate, so two at the same moment cannot both take the last place,
while changing or removing a stored one takes no lock. The count needs READ COMMITTED, Django's
default; a save checks its own transaction's isolation and is refused in one with an older
snapshot. The first page's What's new mark is recorded as that page is drawn, for the account it
is drawn for: it can take a last free place before the page's list choice is saved, and it is
kept when the page is then replaced (an address without its trailing slash draws a 404 page
before redirecting) or fails after drawing the top bar, unless the page was drawn inside its
own reading (a ticket page or the dashboard), which discards it, or `ATOMIC_REQUESTS` rolls
the request back. A
mark drawn for an account deactivated meanwhile still records, for that account only. The seen
mark keeps at most 400 entry ids; ids of another release's entries, whose dates this process
does not know, are kept until that bound, ahead of a visit's own ids when theirs is the newer
mark. A page drawn for an account removed at that moment, What's new included, draws without
recording its mark (the preferences table's reference to that account; the transaction writes
only that person's rows). A save the preferences refuse (the limit of 300, an isolation other
than READ COMMITTED, a row changed under every attempt) leaves the page as drawn without
recording the visit; a database failure, also of another table's reference, is raised, and
under `ATOMIC_REQUESTS`, which this project does not use, the removal shows only when the request
commits, so that page fails. A stored mark that does not read back exactly as written, or cannot
be written back at all (a JSON number beyond double precision or range, which the application
never writes), is not repaired by a page's first mark: it counts as none until a What's new
visit with entries to mark replaces it. A stored page size that is not a whole number counts as
none, and choosing that size replaces it. A stored value Python cannot read at all (an integer
of more than 4,300 digits, which only another writer can store) fails that person's pages until
it is removed. Processes of an earlier
release take no such lock and keep a copy in the session, so while a deploy replaces processes
one by one the limit and the next-page guarantee hold only between processes of this release.
[UI standards](ui-standards.md)

Page help is versioned content selected by the authorized page's route and variant. Downloads
and POST actions are explained on the pages that invoke them. Staff What's new and the generated
changelog read the same entries from `changelog.d/`.
[Page help](../docs/pages) and [release notes](../CHANGELOG.md)

## Deployment and recovery

The Docker image runs Gunicorn and serves static assets through WhiteNoise. PostgreSQL holds the
persistent data. Migrate once before serving a new release, and keep migrations compatible
with any older instances still serving traffic. Publish subsequent schema changes as new
migrations. For the signing upgrade, drain old writers before reopening the service under the
new policy. Schema compatibility lets an old worker write using its old signing rules. It does
not enforce the new rules. Follow the [signing upgrade procedure](operations.md#upgrade-for-electronic-signatures)
before serving production traffic. The [record history upgrade](operations.md#upgrade-for-record-history)
also needs old writers drained so each covered change commits a revision.
[Field encryption activation and rotation](operations.md#activate-field-encryption-at-rest)
require a maintenance window and replacement of any older writers before reopening service.
A code rollback does not reverse a migration.

`/health/` checks the process and `/ready/` checks database readiness. The normal deployment and
the resettable demonstration have separate Blueprints. Only the demonstration enables the reset
command. A reset checks the database's identity and schema, locks application tables and
reseeds in one transaction. Operators choose their host, mail delivery, backups, retention,
recovery objectives and access policy. [Deployment](../README.md) and [operations](operations.md)

## Verification

Run server tests with PostgreSQL, collect static files before testing templates, and exercise
staff and portal journeys at desktop and phone widths. Use a separate database for restore
checks. The contributor guide lists the test commands. [Contributing](../CONTRIBUTING.md)

The demo deploys after the secret scan on a push to `develop`. Pushes to `main` also test the
packaged application and run static analysis. The [security policy](../SECURITY.md#what-is-checked)
lists the triggers and scope of each scan.
