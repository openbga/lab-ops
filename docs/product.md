# OpenBGA Lab Ops product scope

OpenBGA Lab Ops is a client-services desk for laboratories. Each installation serves one
organization and its clients, with one or several performing laboratories. Staff handle calls,
pickups, supply orders, questions and complaints in a shared desk. Clients can ask for a service, exchange messages with the
laboratory and follow their tickets from a phone or desktop.

A ticket can concern an organization, a site, a contact or an internal issue. It can refer to
an order, accession, sample, report or invoice in another system. Testing, result reporting,
billing and critical-result notification stay in the laboratory's own systems. Patient and
specimen records are optional. See the [workflow guide](workflows.md) for staff and client
tasks and the [roadmap](roadmap.md) for planned work.

## Client records

Staff keep each organization's account code, sites, contacts, parent organization, account
owner and external identifiers. Contact responsibilities and sites help staff reach the right
person. A contact and a sign-in account are separate records. Staff can preview and import
organizations, sites, contacts and external organization identifiers from CSV files. Each file
is applied as one change. Organization and site addresses can record a country. The client list
filters by country, and CSV imports accept country names or two-letter codes. Importing a
directory never grants someone portal access.

## Regions and performing laboratories

An administrator groups countries into regions. Each country belongs to at most one region.
The organization starts with one performing laboratory and no regions. Each team belongs to
one performing laboratory. A laboratory has its own address and time zone and can record
the regions it serves, either named regions or all regions. The placement rules choose the
destination team, and access follows the ticket's saved region and performing laboratory.

At intake, a ticket records the site's country, then the client organization's country if
the site has none, then the country entered at intake if available. It records the active
region mapped to that country and the performing laboratory of the team that receives it.
Directory changes leave the ticket's country and region as recorded. Staff can correct the
country with a reason and the ticket takes the current region for that country. A supervisor
or current team lead can move work to another performing laboratory by assigning it to a
team there and recording a reason. The ticket keeps its number and history through the move.

Adding a region or another performing laboratory enables location fields and filters in the
desk. Staff can filter and group tickets by region or performing laboratory.

Every staff role can open a laboratory's profile by selecting its name in **Regions and
laboratories**. Each laboratory has its own location, contact details, logo, security and privacy
contacts, director, certificates and profile history. Administrators can edit these records and
see the regions served and active teams. The **Laboratory setup** dashboard counts expiring and
expired certificates, licences and accreditations across all laboratories. The count opens the
matching entries. Staff can also filter a laboratory's list by type.

Administrators can name a staff owner and attach a copy of the issued document. Staff can
download it. Downloads are recorded. A change or removal needs a reason. Replacing a file or
removing a listing keeps the earlier evidence. The latest 20 profile changes can include links
to those files. The laboratory verifies the issuer and scope.

The original performing laboratory supplies the name, address, phone, email and current logo on
the client portal home. The deployment name used in the application header, the retention
statement and the deployment time zone apply to the organization.

### Quality records by performing laboratory

Nonconformances, CAPAs, proficiency testing events, internal audits, audit programme items,
external assessments, controlled documents, equipment and recurring checklist templates record the
performing laboratory concerned.
**Whole organization** applies across laboratories and is the default for earlier records. New
records start there unless the
form offers the active laboratory of the source. Inactive laboratories stay on existing records
and remain available in list filters. The performing laboratory is independent of the responsible team and the audit's
written scope. Staff use their existing quality roles across the deployment. A linked ticket
continues to use its own access rules.

Lists filter and sort by **Performing laboratory**. The quality and audit summaries give counts
for each laboratory and for **Whole organization**. Findings use their audit's laboratory.
Programmes are found by the laboratories on their current items. New signatures that include the
laboratory keep it as part of the signed facts. Earlier signatures and their checksums are
preserved.

## Ticket taxonomy and presets

A category groups similar tickets and proposes a priority and team. It can also flag complaints,
restrict visibility and offer a client-facing label for the portal. Administrators can load
common categories and add clinical, toxicology, environmental, manufacturing quality control
or biorepository presets. Loading a preset again preserves local edits. Laboratories set their
own teams, intake guidance and service targets.

An administrator with unrestricted region access manages **Ticket tags** under **Setup**.
Staff can use the same tag across categories and choose a **Tag** filter in **Tickets** or a
saved view. Staff with ordinary ticket access can use **Edit tags** before the ticket closes.
Changing a tag selection requires a reason. Renaming a tag keeps its use on tickets and in
saved views. Retiring it prevents new use and keeps the tag where it already applies, including
in filters. Tags are for the staff desk.

**Problem reasons** gives staff a list of reasons to use on tickets in the sample problem
and requisition information categories. An administrator with unrestricted region access manages
the list. Staff with ordinary access to a ticket can optionally record one reason for its
category before the ticket closes. Replacing or clearing an existing reason requires an
explanation. If the ticket has a saved problem reason, changing its category clears the
reason and requires an explanation. Renaming a reason preserves its identity, and retiring it keeps it on tickets
that already carry it while ending new use. The client portal does not show these reasons.

## Tickets, life cycle and rules

Each ticket has a permanent number, a team, a category, a status and a priority. Its assignee,
if any, must be an active member of its team. When the assignee leaves the team or their
account is deactivated, work that is still open or resolved returns to the team's queue.
Among staff with access to its location, a restricted ticket appears only to the responsible
team's members and supervisors. In the client portal it appears only to the account that raised it.
Staff the laboratory names can temporarily read certain restricted tickets with emergency
access (below). Privacy tickets always require ordinary access and Can view patient information.

| Status | Who acts next |
| --- | --- |
| Open | The laboratory works the ticket. |
| Waiting on client | The laboratory needs information or action from the client. A client reply reopens it. |
| Waiting on third party | The laboratory awaits someone outside the conversation. |
| Resolved | Staff have recorded an internal resolution summary. A client reply reopens it. Staff can reopen it with a reason. |
| Closed | The status is final. Staff can record time or add an internal note. The client can open a linked follow-up ticket. |

An administrator can have resolved tickets close automatically a set number of days after they
were resolved (from 1 to 365; none by default). The scheduled jobs close them under the same
rules as closing by hand, so a complaint stays resolved until its review counts. The timeline
names the "Scheduled jobs" account and the period, and a page of the ticket opened before the
close can no longer save. Once the organization adds a second laboratory, ticket age, waits and
automatic closing use the performing laboratory's local day. The deployment time zone supplies
the default.

### Shift handovers

On an open or waiting ticket, select **Add entry** to reach **Reply or add a note**.
Choose **Note**, write the next step and select **Flag for shift handover**.
In **Tickets**, **Shift handovers** shows the tickets in your current teams that you
can open through ordinary access and that have at least one pending handover. A ticket
is counted once. When it moves to another team, the queue entry and pending labels on
the ticket move with it. Staff who retain ordinary access can still read the notes.

Another member of the ticket's current team can select **Acknowledge handover** on
each pending note. The conversation keeps the author and time of the note and the
person and time of the acknowledgement. Resolving the ticket or closing it as a
duplicate clears pending handovers and records who cleared them and when. Reopening
the ticket keeps those handovers cleared. The handover flag and acknowledgement leave
the ticket status, callbacks and service clocks as they are. Pending handovers are marked
for current team members with ordinary ticket access on the ticket and in its export.
Once acknowledged or cleared, the outcome is visible to all staff with ordinary access.

### Duplicate tickets

Staff with ordinary permission to change both tickets can close a duplicate and link it
to the ticket that continues. Both tickets must be different, still open for work and in
the same client organization. Closure requirements still apply, including independent
review of a complaint. Staff review both tickets and give a reason. A change to either
ticket during review requires a new review before saving.

A ticket that already has duplicates cannot itself be closed as a duplicate. A continuing
ticket can have multiple duplicates. Each ticket keeps its own conversation and files.
The closed ticket shows **Closed as a duplicate**. Its link to the continuing ticket, and
the continuing ticket's **Duplicates** links, appear only in the reader's current ticket
scope on the staff desk or client portal.

### Ticket record export

Active staff with ordinary access can select **More > Export ticket** on an open or closed
ticket. **Printable record** opens a staff record in the browser. It includes the ticket
details, conversation with internal notes and logged contacts, available form answers and
history, verified approval signature summaries, file list and timeline. Supervisors and
administrators also receive the scoped audit history. Each export covers one ticket.

**Download ZIP** packages the same readable record and its stylesheet with permitted original
attachments and a SHA-256 checksum list. Only supervisors and administrators can receive
withdrawn attachments in the ZIP. Both formats show scan status. The ZIP leaves out files
awaiting scan or quarantined, including withdrawn files. Both formats name who exported the
ticket and when. The application records each completed export and the sensitive reads it made.

**Include patient information** starts unchecked. Staff with **Can view patient information**
may select it to add current patient-marked answers and active person-level keys. The
laboratory's existing confirmation policy applies. Protected answer history and removed
keys stay out. The conversation, filenames, files and other free text can contain personal
information regardless of the setting. Staff check the request's scope and review the record
and files before sharing. The export sends nothing to the client or any other recipient.

### Working from a queue

Tickets shows the queues available to the reader. Each count covers the tickets that would
open in that queue at the time shown. Sorting by service clock groups tickets by clock state.
The counts and clocks update on the next reading. A person's saved filters, order and page
size still apply when they return.

Staff can turn on Split view and Keyboard shortcuts independently. Both start off. With
JavaScript on a screen at least 1,200 pixels wide, Split view opens a ticket alongside the
queue. A smaller screen opens the full page. Both use the same access checks, record the
opening and reject saves to a ticket changed in the meantime. Moving a highlight with the
keyboard records no opening. A shortcut can start an entry. The writer still sends it.

In Tickets, Time worked filters for tickets with or without recorded minutes. Staff can show
the Time worked (min) column and sort by the total.

Staff can export the Tickets queue as CSV. The export rechecks ordinary ticket access and
uses the view, filters and order currently applied to the list, across all pages. The CSV has
a fixed set of operational columns. Subjects, messages, form answers, staff notes, contact
details and external keys are excluded.

### Ticket rules and decision tables

Administrators can set one or more triggers for a desk or portal ticket rule. For example,
a rule can run when a ticket arrives or when its priority changes to Urgent. Either trigger
uses the same conditions and actions. If one edit matches several triggers, the rule acts
only once. With no conditions, any matching trigger is enough.

Conditions can test a category, its group, the channel, priority, organization, site, form
or a structured answer. With locations configured, rules and decision tables can also
test country and region.
Free text and patient-marked answers are excluded from rule inputs. Changes can also test
previous and new values. The administrator can try the rules on sample values without
changing a ticket.

One event-driven engine evaluates placement rules, ordinary ticket rules and their decision
tables. A pass uses the same input for every rule. Ordinary rules run in their configured
order, with the last applied value for each field taking precedence. An administrator can end
the pass after a rule acts. An inactive destination or a lookup with no matching row leaves
the ticket unchanged for that rule. Without regional setup, a team explicitly chosen by
staff at intake takes precedence over a rule's destination.

### Placement at intake

After adding a region or a second laboratory, administrators can configure **Placement rules**
for new desk and portal tickets. The application assigns the team at intake. A rule chooses a team and, through it, the performing
laboratory. It can match a country or region, a category or category group, and one answer
from a choice field that does not hold patient information. Empty conditions accept any value. Rules are tried by
specificity, first country, region or any place, then category, group or any category, then
whether a form answer is required. Rules of equal specificity keep their publication order.
The first match with an active destination ends the intake pass. If none places the ticket,
ordinary intake rules can set the team. Otherwise the category's team or the default team applies.

Administrators can try invented inputs, see rules that cannot place a ticket, and preview
CSV imports before publishing. Two active placement rules cannot have identical conditions.
An edit or permanent retirement applies to future intake. The ticket retains the original
placement revision. A supervisor or current team lead can make an exception by changing the
team and recording why. Correcting a country or a choice answer leaves the original decision
in history and prompts a supervisor to check placement. The manual transfer or exception
takes precedence over assignment rules.

### Decision tables and later events

A rule may instead read a decision table. Each CSV column is an input or an output. An
empty input matches any value, a number can be a range and at most one row may match.
The administrator checks a preview before importing and can export any earlier version.
The ticket keeps the rule revision behind a change. Administrators and supervisors see only
runs for tickets they can open. A run records the outcome, including the table version
and row when one was used, without message text or form answers.

An assignment, status, priority or category change, a client reply through the portal or
ticket email, a form correction or an approval decision can start a pass. A scheduled job
checks how long a ticket has been in a status or without an assignee and whether a service
target has passed. A rule that runs only after intake can add an internal note. An automated
team change after intake stays within the performing laboratory and clears the assignee.
The **Automation rules** account records these later actions. A rule cannot choose a
person, change a status, decide a complaint, close a ticket or cause another pass.

A rule can combine routing and staff email, including when a ticket first arrives. The
application selects recipients after routing. Each eligible person receives at most one
notice per rule run, even if selected by name and role. The email contains the ticket
number and a sign-in link. Delivery requires current access to the ticket.

### Entries and visibility

A staff reply appears in the client conversation. Internal notes and logs of calls and other
outside contacts stay with staff. The application records which capacity the author acted in.
Entries keep their original text. A supervisor can withdraw a reply or a file from client view
with a reason. A file inherits the visibility of its entry and the ticket. A client can
download an available file only while the file and its parent reply are both visible.

### Attachment scanning

The deployment can enable scanning for uploaded ticket files, retained mail attachments,
nonconformance and CAPA evidence, internal audit files, controlled document versions, Lab eVal
evidence, agreements, personnel credentials, laboratory certificate evidence and logos.
A new file is held as **Awaiting scan** until checked. Turning on scanning also holds older
uploads without a result while the scheduled job catches up.

**Scanned (clean)** means the configured scanner completed the check without a detection.
The reader still needs ordinary access. **Quarantined** means the scanner detected a threat or
the file did not match its recorded size or checksum. The reason is shown where the file record
is visible. Pending and quarantined originals cannot be downloaded, displayed or included as
originals in exports, even by a supervisor. Withdrawal and correction follow their usual
permission rules. The scan preserves existing record history and signed facts.

When scanning is off, files without a request are labeled **Not scanned**. The usual
format and access checks apply. Turning scanning off keeps queued and quarantined files held.
See [Attachment scanning setup and recovery](operations.md#attachment-scanning).

### Following tickets and mentioning colleagues

Staff with ordinary access can follow their own choice of tickets, including closed tickets.
Followers can receive email about client-visible replies from either side, status changes and
assignment changes made by someone else. Choose **Unfollow ticket** to stop those updates.
Following starts off and does not change access to a ticket.

In **Note**, staff can select **Mention colleagues** to send a notice to specific colleagues
who already have ordinary access to the ticket. The notice is available even when the colleague
does not follow the ticket. The mention and the note stay within the staff desk. A colleague
must sign in and open the ticket to read the note.

### Reply templates

Staff with ordinary access to a ticket can insert a template into a reply or internal note.
The picker shows templates for the selected kind of entry, available to all staff or to
members of an active team they belong to. The same membership rule applies to supervisors
and administrators. On a closed ticket, only note templates are available.

A template can use `{ticket_number}`, `{client_name}` and `{laboratory_name}` for the ticket
number, client organization name and performing laboratory name. A template is available
when the ticket can supply every value it uses. Inserting it adds plain text to the draft.
Staff can edit the result before saving the entry. Switching an internal draft with a message
or files to a reply asks for confirmation before keeping that content in the client-facing draft.

An active staff administrator with unrestricted region access manages templates under **Setup**.
Templates have attributed revision history. Changes and retirement require a reason.
Retirement is permanent and removes the template from selection while keeping its history.

### Time worked on a ticket

Staff with ordinary ticket access can record their own time separately or with a reply,
internal note or logged contact. Each entry records whole minutes, the date of the work and an
optional work note. The date uses the performing laboratory's time zone after a second
laboratory is added, and the deployment time zone before then. Staff can record or correct
time on resolved and closed tickets. The worker or a supervisor with access can correct the
date, minutes or note with a reason. Entering zero cancels the entry. The ticket keeps every
version with its author and timestamp. Only current versions count toward staff and ticket
totals. Recorded time and notes stay on the staff desk. Elapsed time to resolution is the
time between ticket opening and its current resolution, including waits.

An administrator with unrestricted region access can make recording time a condition of
resolution for all or selected categories. The requirement starts off. When it applies,
the ticket needs at least one current minute when it moves to Resolved. A later correction
leaves that status in place.

### Standing pickups

Staff who maintain a client site's records can schedule recurring pickups, such as collecting
office correspondence. A schedule specifies weekdays, a first date, an optional last date, and
a same-day window in the selected time zone. The scheduled job opens one ticket on each service
date. The ticket follows standard routing and service targets. Use a pickup form for a
one-time request.

Staff with ordinary access to the ticket record whether the pickup was collected or cancelled.
A reason goes with every decision or correction. The pickup has its own outcome, even on a
closed ticket. A missed window remains on record after a late decision. The job prepares notices
for eligible staff responsible for an unresolved pickup. Clients with access to the ticket see
its window and outcome in the portal. Reasons, staff names and notice details stay on the desk.

To change a schedule, stop it with a reason and create its replacement. Stopping ends future
ticket generation. Previously opened tickets and their history remain available.
[Standing pickup workflow](workflows.md#schedule-and-follow-standing-pickups)

### Complaints and feedback

Staff can mark a ticket as a complaint. The assignee or a supervisor records whether to
investigate, the rationale, findings, actions and communication of the outcome. Closing a
complaint requires a review by a supervisor who has never been its assignee and has never
recorded or revised its investigation decision. The application checks independence again when
closing. Assign one account to each person so the review history identifies the individual.

### Ticket forms

Laboratories can create several forms for one category. Each form has a client label, instructions
and fields, including choices, dates, numbers, confirmations and catalog items with quantities.
Fields distinguish answers supplied by clients, details staff share with clients and staff-only
details. Staff taking a call can record that a required detail is missing and fill it later.

In **Ticket forms** under **Setup**, an administrator can offer a form to selected
**Organization types**, **Named organizations**, or both. A client qualifies if its current
type is selected or the organization is named. With both lists empty, the form itself
allows every organization and tickets without an organization. An organization
without a recorded type qualifies by name or when both lists are empty. The same choices
apply to staff intake and, when enabled, to the portal. A portal account uses its own
organization. Changing an organization's type can change the forms it can use for new tickets.

An administrator can offer a catalog to everyone or name the organizations that can use
it. For a new ticket, the organization must qualify for both the form and every active
catalog used by its active item-list fields, including staff-only fields. A catalog with
named organizations requires a matching organization before staff can open the form.
Separate forms in the same category can offer different catalogs. For example, one form
for Cedar Office can offer envelopes while another for Elm Office can offer labels.

An administrator can link one [instruction for clients](#client-instructions-library) to a ticket
form while Controlled documents is on. The form offers a download when the instruction has an
eligible version in effect. It follows the document as new versions take effect. The link applies
to the form as clients open it.

Tickets preserve the form and field labels and values as captured. Staff correct a value with
a reason and can see the earlier record. A change to a form's definition requires the person
entering answers to review the current form. A closed ticket's form values are frozen.
Deactivating a form, field or item preserves historical tickets. **Request again** copies only
eligible client answers from a ticket the account may read, while the account's organization
can still use the form. Dates, times, confirmations and patient information must be entered
again. After an organization loses a catalog offer, existing tickets keep their ordered
items and history. Staff can keep those quantities, reduce or remove them, and correct
other details. Adding or increasing items from that catalog requires a current offer.

A laboratory can mark a form field as holding patient information. Staff need an explicit
grant to enter, reveal or correct it; emergency access (below) lets staff the laboratory names
reveal it on one ticket for a short time. A reveal is audited. Where the laboratory turns it on, the
first reveal in a session also asks the person to confirm it is them (Security settings and
contacts, below). A portal account may see a
patient-marked value if it may read the ticket and the field was, and still is, visible to
clients. Enable those fields only when that audience should see the information.

### Supply order fulfilment

A ticket shows **Fulfilment** when it has a current item list with quantities that clients
could see when it was recorded and can still see, and that is clear of patient-information
marks both at capture and now. This works on custom forms and existing tickets. The order
starts as **Requested**. The desk, portal and printable ticket show the requested, supplied
and remaining quantities in the units recorded on each item. Older orders with only a
status keep that status. Their supplied and remaining quantities are unknown until staff
confirm the totals.

Staff with ordinary ticket access can use **Update fulfilment** on open, waiting or
resolved tickets. They can mark work **In progress**, cancel the order or record how many
of each item they supplied. A partial supply makes the order **Partly filled**. It becomes
**Filled** when every line is complete. Staff cannot supply more than remains on any line.
A correction records a new supplied total. History keeps the earlier figures, who made
each change, when and why. Fulfilment leaves the ticket status unchanged.

Each approval step must be skipped or have a successful decision covering the current item
answers before staff record or correct quantities. **Approved with changes** qualifies
where available. A changed order returns to **Requested**. Staff must review earlier
supplies against the new order. A line on the same item list with the same catalog item
and unit keeps its supplied total. Staff can check removed items during review. If the
new request is smaller than the amount already supplied, the actual total stays on
record. That line has zero remaining. After review staff can supply the other items.

### Low stock for client supplies

An active team lead can open **Supply stock** on their team page and count catalog items for
that team’s performing laboratory, including items without orders. The lead can search catalogs
offered to every client or to organizations within their access. Each count records the day,
quantity, catalog unit and an optional minimum. A count at or below the minimum displays
**Low stock**. A new count replaces the current reading and preserves the earlier entries.
A correction to the last count can amend its date, quantity or minimum and requires a reason.

On a supply order, active members of the responsible team with ordinary ticket access see their
laboratory’s latest count, unit and date beside the item. **Not counted** means there is no count
for that laboratory in the order’s current catalog unit. The count history retains the original
units when the catalog changes. The portal shows the client’s order quantities. Fulfilment
leaves stock counts alone. The laboratory handles purchasing and shipping.

### Links to external records

A link stores a source system, type and identifier. The same source record can be referenced by
multiple tickets, organizations and nonconformances (Nonconformance and corrective action, below),
and the link's page lists them: the tickets its reader may read, and the nonconformances while
that module is on. Non-person links can have an HTTPS address on their system's
configured host. Staff choose which links a client sees. Removing a link keeps its history.
Links on a closed ticket are frozen.

A ticket can have one person-level link for a patient, participant or donor. Its key is masked,
has no URL and is never shown to clients. Showing the full key or searching for an exact key
requires the patient-information capability, or emergency access on that ticket for showing the
key, and creates an audit event. Prefer an order,
accession or sample reference when a person-level key is unnecessary. A nonconformance never
carries a person-level link.

### Service clocks

First-response and resolution clocks use the most specific applicable target. A target
for the performing laboratory takes precedence over one for any laboratory. Within that
choice, a target for the ticket's region takes precedence over one for any region. The
remaining order is category and priority, category, category group and priority, group,
priority, then a general target. A target can use a business calendar with local opening
hours and holidays, or run around the clock. A new ticket without an applicable target has
no clock.

A staff reply or a logged contact that reached the client meets first response. A phone call or
walk-in logged at intake meets it immediately. The resolution clock pauses while waiting on the
client, and while waiting on a third party if the target allows that pause. Time spent resolved
is excluded if the ticket reopens. Changing category or priority recalculates outstanding clocks.
Existing due times survive an edit to a target. A running business clock keeps its saved
time zone. On transfer to another laboratory, elapsed time stays counted on the earlier
calendar and the remaining time uses the newly applicable target and calendar. A missed
clock stays missed. An existing clock continues on its earlier target if no target applies
at the destination.

When a running clock passes its due time, the scheduled jobs send one email notice to the
assignee and the leads of the ticket's team, or to every member of the team when it has neither.
A clock gets one notice each time it runs past its due time: resolving and reopening a ticket,
or a change of category or priority that moves a due time, starts that clock again. At the due
time itself a target is still met; a notice waiting to be sent from an earlier run of the clock is
dropped. Clocks already past due when a deployment installs this
release get no notice for that breach. The ticket itself does not change.

## Electronic signatures

At each signing, enter the current username and password for the signed-in staff account. If the
laboratory requires an authenticator code for signing, enter a fresh code from the account's app.
Each signature requires a fresh check. Sign-in, emailed codes, recovery codes and other account
confirmations cannot supply the signing details. If your account has no password or lacks a
required app, set it up before signing.

The signed record shows the signer's printed name, the meaning and the date and time with its time
zone. A sign-off binds the facts and the record signed to the signer and their roles at that time.
It also keeps the record and policy revisions, the types of signing details checked and the method
used to sign in to the session. It keeps no typed credentials. Records signed before this information
was collected keep their original evidence. A changed record can require the signer to read a fresh
copy before proceeding.

Administrators set the policy under **Setup > Security settings > Electronic signatures**. The
starting policy asks for an authenticator code only if an administrator turns that requirement on.
Five consecutive incorrect entries start a 15-minute signing pause for the account. An accepted
check or expiry of the pause clears the count. Signing has its own limit, separate from sign-in.
An authenticated signing refusal is recorded in Sign-in history and in the change history that
Audit review lists. A refusal because the facts changed, the policy changed or the signer is
ineligible does not count as incorrect credentials.

The policy starts by requiring a signer who did not do the work for document approval and signed
returns, CAPA plan approval and signed rejection, CAPA closing, CAPA action verification and signed
return, and internal audit report approval. An administrator can choose which kinds require
independence and gives a reason for each change. The policy adds to each workflow's eligibility
rules. Those rules still apply when a kind's independence setting is turned off. Audit reviews
and access reviews are signed as they are created and have no separate preparer. Independence
is initially off for **Ticket approval decision**. When enabled, it excludes the ticket creator
and all contributors to its form answers, including earlier, cleared and protected answers.
The proficiency testing analyst and director are always two different assigned people.

## Record history

Open **Record history** to see the values you can read, what changed at each save, who changed it,
when and why. Choose two numbered revisions to compare the available fields side by side.
Corrections add a revision and keep the earlier saves. The history marks gaps where older events
have only part of the information or where details of a change are unavailable to the reader.

History covers nonconformances and CAPAs, their actions and related trend records, quality
indicators and their manual values and reviews, service risks, proficiency testing events, internal audits and
programmes, controlled documents and individual reading requests, Lab eVal and covered settings.
Controlled document history is available to staff who
can read every version of that document. They and the person asked to read a version can see the
history of that reading request.

A change to a covered quality record after creation requires a reason. When a form already asks
why, that explanation can serve as the reason. Administrators offer reusable wording under
**Setup > Security settings > Saved reasons**. Staff can insert and edit a suggestion or type their
own reason. Editing or retiring a suggestion preserves the wording previously saved with each
change.

Ticket form history draws on the stored answers and their corrections. Only staff with ordinary
access to the ticket can open or export it. Patient-marked fields, including their earlier values,
are excluded. A correction solely to protected answers does not appear, and a shared reason is
hidden if a field involved in the change is later marked as patient information. Ticket form history
also includes verified signatures from staff approval decisions.

Signing forms for covered quality decisions show the available changes since the latest
applicable verified signature tied to a revision. If no such signature exists, the form shows
the available history. A change to what the signer reviewed requires a fresh reading before
signing.

**Printable history** and **Download CSV** include the current values, available history and
signatures the reader may see. The application rechecks access, verifies the signatures and
records each export with who made it, its format and a checksum. A missing linked signature or
one that fails verification blocks export.

## Ticket approvals and tasks

An administrator can add up to three approval steps to a ticket form and try them with
example answers. Each step can use conditions. Its approvers can come from named staff, a team,
an approver table or the ticket's client organization. Administrators can start with the tracking forms
in the preset library. Their approval steps stay dormant until someone selects approvers.

A ticket keeps the rules, instructions, signature requirements and table versions it started with.
Only the first needed step waits. One eligible person decides it. A person who raised an internal
ticket without a client cannot decide its staff steps. If no one is eligible, the ticket shows the
problem and still waits. The assignee or a supervisor can withdraw the request with a reason.

| Decision | Effect |
| --- | --- |
| Approved | Ask for the next needed decision or complete the approval. |
| Approved with changes | For staff steps, record the reason and continue in the same way. The recorded answers stay as they were. |
| Declined | Record the reason and stop the later steps. An eligible approver or supervisor with ticket access can ask again with a reason. |

Staff can correct answers and see which decisions preceded the change. An outstanding
step can become unnecessary or newly required. Earlier decisions and the answers they
covered stay on the record. The client sees the overall result and any separate reply
a staff member sends. The current client approval is visible to an eligible portal approver.
Internal steps, assignments, tasks and private reasons stay in the laboratory.

**To decide** lists requests awaiting the reader. **My tasks** lists work assigned to
that person. A task can also belong to a team. A form can create a task at intake or
after final approval. Staff finish or cancel a task with a result. A waiting step or an
open task prevents resolution. A temporary work assignment on an unrestricted ticket
allows the assigned work while it is open. Other changes require ordinary ticket access.
Restricted tickets still require access to their category.

An optional approval target follows the selected calendar. Reminders use elapsed hours
from the request. After a target passes, supervisors receive one overdue notice for that
request. Time alone never makes a decision. The laboratory can pause a resolution clock
while a decision is pending. This setting starts off.

Supervisors, administrators and team leads can open [request and approval counts](#request-and-approval-counts)
from Desk reports.

### Signed staff decisions

Select **Require signature** on a staff approval step to ask eligible staff to sign their decision.
The option starts off and applies to new tickets. Client organization steps use a separate approval
workflow. Earlier unsigned decisions remain in the record as attributed decisions.

**Sign approval decision** shows the step instructions and the **Form answers** available to the
reviewer. Patient-marked answers are withheld. The signature binds the ticket, exact step and
approval request, the outcome and reason, and evidence of the form answers shown. **Approved**
and **Approved with changes** carry the meaning Approved. **Declined** carries the meaning
Rejected. Under **Your signature**, enter your username, password and a fresh authenticator
code if the current policy requires one. If the ticket or available answers change while the form
is open, review the current step and answers before trying again.

Under **Approval steps > Step history**, staff can find the signer's name and roles as signed, the
time and time zone, the meaning and the checksum for each verified signature. Correcting an answer
or asking again preserves the earlier decision and signature. The ticket form's **Printable history**
and **Download CSV** include verified signatures for staff with ordinary ticket access.
[Ticket record export](#ticket-record-export) also includes verified signature summaries.

### Client decisions

A client step can apply to a ticket raised in the portal or logged by staff, including a
staff-only form. It requires a client organization. Form conditions can ask for it only
when an amount reaches a laboratory-defined threshold. The step can show a number from
the same form that is active, visible to the client and free of patient information. A
pending step that names an amount waits if the value is missing or no longer visible.

When a step has a margin, a correction can ask again if the step's conditions still
apply and the new amount exceeds the last approved amount plus the margin. The margin
uses the same units as the amount. Zero means any increase above the last approved
amount qualifies. A series of small corrections is still compared with the last
approved amount. The laboratory sets the amount and margin.

A portal account needs a current approval grant for the ticket's organization or site
as well as current portal access to the ticket. The account that raised it can decide
only if the organization allows self-approval. One eligible portal approver can approve
or decline the current step and must give a reason in either case. The application
records who decided and the reason separately from the conversation. A client decision is
an attributed workflow action. Electronic signatures are a separate staff workflow.

Staff with ordinary ticket access can request a one-off client decision for a change
on a workable ticket, including one without a form. It joins the existing order and
waits its turn. A decline or withdrawal prevents additional requests. A supervisor can use **Ask again**
after a decline if the step still applies. If no portal account can decide the current client
step, staff with ordinary access can use **Record client decision** to record what the
client decided outside the portal, with the reason, who gave the decision and how it
was received. Staff history records who entered it.

## Optional modules

An administrator switches optional modules on or off for the deployment in **Regions and
laboratories**, with a reason. The change is recorded in that page's recent changes. A module
that is off shows no page, menu entry, link or action, and its addresses do not exist. Its
records are kept and reappear when it is
switched on again. History elsewhere keeps what it recorded: a ticket's timeline and a complaint's
record still show the number of a nonconformance, without a link. The desk works with every
module off. A new installation starts with every module off. The optional modules are
nonconformance and corrective action (including CAPA, service risks, quality indicators and
proficiency testing),
controlled documents, training records, internal audits, management reviews, Privacy records,
Lab eVal for software validation, Inventory, Equipment, Checklists, Suppliers and agreements, and Service
disruptions.

### Privacy records

Privacy records is an administrative module for privacy requests, identity and authority checks,
disclosures and security incidents. An administrator turns it on in **Regions and laboratories**.
For request intake, load the **Privacy requests** preset from **Ticket categories**. It adds staff
forms and restricted categories for access to records, amendment, restriction, confidential
communication, accounting of disclosures and privacy complaints. The preset routes new tickets
to Quality initially and is available for any laboratory type.

An administrator enters the laboratory's actual response periods in calendar days and its
approved identity and authority check methods in **Privacy settings**. Each request type needs a
period before registration, and recording a check needs an active method of each type. Start by
logging the ticket, then register the date the request arrived. The registered request keeps its
original period. Record one extension if needed, the decision and the date the laboratory told
the person. Staff can record a check for an authorized ticket or link it to a particular logged
contact.

The **Disclosure log** records the date, recipient, address if known, information disclosed and
the purpose or a request reference. A current person link can tie an entry to one person. The
accounting export covers current entries explicitly linked to that same person record on tickets
the reader can open, for the inclusive dates the reader chooses. The laboratory determines
what belongs in an accounting and delivers it through its own process.

**Incidents** gives supervisors a discovery-year list and a place to document the incident,
response, four assessment factors, their conclusion and notices already given. An incident can
link to an authorized ticket, its non-person record references and relevant external systems.
With regional access on, a standalone incident requires **Every region**. When **Nonconformance
and corrective action** is on, the incident can link to an authorized nonconformance or CAPA.
Turning that module off hides the corrective-work link and keeps the reference in history.

Privacy work requires **Can view patient information** and ordinary ticket access. Incidents
also require the supervisor role. Portal access, emergency access and an approval or task
assignment alone give no access to privacy records. Turning off **Privacy records** hides its
pages and pauses privacy intake. Existing privacy tickets remain protected by the same grant
and ordinary scope. Corrections preserve earlier records and their attribution. The laboratory
conducts verification, makes determinations and handles all notification and external reporting.

### Nonconformance and corrective action

The list shows which of the five steps each record has reached. The record gives the last
date it reached each status, leaving a dash for a step with no recorded date. It shows what
still needs attention before closing. The summary links to the decisions, actions, CAPA
and effectiveness check. Progress follows the recorded changes and cannot change the status.

A nonconformance records a problem in the laboratory's work. It has a permanent number such as
`NC-000123`, a title, what happened, a source (a complaint, an internal finding, an audit finding,
proficiency testing, equipment, an external assessment, a preventive action or improvement, or
other), a severity of minor, major or critical as the laboratory's procedures define them, and an
optional area. Every staff role can raise one and read every record. A supervisor chooses its
owner. The owner or a supervisor works it.

| Status | What happens |
| --- | --- |
| Open | Raised. A supervisor chooses the owner. |
| Investigating | Containment, root cause and whether similar cases exist are recorded. |
| Corrective action | Actions are carried out, each with a person and a due date. |
| Verification | The owner or a supervisor checks whether the actions worked. |
| Closed | A supervisor who is not the owner has closed it. |

The record holds the decision on results the laboratory has already reported: none affected,
some affected, or not about results, with how the results were reviewed and the conclusion. When
reported results are affected, it records whether the client was told and, if so, when, how and
by whom. Containment, root cause, similar cases and this decision can be revised while the
record is open. Each revision is kept in the history. A staff member who can manage
[client notices](#client-notices) can record an optional notice number alongside **Client told**.
The laboratory records who was told, how and when. A notice reference is kept in the history
and in a signed closing that includes it.

The orders, samples, accessions, reports, lots and other records a nonconformance concerns or
that were reviewed for it are linked to it as records in the laboratory's other systems, sharing
the links tickets carry (Links to external records, above). Each is marked involved, reviewed and
not affected, reviewed and affected, or corrected or replacement. The owner or a supervisor adds
one while the record is open, choosing among the active external systems, and removes one with a
reason. Linking a record that already has a link reuses that link with its label and address.
Patient, research participant and donor types are not offered, and the application and the
database refuse them. A record can also be linked to another nonconformance by its number: as
related, or as a recurrence, where the record with the higher number is the recurrence of the
one with the lower number (numbers, not the dates shown as raised, decide). Two records have at most one current link, which both list. The owner or a
supervisor of an open record adds one from its page, and the other record may be closed; either
record's page can remove it with a reason while that record is open. Every staff role reads both
kinds of link. Each addition or removal is a change to the record, and a link between two
nonconformances a change to both: a form opened before it is refused, and the history records it
with the link's type and label or the other record's number, and the reason for a removal. A
removed link is never deleted: it stays in the history, and the link's own page shows that
nonconformance as removed, with the reason. Text written before about the orders and reports
reviewed stays as it was written.
The list's search also finds a record by the exact identifier of a record linked to it now,
ignoring case.

An action's assignee, the owner or a supervisor marks it done with what was done. The owner or a
supervisor changes an open action with a reason, or cancels it with a reason. An action is
overdue after its due date. Lists show open records, records the reader owns or holds an open
action on, and open or overdue actions.

The effectiveness check is recorded in Verification: effective, not effective, or no corrective
action needed. Effective needs every action finished. Moving a record out of Verification, or
adding or changing an action, clears its check, and the history keeps it. A supervisor who is not the owner closes the record once it
is in Verification with the decision on reported results recorded, the client notice recorded
when results are affected, no open action, a check of effective or no corrective action
needed, and its decision on whether a CAPA is needed (Corrective and preventive action, below),
which must fit the CAPAs linked to it then; a record already open before that decision existed
needs one too. Closing is signed (Signed closings, below). A supervisor can reopen a closed record
with a reason. It returns to Investigating without its closing note or check, keeping its signed
closings, and its CAPA decision is brought in line with the CAPAs linked to it then.

The assignee or a supervisor can open a nonconformance from a complaint's record while the
complaint can still change. The complaint then shows the record's number in place of a
free-text corrective action reference, and its review shows that number. A reference recorded
earlier stays as it was. A record can
also be linked to other tickets. Linking, unlinking and opening from a complaint add an event to
the ticket's timeline. A linked ticket shows on the record only to staff who may open that
ticket. Raise records about restricted tickets with care: every staff member reads every record.

The owner or a supervisor adds files to a record that is not closed, such as photos, printouts,
logs or reports that show what happened or what was done: several at a time within the attachment
limits (by default 5 files and 10 MB together), with one description of at most 200 characters
for the files chosen. Each file is checked from its bytes as a ticket's files are, and kept with
its SHA-256 checksum. The file list shows its [scan status](#attachment-scanning). A supervisor can
withdraw one with a reason, on an open or a closed record: it stays listed as withdrawn, with who
withdrew it, when and why. Only supervisors can download an available withdrawn file. Every staff
role downloads the other available files, under a name made from the record's number and the file's number, never the
file's own name. Adding or withdrawing a file is a change to the record: it is refused when the
record changed after the form was opened, and the history shows File added or File withdrawn with
the file's name, and the reason for a withdrawal. Its change event's values keep the file's size,
type and checksum, never its name, description or content; a withdrawal keeps its reason, which may name the file.

Refer to orders, samples and reports by their numbers. Do not enter patient names or
identifiers in a nonconformance or the label of a record linked to it, which is not checked for
them, or add a file that names a patient or shows their identifiers.
Its text is shown to all staff and kept in its history, and every staff role downloads its files.
Each download of one of its files is recorded with the account, the time, the file and the request
ID, never what the file holds, and the database refuses to change or delete these records.
Supervisors read them, newest first, on the record's Who downloaded its files page. They are not
access records: the Audit review workspace does not list them. Opening the record is not recorded.
The quality summary counts records by month raised, source and area (Quality summary, below). As on every list, the words
typed in a list's search box go into the page's address, so a search can be bookmarked; the
application's request log records the page only, without its search.

### Proficiency testing

The **Proficiency testing** register records events supplied by an external program. The program
supplies the requirements, score and report. Every staff role can read the register while
**Nonconformance and corrective action** is on. A supervisor or administrator can register an
event with its program, external reference, due date, two different assigned staff members and
a performing laboratory or **Whole organization**. The assignments apply to this event.

The assigned analyst signs to confirm participation. The assigned director signs to record their
review of the analyst's attestation. Changing the event details requires a reason and restarts both
sign-offs. Earlier signatures remain in **Record history**. Once
the evaluation is recorded, the event details are locked.

After both sign-offs, a supervisor or administrator records the supplied score as text and chooses
the outcome explicitly. The first unacceptable evaluation opens a linked nonconformance with the
severity selected by the supervisor. An evaluation can be corrected with a reason. The
nonconformance stays linked and follows its own workflow, including when the outcome changes to
acceptable.

### Corrective and preventive action

A CAPA records the corrective and preventive action taken on a problem, as a record of its own in
the nonconformance module. It has a permanent number such as `CAPA-000123`, a title, a problem
statement and what it was opened for: a nonconformance, a complaint, an audit finding, a trend, a
problem that has not happened yet (preventive), or other. It answers the nonconformances linked to it, one or
several, or none when it prevents a problem that has not happened. A CAPA for a complaint is linked
to the nonconformance opened from that complaint, which the desk opens once per complaint, rather
than to the ticket. Every staff role reads every CAPA. A supervisor opens one and chooses its
owner; the owner of an open nonconformance or a supervisor can also start one from the
nonconformance's page, which links the two, and a supervisor can start one from an internal audit
finding (Internal audits, below), which links it to the finding. The owner or a supervisor works it.

| Status | What happens |
| --- | --- |
| Open | Opened. A supervisor chooses the owner. |
| Investigating | The extent, the risk and the root cause are worked out. |
| Plan approval | The plan waits for a supervisor's approval and does not change. |
| Implementing | The approved actions are carried out. |
| Effectiveness check | Every action is verified or removed, and from the day the plan planned, whether they worked is recorded. |
| Closed | A supervisor who is not the owner has closed it. |

The investigation records the extent (which other results, sites, clients or periods may be
affected, and what was checked), the risk on the laboratory's own scale with the reasoning, and
the root cause with the method used to find it. Supervisors keep the risk levels, lowest first, and
the root-cause methods on the CAPA lists page, at most 30 entries of up to 80 characters each, the
same entry twice in any letter case refused; every staff role reads them. The product ships neither
list. A CAPA keeps the level and method it recorded when a list changes. The same page holds the
recurrence watch period (Recurrence watch, below).

The plan holds actions, each a correction, a corrective action or a preventive action, with a
person, a due date and what will show it is done. The owner or a supervisor adds, changes and
removes actions while the CAPA is Open, Investigating or Implementing. The plan also plans the
effectiveness check: what will be checked (the records, results or measures, over which period,
and what will show the actions worked) and the first day it can be done, today or later when set.
They send the plan for approval once the root cause is recorded, the plan has an action and its
check is planned. While it waits, the owner or a supervisor can use Return plan for changes to
withdraw the submission with a reason. A supervisor can instead sign a rejection of the proposal
with the meaning Rejected and a reason. The CAPA returns to Investigating, or to Implementing if
there is an earlier approved revision. The rejection stays under Signed decisions and leaves the
earlier approved revision in place.

Actions wait for approval until a supervisor signs approval. The approval form shows the problem,
investigation, actions including those removed since the last approval, and the planned check.
The sign-off keeps the meaning Approved, the signer's name, username and roles as they stood, the time,
what was signed and its checksum, as for controlled documents. Each approval is a new revision of
the plan: the actions waiting for it open and the CAPA moves to Implementing. Adding, changing or
removing an action, or changing the planned check, afterwards marks the plan changed. A changed
action needs a reason and waits for
approval again; a removed one stays listed with its reason, and the next approval lists it when the
last approved revision held it. Approving checks again that the root cause is recorded, that the
plan has an action and that its check is planned, since the investigation can still change while
the plan waits and a plan sent before checks were planned has none. The
CAPA's page keeps every approved revision, with every fact it signed and whether the stored
sign-off still matches its checksum, means Approved, names this CAPA and carries this revision's
number. Signing is
refused when what would be signed, or the signer's own name, differs from what the form showed, for
example when an action's person's name changed; the form then shows it as it stands. The sign-off
keeps the signer's name as it stands when signing, which is therefore the name the form showed. The details and the investigation can be corrected without a new
approval. Each revision keeps what it signed. By default, a supervisor who contributed to the plan
or its investigation cannot approve or reject it, including when the work has been reassigned.

An open action's person, the owner or a supervisor marks it done with what was done and what shows
it: the record, result or check, with its number or reference. The action then waits as "Done, to
verify". The owner or a supervisor who is neither the action's person nor whoever marked it done
signs Verified with an optional note on what they checked, or signs Not verified with a required
reason and returns it to Open for its person. The decision keeps the action details and evidence
shown at signing. Signed decisions keeps each verification with the meaning Verified and each
return with the meaning Rejected. The default independence policy also excludes contributors to
the work or its evidence. Until it is marked done again or removed, its row and its Mark done form
show who returned it, when, why and what was marked done. A removed action shows its removal and
the history keeps the return. Verification is available while the CAPA is open.

An action that needs longer gets more time on request. Its person, the owner or a supervisor asks,
on an open action, for a new due date after its due date and not in the past, with a reason; one
request waits at a time. A supervisor who did not ask and is not the action's person grants it,
with an optional note, or refuses it with a reason; a date asked for that has passed is not
granted. Having a supervisor other than the asker decide is also this product's choice. Granting
moves the due date without a new approval of the plan, and each approved revision keeps the date
it signed. The request keeps the earlier date, so the plan shows how many times an action was
extended and its first due date, and the CAPA's page lists every request with its decision. A
request still waiting when its action is marked done, changed or removed lapses. Eligible
supervisors find waiting decisions in [Due](#dated-work-and-reminders) with the current due date.

A CAPA moves to Effectiveness check once its plan is approved, with no change waiting and every
action verified or removed. Actions that were already done when verification was added are "Done,
to verify" and are verified before their open CAPA moves on; a CAPA closed before then keeps its
done actions as they were, and they are not listed among the actions to verify. The owner
or a supervisor records the check there as effective or not effective, with what was checked,
once every action is verified or removed and not before the day the plan planned; the form shows
the check the approved revision planned. Each check is kept as a numbered check of the CAPA, with
the plan revision it checked and the check that revision planned, never changed or deleted, and
the CAPA's page lists every one. Effective lets the CAPA close. Not effective returns it to
Implementing: it moves to Effectiveness check again only once its plan is changed, with the next
check planned on a day after the failed one, and approved as a new revision. Moving back to
Implementing, or a CAPA that reached Effectiveness check with such an action done going back when
the action is not verified, clears the result from the CAPA, and the check stays listed: the
reworked action is verified and the check recorded again before it closes. A revision approved
before checks were planned has no planned check; its check is recorded on any day in
Effectiveness check, and the next revision plans one. Planning the check in advance and requiring
the next one on a later day are this product's choices; what to check and when is the
laboratory's. A supervisor who is not the owner closes the CAPA once the check found it effective,
signing the closing as a nonconformance's closing is signed (Signed closings, below). A supervisor
reopens a closed CAPA with a reason. It returns to Implementing without its closing note or the
result of its last check, keeping its checks and signed closings. A signed verification is on the
roadmap.

An action carries evidence that it was done: files, such as a scan of a signed training sheet, and
records in the laboratory's other systems, such as a change request or a shipment, linked by their
number. Its person, the owner or a supervisor adds them while the action is open or done and
waiting for verification, on a CAPA that is not closed, before or after marking it done. Files are
checked and given a checksum as a nonconformance's files are, share one description when added
together, and are never changed or deleted; a supervisor withdraws one with a reason at any time,
also on a closed CAPA, and it stays listed, downloadable by supervisors only. A linked record is a
link shared with tickets and nonconformances, never a patient, research participant or donor; the
same people remove it with a reason while they could add one, and the row stays in the history.
Every staff role reads the evidence and downloads its files; each download is recorded, and
supervisors see who downloaded which file. The Evidence panel of the CAPA's page lists it by
action, the Plan shows how much each action has, and the Mark done and Verify forms show the
action's evidence. A link's own page lists the CAPA actions that carry it.

A nonconformance records before it closes whether a CAPA is needed. On its page its owner or a
supervisor records that none is needed, with the reason, which is refused while a CAPA is linked to
it; links a CAPA that is not closed by its number; or starts a new one. Linking an open
nonconformance to a CAPA, from either page, records that a CAPA is needed, in place of an earlier
decision. On the CAPA's page its owner or a supervisor links nonconformances and removes a link
with a reason; for an open nonconformance, whose decision this changes, the person must also be
that nonconformance's owner or a supervisor. A closed nonconformance can be linked, for example for
a trend, and keeps its decision. An open nonconformance left without a CAPA loses its decision and
records it again; a closed one keeps its decision while a CAPA is linked or removed, and reopening
it brings the decision in line with the links then. Closing refuses a decision that does not fit
the CAPAs linked now. A link is never
deleted, and both records' histories keep it. The nonconformance keeps its own actions and
statuses, and closes once its decision is recorded, whatever the state of its CAPA. Closing a CAPA
closes no nonconformance.

A form saved after what it checks changed is refused, with the typing kept. The forms on a CAPA's
page check the CAPA's revision, which every change to the CAPA, its actions, their evidence or its
links advances (an edit of a linked nonconformance itself does not); Remove also checks the linked
nonconformance's revision, so an edit of that nonconformance refuses it. Start a CAPA and Record CAPA
decision on a nonconformance's page check that nonconformance's revision. Each change is recorded in
the history with the values before and after and the reason where one is given. Lists show open, mine and overdue CAPAs and the actions of every plan, with views of the actions of open CAPAs waiting to be verified and of those with a request for more time waiting. The
only notice about a CAPA tells its owner of a possible recurrence (Recurrence watch, below). As on a nonconformance, refer to
orders, samples and tickets by their numbers and do not enter patient names or identifiers.

#### Trends

A supervisor can watch for repeated nonconformances, tickets or complaints. For
nonconformances, they choose sources (none means all) and count them together, by area, by
source or by area and source. For tickets and complaints they choose one or more categories
and group by category or client organization. A ticket without an organization is left out of a
count by organization. A complaint must be marked as such. Each rule has a name, a period of
1 to 365 days and a threshold of 2 to 999.

Every trend excludes restricted tickets for every role. A counted ticket must remain
unrestricted in both the category where it counted and its current category. A reader sees
a ticket or complaint trend in lists, the decision queue and notices only while enough eligible
tickets are in their scope to meet the threshold. If the organization-wide count falls below
the threshold, the next count of an active rule withdraws the pending trend and records why.
The historical count and any CAPA already opened stay in place. A change to the reader's set
of eligible tickets requires the supervisor to review the list before deciding.

Two rules in use cannot share a name, whatever its letter case, spacing or the form its characters are written in. The period is
counted in laboratory days with today included: a period of 14 days counts records
raised from the start of the day 13 days before today, in the laboratory's time zone, up to the
moment of counting. Every status counts, since a closed record still happened. Areas are compared
with runs of spaces made one, letter case ignored and characters in their usual form, and a record with no area is not counted by a
rule that groups by area. A group whose records not yet counted by the rule number at least the
threshold becomes a trend, with a permanent number such as `TRD-000123`. The trend keeps the rule as
it stood (name, sources, grouping, period and threshold), the group, the first day counted, when it
was reached and the records it counted. Each record is counted by each rule at most once, so a
rule's next trend needs records it has not counted, and while a trend of a rule and group waits for
its decision that group reaches no other trend of the rule. Another rule can count the same record.

What a rule counts, including its sources or categories and grouping, is fixed when it is written. A supervisor changes its
name, period or threshold with a reason, and retires it with a reason. A retired rule counts no more
and does not change; its trends stay, and one waiting for its decision still waits. A rule is never
deleted, and a trend never changes what it counted. The scheduled jobs count every rule in use at
each run, and writing or changing a rule counts it at once. The demonstration has no scheduler, so
its rules are counted only when they are saved: its seed writes three nonconformance rules and a complaint rule. The examples
include a trend waiting for its decision, decisions against a CAPA and a threshold still to reach.

Each trend waits for a supervisor's CAPA decision, recorded once: a CAPA opened for it (opened for
Trend), a CAPA that is not closed linked by its number, or no CAPA with the reason. Neither links the
nonconformances the trend counted. The problem statement offered for a new CAPA lists the numbers of counted
nonconformances. It leaves out ticket numbers and ticket text. The CAPA's owner or a supervisor
links the nonconformances it answers. The CAPA's page lists the trends it
answers, and its history records each one linked. Every staff role reads the rules, the trends and
the records each trend still shows; only supervisors write, change and retire rules and record
decisions. When a trend is reached, the notice goes to active supervisors who can read it and
have email notices enabled, excluding whoever saved the rule that reached it. The
notice carries the trend's number, a fixed sentence, the laboratory's name and a sign-in link. It is
sent only while the trend awaits a decision. The period, the threshold, the
groupings and counting each record once per rule are this product's choices, not requirements of a
source the roadmap cites; what to watch for, over which period and from which count is the
laboratory's decision. The application suggests no rule.

#### Recurrence watch

After a CAPA closes, the application can watch for the problem coming back. A supervisor sets the
watch period, a whole number of days from 1 to 730, under CAPA lists; the product sets none, and
while it is empty a CAPA closed starts no watch. Each signed closing of a CAPA then starts a watch
and signs it with the closing: the period and the area and source of each nonconformance linked to
the CAPA that has an area, each pair once. A CAPA with no linked nonconformance that has an area
starts no watch, so a CAPA opened for a trend should have the records the trend counted linked
before it closes for its watch to cover them. The watch begins at the moment of the signature and
lasts to the end of the laboratory day the period's number of days after the closing's day, in the
laboratory's time zone as it was at closing (a later change of the zone moves no watch). A watch keeps the period and the pairs it began with when the setting or
the CAPA's links change later. Reopening the CAPA ends its watch at that moment; closing it again
starts a new one from the setting as it then stands.

A nonconformance raised while a watch is in force, with the same area and source as one of its
pairs, is marked as a possible recurrence of that CAPA on both records. Areas are compared as
trend rules compare them: letter case, runs of spaces and the form characters are written in are
ignored. A record whose area or source is corrected later is marked when the correction makes it
match a watch that was in force when it was raised. A record linked to the CAPA itself is not
marked, and a watch marks a record once; several watches can each mark the same record. The mark
keeps the area and source the record had then. Marking changes neither record's revision, so no
form open on them is refused because of it.

The CAPA's owner or a supervisor records once whether the record is a recurrence (A recurrence or
Not a recurrence), with a note saying what was compared and why; it is recorded on both records
and never changed. A recurrence does not reopen the CAPA or start a new one: a supervisor can
reopen the CAPA to change its plan, or a CAPA can be started from the new record. Every staff role
reads the watches and the marks: on the CAPA's page (Recurrence watch), on the nonconformance's
page (Possible recurrence, shown only when it was marked) and under the Recurrences tab of the
quality lists, which opens on the marks waiting for a decision.

When a record is marked, the CAPA's owner is sent an email notice, unless the owner raised or
corrected the record, or is no longer an active staff account with an email address who receives
notices. The notice carries the CAPA's and the nonconformance's numbers, a fixed sentence, the
laboratory's name and a sign-in link to the CAPA, and nothing else; it is not sent once the
decision is recorded or when the CAPA has another owner by then. The period, its limits, having no
default, matching on area and source of the linked records, and one decision with a note are this
product's choices, not requirements of a source the roadmap cites; how long to watch, and what
counts as a recurrence, is the laboratory's decision. The demonstration sets a period of 180 days
and shows one CAPA closed about 170 days ago whose watch marked a new record 40 days ago, waiting
for its owner's decision.

#### Quality summary

The Summary tab of the quality lists counts, for a management review, what the module recorded in
the last twelve calendar months, the current month included, in the laboratory's time zone. Every
staff role reads it. For nonconformances: the records raised each month by source, and by area.
For CAPAs: each month, the CAPAs opened, the signed closings, the median and longest number of
calendar days from the day a CAPA was opened to each closing, and the effectiveness checks recorded
as effective and as not effective; over the twelve months, the CAPAs opened and the closings by
what they were opened for, and by the area of each nonconformance linked to them now (a CAPA with
nonconformances of two areas counts under both; one with none, or none with an area, as no area
recorded). Each signed closing counts, so a CAPA closed, reopened and closed again counts twice; a
CAPA closed before closings were signed counts once, on its closing date, while it stays closed.
The actions of approved plans are counted by the month of their due date as they stand today, with
the due date in force after any extension: done on or before it, done after it, open and overdue,
or not yet due, and how many were given more time; an action waiting for its plan's approval, or
removed, is not counted. Requests for more time are counted by the month asked, as granted,
refused, lapsed or waiting. Every table is counted from one reading of the records when the page
opens. The page shows counts only, with no target, rate or judgement, and links a source's or an
origin's twelve-month count to the list it filters. Which figures a review needs, and what they
should be, is the laboratory's decision; the choice of these figures is this product's, as the
roadmap's sources ask for trends and the effectiveness of CAPA as inputs to management review
without setting them.

#### Signed closings

Closing a nonconformance or a CAPA is a signature. The closing page shows exactly what the
signature covers, under What you sign. The supervisor writes a closing note and signs. For a CAPA that is the CAPA (number, title, owner, what it was opened
for, the approved plan revision, the problem, extent, risk with its reasoning, root cause and
method), every action (its kind, text, person and due date, the extensions granted with the first
due date, what will show it is done, its status, when and by whom it was marked done with what was
done, and its verification; a removed action with who removed it, when and why; and its evidence:
its files with their size and checksum and whether each is withdrawn, and the records linked to it
then), the check the approved plan planned, the effectiveness check, the checks recorded before
it, the nonconformances linked to it then with their status, the recurrence watch the closing
starts (the period and the areas and sources watched, or why none starts), the closing's number and
the closing note. For a nonconformance it is the record (number, title, owner, source, severity, area,
when raised, what happened, containment, root cause and similar cases), the decision on reported
results and the client notice, its actions with how each finished, the effectiveness check, the
CAPA decision with the CAPAs linked then, its linked records, related nonconformances, its files
with their checksums and whether each is withdrawn, the closing's number and the closing note. Its
linked tickets are not part of it, because who may read each ticket differs.

The sign-off keeps the meaning Approved, the signer's name, username and roles as they stood, the
time, what was signed and its checksum, as for a plan's approval. Signing is refused if the record
changed after the page opened or if any facts shown changed, such as a person's name or a linked
record's title or status. The refreshed form keeps the closing note. Typing kept across a session
limit keeps that note and excludes signing credentials. Only a supervisor other than the owner
can sign a closing. The starting policy for a CAPA also excludes someone who contributed to the
work being closed.

The record's page lists every signed closing under Closing, newest first, with its signer, time,
meaning and checksum and what was signed, and marks one whose stored sign-off no longer matches.
Reopening keeps every signed closing, and the database refuses to change or delete one. A record
closed before closings were signed says that no signature is kept for that closing. A CAPA closing
signed before actions carried evidence holds none and still shows as signed, and one signed before
recurrence watches existed holds no watch and started none. No source the
roadmap cites asks for a signed closing; signing it is this product's choice.

### Service risks

With **Nonconformance and corrective action** on, every staff role can read **Service risks**.
A supervisor or administrator records a risk, the action to take, an active staff owner and
a review date. The laboratory chooses each date. The register requires no score.

The owner or a supervisor records what changed. Setting another review date replaces the
date in **Due**. Retiring the risk requires a reason, clears the date and ends reviews
permanently. The original assignment and every review stay on the record with the person
and time. Registration and each review can link an existing preventive CAPA. The link stays
with that entry if the CAPA's origin changes later. The CAPA keeps its own actions and dates.

### Quality indicators

Supervisors and administrators with access to every region can manage quality indicators while
**Nonconformance and corrective action** is on. Each indicator has a definition, an owner and a
first month. The laboratory chooses the measure, the target, whether the value should be at least
or at most the target, and a review interval from one to twelve months.

| Measure | How each month is calculated |
| --- | --- |
| Tickets opened | Tickets by their opening date. |
| First response targets met (%) | Tickets with a first response deadline in the month that met their target, divided by those that met or missed it. Pending first responses stay outside the rate. |
| Resolution targets met (%) | Tickets by their latest resolution date that met their resolution target, divided by those that met or missed it. Reopening clears the resolution date. |
| Complaints opened | Tickets currently marked as complaints, by their opening date. |
| Tickets with a problem reason | Tickets with the selected reason in eligible categories, by their opening date. |
| Nonconformances raised | Nonconformances by the date raised. |
| Entered by hand | One value and an explanatory note for each completed month, entered by a supervisor or administrator with access to every region. |

Ticket measures use ordinary ticket access. Restricted categories are always excluded, even
from earlier months. Calculated values reflect the source records as they stand when you
open the page. The current month uses the deployment's calendar through today. The rate
shows the number that met the target and the number counted, with the percentage rounded
for display. The comparison uses the exact rate. A rate with zero tickets counted shows
no activity. A manual month without a recorded value shows as missing.

Review periods run from the first month in blocks of the chosen interval. When a period ends,
an eligible supervisor can record the action decided, including a decision to take no action.
Its review is due on the last day of the following month. You can review with manual values
still missing. If a manual value is added or corrected after a review, the period calls it
out so you can reconsider the decision. Correcting a value or a review requires a reason
and adds to its record history.

On an active indicator, eligible staff can change the name, definition and owner with a
reason. The first month, interval, measure, selected problem reason, unit, direction and target stay
as set at creation. Retiring an indicator ends its schedule with the retirement month as
the last month, which can shorten the final review period. Eligible staff can still enter
manual values and record reviews for completed months and periods. Retirement
is permanent. The indicator and the history of its changes, manual values and reviews remain
available to eligible staff while the module is on.

### Controlled documents

The controlled documents module keeps the laboratory's procedures, policies, forms, external
documents and instructions for clients. Each has the number the laboratory gives it, such as
`SOP-CHEM-012`, a title, a type and an owner team. Its content is a file: each version is one
uploaded file, with its label as the document names it (3, 2.1) and a summary of what changed. The
file is checked like a ticket's attachments. A version's file, label and summary never change after
upload, and neither do a document's number and type.

The supervisor who uploads a version also records whether people need to read it: yes unless they
choose No new reading needed, meant for a change that does not change the work, such as a corrected
spelling or layout, which they say in the change summary. The answer is recorded once and never
changes; the database refuses a new version without one and any change to it. Versions uploaded
before the question was asked show Not recorded. The document's page shows it as Reading for the
version in effect and the version on its way, and the history's Version uploaded line names it.
It decides who is asked to read the version (Reading, below).

Supervisors, the admin role included, add documents, change their details, upload versions and
take each version through its steps. To change the performing laboratory, remove any active
reading assignments first. The performing laboratory is fixed after a signed approval or return
or once retirement is scheduled. Versions and effective dates apply to the whole document.
Approving requires the grant for the document type, one of Can approve procedures, Can approve
policies, Can approve forms, Can approve external documents and Can approve client instructions.
The laboratory names its approvers by giving these grants. By default, neither
the person who created the document nor the uploader can approve or sign a return of that version.

| Status | What happens |
| --- | --- |
| Draft | Uploaded by a supervisor, who sends it for approval or withdraws it. |
| In review | Sent for approval. An eligible approver signs an approval or a return. A supervisor can also withdraw it administratively. |
| Approved | Signed by the approver. A supervisor sets the day it takes effect, today or up to 366 days ahead, or withdraws it. |
| Effective | Its effective date has come. The version in effect before it was retired that day. |
| Retired | Replaced by a later version, or its document was retired. |
| Withdrawn | Will not be used, with a reason. It is kept and never changes. |

A document has one version on its way at a time: a draft, one in review, one approved without a
date or one approved for a later day. Once a version has an effective date it cannot be withdrawn.
Statuses follow from the recorded dates, in the laboratory's time zone, so nothing has to run on the
day.

The approver reads the file and the form shows what the signature covers: the document's number,
title, type and performing laboratory, the version's label and change summary, whether people
need to read it, and the file's SHA-256 checksum, size and type. The sign-off keeps the signer's
name, username and roles as they stood, the meaning Approved, the time, the facts and their checksum. Signing is refused when
the document changed after the form was opened. The document's page shows the signer and time and
marks an approval whose stored signature no longer matches.

An approver who returns a version signs the same facts with the meaning Rejected and gives a reason.
The version becomes Withdrawn and keeps the rejection. Upload the corrected file as a new version.
A supervisor can use Withdraw version for a draft, a version in review or an approved version
without an effective date. That action keeps the reason and any existing approval in history.

A supervisor can give a document a review period, from 1 to 60 months, with a reason; no document
has one until a supervisor sets it, and the reason is kept in the history. How often to review is
the laboratory's decision; CMS State Operations Manual Appendix C, D5409, does not require an
annual review. An approver of the document's type reviews the version
in effect. They read the file and sign the review with the meaning Reviewed. They record either no change needed or revision needed, with a note, which is
required for a revision. The sign-off covers the document, the version's label, effective date and
file checksum, the review period, the outcome and the note. A review can be signed at any time, with
or without a review period, and cannot be changed or deleted. A supervisor who holds the grant may
review. The laboratory can require document reviews to be independent of the document's creator
and version uploader.

The next review is worked out on each reading, and nothing is stored: it is the review period after
the later of the day the version took effect and its latest review that found no change needed.
Adding months keeps the day of the month, or takes the last day of a shorter month. A review that
finds a revision needed does not move it. It marks the document Revision needed until a new version
takes effect, or until a later review of that version finds no change needed. The application
creates no version for it: a supervisor uploads the revised version as a draft. A review is
Overdue once its day has passed, and Due from 30 days before; the 30 days are fixed. Reviews are of
one version, so a new version's next review counts from its own effective date. A retired document,
or one with a retirement day to come, has no next review, is not reviewed and its period is not
changed. Eligible approvers see dated reviews in [Due](#dated-work-and-reminders).

A supervisor retires a document from a day, today or up to 366 days ahead, with a reason, once no
version is on its way. Its version in effect is retired that day, and it takes no new version.
Nothing in the module is deleted. The document's history keeps every change with who made it and
when, and the reason for a withdrawal or a retirement.

Every staff role reads the list of documents and, on each document, the version in effect with its
approval, and downloads its file. Every staff role also sees each document's review period, last
review and next review, and the reviews of the version in effect. Drafts, versions in review,
withdrawn and retired versions, the list of every version, the reviews of earlier versions and the
history are shown only to supervisors and to the approvers of the document's type, and so is who
has read each version. The list opens on
current documents, shows each document's next review with Revision needed, Overdue or Due, and
filters by type, owner team and performing laboratory, by documents with a version in review,
by documents whose review is due, and by retired documents. Its Approved by and Last review columns
are hidden until shown (a browser without script shows them).

Every staff role exports the master list from the document list as a CSV file. It lists every
document matching the list's search, Show, Type, Owner team and Performing laboratory, sorted
by number, up to 10,000; a view with more is refused with a message to narrow the filters. Its
columns are Number, Title, Type, Owner team, Status, Version in effect, Effective from, Approved by
(the approver's name as signed), Approved on (the laboratory's day of the signature), Review period
(months), Last review, Last review outcome, Next review, Review status, Retired from and
Performing laboratory. It holds the fields every staff role reads for each document and its
version in effect. A cell a spreadsheet would read as a formula starts with an apostrophe. The
file is named documents-master-list-YYYYMMDD-HHMMSS.csv in the laboratory's time.

The document's page and its approval, return and review forms show the director on the
recorded laboratory's profile when available. For **Whole organization**, they show the original
performing laboratory's name with its director as a contact for reference.

#### Client instructions library

While **Controlled documents** is on, signed-in portal accounts at active client organizations
can open **Instructions** to download the version of each instruction in effect. The library
includes all eligible instructions for every such organization, including accounts whose ticket
access is limited to a site or whose ticket access grant has ended. Only choose **Instruction for
clients** for content suitable for that audience.

An instruction goes through the same upload, approval and effective date steps as other controlled
documents, with its own **Can approve client instructions** permission. The portal lists the
number, title as signed at approval, version and effective date after checking the approval and
the file. A future version becomes available on its effective date and replaces the previous
download. Retirement takes the instruction out of the portal from its retirement date. A staff
title edit reaches clients when a version approved with that title takes effect.

A ticket form can offer the same download and a link to the library. If there is no eligible
version, the form shows no instruction. Turning the module off hides the library and its links
while keeping the documents and form settings.

#### Reading

A supervisor assigns a document for reading to teams, to laboratory roles (Administrator,
Supervisor, Client services, Account manager, Technical staff) and to people by name, one of them
for each assignment, and removes an assignment with a reason. A team counts its members as they
stand at each moment, and a role the people given it on their account (the account administration
page's Laboratory roles) at each moment, so someone who joins the team, or is given the role,
later is asked too. Only the role itself counts: the Administrator role, which also does the
operational roles' work elsewhere, does not make its holders holders of those roles here, so an
administrator is asked for a document assigned to Supervisor only if also given Supervisor. Assignments are never deleted: a removed one stays in the history with
who removed it, when and why. Nothing is assigned or asked for a retired document, or one with a
retirement day to come.

A **Whole organization** document can be assigned across laboratories. For a document with a
named laboratory, a team must be based there and a person assigned by name or by role must belong
to a team there. Joining or moving a team into that laboratory can start requests through an
existing assignment. Leaving every team there makes the request **No longer assigned** unless
another qualifying assignment applies. Earlier acknowledgements stay recorded. A request already
on record can still be signed while its version remains eligible for acknowledgement.

A reading request asks one person to read one version, from a laboratory day. Requests are written
at the moments that decide them, so nothing has to run on the day a version takes effect:

- when a supervisor gives a version its effective date, everyone the document is assigned to then
  is asked to read it from that day;
- when a document is assigned, someone joins an assigned team or someone is given an assigned role
  (on the account administration page, when an account is created with it, by `setup_lab` or by
  any other change that gives it), each person that adds is asked to read the version in effect,
  from that day, and a version due to take effect, from its day.

People asked because they were given a role are recorded in the document's history as People asked
to read, with the person who gave the role, or, when no one was recorded on the change (the setup
command or other code), with the account given the role and the reason "Role given; no
actor was recorded on the change".

A version marked No new reading needed asks only those who have not acknowledged the version it
replaces, or, when that one needed no new reading either, the one before it, back to the last
version that needed reading. Someone newly assigned, who acknowledged none of them, is asked. A
person is asked to read a version once.

Each staff member has a To read tab beside Documents, listing only their own requests: To read (the
version is in effect, asked from today or earlier, not acknowledged, and the document still assigned
to them, to a team they belong to or to a role they hold), Acknowledged and Lapsed. The document's page shows a To read
notice to the person asked. They open the version in effect, read its file and sign the
acknowledgement. The sign-off has the meaning Acknowledged and covers the document's
number, title, type and performing laboratory and the version's label, effective date and file
checksum, size and type as the form showed them. The acknowledgement is permanent. A request not acknowledged lapses when its
version is no longer in effect, because the next version took effect or the document was retired,
and stays on record as Lapsed. A removed assignment, a person who left an assigned team, or a role
taken away, leaves the requests already written as they were; they leave the person's To read list and show as No
longer assigned, unless the document is still assigned to them another way.

Supervisors and the approvers of the type see a Reading panel on the document's page: who the
document is assigned to (teams, marked (team), then roles, marked (role), then people), and for each version given an effective date how many people are asked,
have acknowledged, have not yet and lapsed. Each version opens a Reading of version page listing
everyone asked, with their status (Not yet acknowledged, Asked from a later day, Acknowledged, Lapsed
or No longer assigned), the day they are asked from and the acknowledgement's signer and time, and
exports the same rows as CSV. The **Reader’s current laboratory** filter uses current team
memberships for the displayed rows and the export. **All readers** includes earlier requests
from people who no longer have a membership at the document's laboratory. Reading runs independently
of other work. Current requests appear under Document reading in [Due](#dated-work-and-reminders),
using the day asked.

Known limits. While the application is being upgraded, the previous release does not know role
assignments: it asks named people and team members as before, but someone assigned only through a
role is not asked to read a version it gives its effective date, a role it gives asks nobody, and it
answers with a server error on the page and the assignment forms of a document assigned to a role,
and shows requests made through a role as no longer assigned, off the To read list, until the
upgrade completes. Whether someone is asked to read a
version marked No new reading needed is decided from what they had acknowledged when it was given
its effective date, or when they were assigned; an acknowledgement made later does not take the
request back. A member added to a team, or someone given a role, is asked from each assigned document as it
stands when it is read, one after another, so a document retired or a version acknowledged at that
same moment can leave a request that shows as Lapsed, or one the acknowledgement would have
excused.

### Change control

With **Controlled documents** on, active supervisors and administrators use **Change control**
under **Quality** to propose, approve and close administrative changes and planned deviations.
The register serves the whole deployment. A proposal records what is changing, why, its impact,
who should approve it and its effective date. It can include affected controlled documents and
training topics. A planned deviation also requires a justification and a last day, a scope limit
or both. An eligible open CAPA action can start a proposal with the source action already linked.

Each draft correction preserves the earlier proposal and records the reason. Saving the draft
makes it ready for the named approver. Only that person can sign, while eligible, after reviewing
the exact proposal and its available history. **Change approval** in the signing policy can
require a reviewer who neither opened the change nor wrote any revision of its proposal.
Approval keeps the signed proposal fixed. A supervisor or administrator can withdraw a draft
or approved change with a reason. An approval already given stays in history.

A supervisor or administrator closes an approved change on or after its effective date. Closing
records a completion note, the current effective version of every affected document and one
current, completed training revision per planned topic. The evidence saved at closure stays
attached to that record. If **Training records** is off, training evidence is hidden and a change
with planned training cannot close until the module is on. The proposal's topic wording remains
visible. When **Nonconformance and corrective action** is off, the source action is hidden.

Document versions, training sessions and CAPA actions follow their own workflows. The change
record keeps the plan, its approval, closure evidence and attributed history. Closed and
withdrawn records are final.

### Training records

In **Training**, a supervisor (including the admin role) records a completed session with a topic,
a controlled document version, or both. Each session has a completion date, method, trainer and
one or more staff attendees. With Controlled documents on, a supervisor can select a version
that was in effect on the completion date. The laboratory can record an expiry date or a repeat
interval in whole months. When it records an interval, Training calculates the next date from
the day the session took place. Both fields are optional.

| Type | Additional information |
| --- | --- |
| General | Optional session summary. |
| Bloodborne pathogens | Session summary, trainer qualifications and each attendee's job title. |
| Hazardous materials shipping | Description or location of the training materials, trainer address and a statement that each listed attendee was trained and tested. |
| Privacy or Security awareness | Session summary. |

A supervisor outside the attendee list can review each revision once, with a required note.
The review keeps who reviewed and when. A correction takes a reason and keeps the earlier
details, attendee list and review in history. The new revision awaits its own review. If
Controlled documents is off, a linked version appears as **Controlled document** without a
link. A supervisor can correct or review that record when Controlled documents is on again.

Supervisors can browse the register and open the history of any staff member, including former
staff with records. Other staff see only their own completed training and review status. With
Controlled documents on, their history also shows their document acknowledgements. Recording,
reviewing or repeating training is independent of other work in Lab Ops.

### Competency and task authorization

With Training records on, supervisors can record assessments for a staff member and an
administrative area such as dispatch desk handoff. The laboratory supplies each element's name,
date and method, the assessor's name and role, the assessment date, and an outcome of **Pass**
or **Further work needed**. For either outcome, the next due date is the assessment date plus
the laboratory's repeat interval in whole months. **Due** follows the latest assessment in each
area for active staff. Each reassessment replaces the current result and keeps earlier results
in history. A supervisor can correct the current result with a reason or void a mistaken record
and enter it under the correct person and area.

Task authorizations record the staff member, task or area, grant date and who authorized it.
A supervisor can record a withdrawal with a date, the person who withdrew it and a reason.
The task can be granted again after withdrawal. The record keeps the grant and withdrawal history
and identifies the account that recorded each event. The laboratory decides who may carry out
each task. Staff access in Lab Ops follows their account roles and grants.

Supervisors and the admin role can view records for current and former staff. Other staff can
read their own assessment and authorization histories.

### Personnel records

With **Training records** on, most staff open **Training** to see their own personnel record.
Supervisors and administrators open **People** from the Training register and select a person.
The person's page brings together training, recent competency assessments and task
authorizations, and the personnel fields the reader can access.

| Record | Who can read it | Who can change it |
| --- | --- | --- |
| Named supervisor | The person, their current named active supervisor and administrators. | Administrators name, replace or clear a supervisor with a reason. Naming someone gives them access to this person's personnel record. |
| Position description | The same readers, when Controlled documents is on and they can read the linked version. | Administrators and the named supervisor can link an approved version in effect or clear the link, with a reason. |
| Credentials and evidence | The person, their current named active supervisor and administrators. | Administrators and the named supervisor can add, correct or withdraw a credential. |

A credential records its type, name, issuer, issue date and, if supplied, the issuer's number,
last valid day and one evidence file. A correction or withdrawal takes a reason. The record
keeps previous revisions and files for authorized readers. A supervisor change ends the
previous supervisor's access unless another current role allows it.

New assignments, new credentials and credential corrections require an active staff member.
For former staff, authorized readers can still open the record and managers can clear an
assignment or withdraw a credential.

Choose **Personnel credential** under **Work type** in **Due** to check recorded end dates.
Withdrawn credentials and credentials without an end date stay on the person's page.

### Staff declarations

With **Training records** on, staff open **Staff declarations** under **Quality**. The
laboratory supplies the wording for confidentiality, impartiality, interests and data integrity
and sets when each declaration is due again. A named supervisor or administrator can assign the
same statement to several active staff members at once. Each person gets their own assignment.

Only the assigned person can sign while their staff account is active. The first signature
can be recorded as soon as the assignment is made. Each signature records the exact statement
and the person's explicit answer about whether they have an interest to disclose. A yes
answer requires details. The next due date runs from the day they sign, in whole calendar months
using the laboratory's interval. Signing again before the next due date requires a reason and
keeps all earlier responses. Active assignments for active staff appear in **Due**.

Each disclosed interest awaits one review by the person's current named supervisor or an
administrator other than the signer. The review keeps who reviewed it, when and their note.
A later signature leaves earlier reviews and any interests still awaiting review in place.
A named supervisor or administrator stops an assignment with a reason and issues a new one
to change the wording or interval. Authorized managers can still stop assignments and review
individual disclosures for former staff.

An assignment, its responses, reviews, history and exports are available only to the assigned
person while active, their current named supervisor and administrators. Stopped assignments
remain available to those readers, and their outstanding reviews can still be recorded.

### External assessments

With **Internal audits** on, **External assessments** records inspections and accreditation
visits. Each assessment has a permanent number such as `EXT-000123`, a type, the assessing body,
the visit date and a performing laboratory or **Whole organization**. The register is separate
from internal audit checklists, signed reports, counts and programme coverage.

A finding records the assessor's reference, what they found, the due date, the staff member
responsible and the laboratory's response plan. Staff enter the date from the assessment or the
laboratory's own arrangements. It must fall on or after the visit date and can already be past.
Open findings appear in the owner's **My work** view in **Due**, in views of the owner's active
teams for eligible team leads and supervisors, and in supervisors' **Oversight** view.

Staff can read the register. Supervisors, administrators and staff with **Can conduct internal
audits** can record visits and findings, correct open findings with a reason, and complete or
withdraw them. A completion records a note on the response. A withdrawal records why the
finding was withdrawn. Both keep the finding and its history. Being named as owner gives the
staff member the work in **Due**. Changes to the register require the audit role or capability.

With **Nonconformance and corrective action** also on, audit staff can open a nonconformance
from an open finding with **External assessment** as its source. A supervisor can start a CAPA
for **Audit finding**. The new record has its own workflow, and its **External findings** section
links back to the finding. Completing or withdrawing the finding keeps its links. Removing a
link requires a reason and keeps both records and the history of their association.

### Internal audits

The internal audits module records audits of the laboratory's own work against its requirements.
An audit has a permanent number such as `AUD-000123`, a title, its scope (the areas audited and,
when given, the processes and the requirements and documents audited, written as text), its
criteria, the planned first and last days, the team responsible for what is audited, the manager
named for it, the lead auditor and the other auditors. Every staff role reads every audit, its
checklist and its findings. Supervisors, the admin role included, and holders of the explicit grant
Can conduct internal audits ("audit staff") plan audits and change their plan and checklist, and
only they can be named as auditors. The manager named on an audit is never one of its auditors; this
is the product's choice. The manager acknowledges the report, and until they do, audit staff can
name another manager with a reason.

| Status | What happens |
| --- | --- |
| Planned | Audit staff write the plan and the checklist and give a reason when changing the plan after its first save. Each auditor makes their statement. The lead auditor starts the audit. |
| In progress | The auditors who have made their statement answer the checklist, list what they examined, add files and record findings. The plan can still change, with a reason. |
| Reported | An eligible signer has approved the prepared report. The plan, the auditors, the checklist, what was examined, the files and the findings no longer change, except that a supervisor can withdraw a file. Findings are followed up and closed, and the manager named acknowledges the report. |
| Closed | The report is acknowledged and every finding is closed. Nothing changes any more, except that a supervisor can withdraw a file. |

Each auditor states on the audit that they do not audit their own work in it. An auditor who
belongs to the team responsible when they state it gives the reason they audit it all the same, and
the audit shows them as a member of that team. Asking for the reason, rather than refusing a member
of the team, is the product's choice: ISO 15189:2022 §8.8.3 asks for auditors independent of the
activity audited "wherever resources permit" ([roadmap sources](roadmap.md#sources)). Choosing
another team responsible clears the statements already made, and each auditor states again. An
auditor answers questions and records findings only after their statement, and the report is
signed only once every auditor named has made one.

The laboratory writes a checklist for each audit, one question per line, each with an optional
requirement or clause, up to 200 questions. An auditor answers each question as conforming, a
finding, an observation or not examined, with a note on what was examined and found (required for
every answer but conforming). Answering again replaces the answer shown; the history keeps each. A
question with an answer no longer changes; one without can be changed or removed, and a removed
question is kept as removed. The product ships no checklist library and no scoring.

A finding (`AUD-000123-F2`) records what was found, its class, the requirement, the evidence, a date
for the response and, optionally, the checklist question it answers. Supervisors keep the
laboratory's finding classes in two lists, those that need corrective action (such as a major or
minor nonconformity) and those that need none (such as an observation or an opportunity for
improvement); the product ships none, and a finding cannot be recorded until a supervisor has
saved one. A finding of a class that needs corrective action needs a response date. A finding keeps
the class it was recorded with, and whether that class needed corrective action, when the lists
change. While the audit is in progress an auditor changes a finding or withdraws it with a reason;
a withdrawn finding is kept and listed in the report as withdrawn before the report.

While the audit is in progress, the auditors who have made their statement list what they
examined, each with an optional note on what they looked at: a ticket they may open, by its number;
a nonconformance or a CAPA, by its number, while the nonconformance module is on; a controlled
document, by its own number, while the controlled documents module is on, recorded with the
version in effect that day or as having none; or a record in one of the laboratory's other systems
(system, record type, scheme, identifier, label and address, as a nonconformance's linked records
are), never a patient, research participant or donor. A record is listed once on an audit; an
auditor removes one with a reason, and it stays listed as removed. A ticket shows only to readers
who may open it: on the audit's page, in its history and on the signing pages it is left out for
anyone else. While the nonconformance or controlled documents module is off, the records of that
module already listed show by number without a link and cannot be removed. A record in another
system lists, on its own page, the internal audits that examined it. The auditors also add files of
what they examined, such as a photo of a logbook page, with one description for the files chosen;
each is inspected and given a checksum, as a nonconformance's files are, and is never changed or
deleted. A supervisor withdraws a file with a reason at any time, even after the report or once the
audit is closed; a withdrawn file stays listed and only supervisors can still download it. Every
staff role reads what was examined and the files and downloads the files; each download is
recorded, and supervisors read who downloaded which file.

Once every auditor has made their statement and every question is answered, the lead auditor uses
Prepare report to save the summary and conclusions. A later change to the audit requires the lead
to prepare it again. Preparing it again requires a reason and keeps the earlier summary in
history. By default, a supervisor who did no work on the audit signs the prepared report. If the
laboratory turns off independence for audit reports, the lead auditor or a supervisor can sign,
subject to their existing eligibility. The named manager cannot sign approval and is responsible
for acknowledging the report after approval.

Approval keeps the meaning Approved and covers the plan, the auditors with their statements, the checklist
with its answers, what was examined (each record by its number, a document with its version, a
record in another system by its system, type, scheme, identifier and label, with the notes; the
tickets the signer may open), the files (name, description, size and SHA-256 checksum, withdrawn
ones marked), the findings and those withdrawn, and the summary. The manager named on the audit
acknowledges it with a sign-off meaning Acknowledged, which covers the report as it stands and the
report's signature. Both pages show exactly what the signature covers, and signing is refused when
the audit, or anything the page shows, changed after the page was opened, as for signed closings
(above). The database refuses to change the plan, the auditors, the checklist, what was examined or
the findings of a reported audit, to add a record examined or a file to it, to change the report's
summary and signature or the acknowledgement, and to delete an audit, an auditor, a question, a
finding, a finding's link, a record examined or a file.

From the audit's start until it closes, audit staff and the manager named on it link the
nonconformance or the CAPA that answers a finding by its number, raise a nonconformance from the
finding (its source is Audit finding, and the nonconformance module's rules decide who chooses its
owner), or, for a supervisor, start a CAPA from it (opened for Audit finding). A link is removed
with a reason and kept as removed. This needs the nonconformance module on. While both modules are
on, the nonconformance's or CAPA's page lists the findings it answers under Audit findings. After
the report is signed, an auditor named on the audit or a supervisor, who is not its manager, closes
each finding with what was carried out and how it was checked; this is the product's choice. A
finding whose class needs corrective action closes only with a nonconformance or a CAPA linked, but
the linked record need not be closed first: the person closing the finding judges whether the
action was carried out and checked, and a CAPA's own effectiveness check continues on the CAPA. The
audit closes once its report is acknowledged and every finding not withdrawn is closed. A planned
audit cannot be cancelled in this version.

The Internal audits list opens on the audits not closed and shows each one's open findings and
whether a response is overdue; Mine lists those on which the reader is an auditor or the manager.
Audit findings lists the findings of every audit, the open ones by response date, with filters for
overdue responses and the reader's audits. The audit's history lists each change with who made it,
when and the reason. Planned audit dates and open finding response dates appear in
[Due](#dated-work-and-reminders) for eligible staff.

#### Audit programme

An audit programme (`PRG-000123`) sets out what the laboratory audits in a period it chooses, of up
to three years: a title, the first and last day, and how audits are carried out, who is responsible
and how results are reported. Its items are the areas, processes and requirements it covers, each
numbered in the programme, with how many audits of it fall due in the period (1 to 12), what that
frequency takes into account (importance and risk, changes affecting it, results of previous
audits, nonconformances and incidents, complaints, external assessments) and the reason for it. The
product sets no default frequency. Every staff role reads every programme. Audit staff give a
reason when they change the programme or an existing item, even before the first approval. Adding
an item uses its reason for the frequency as the reason for the addition. Editing an item requires
its own change reason. A removed item stays on record with the reason it was removed.

A supervisor, including an administrator, signs the programme with the meaning Approved. The
signature covers its details and every item, with those new in this revision
marked, and the items removed with their reasons. Each approval is a numbered revision, kept with
what it signed and readable on its own page. A programme is a Draft until its first approval, and
Approved after one. Any change to its details or items after an approval makes it Changed since
approval until a supervisor approves it again. Approval is refused while the programme has no
item or nothing has changed since the last approval.

An audit's plan names the items it is planned from: items an approval has included, not removed,
of programmes whose period has not ended. An item the plan already names stays on it if it is
removed later, and what a reported audit is planned from no longer changes. Plan an audit beside
an item opens the plan with that item and its area, processes and requirements filled in, and the
audit's page shows the items under Planned from the programme.

The programme's page shows its coverage, worked out each time from the audits as they stand. Each
approved item's period is split into as many equal parts as its audits (whole months where the
period's months divide equally, otherwise runs of days that differ by at most one, and one part
for each day when the period has fewer days than audits), and an audit counts in the part
holding the day it started or, before it starts, its first planned day. Each part is Audited (an
audit counted in it is reported), In progress, Overdue (its last day passed with no audit started),
Planned, Due (today falls in it and nothing is planned) or Not yet due. The page also lists the
audits counted outside the period, the open findings of every audit planned from each item, and
whether a response is overdue.

#### Audit summary

The Audit summary, opened from the Internal audits list, counts for a management review what the
module recorded, over the last twelve calendar months, the current month included, in the
laboratory's time zone. Every staff role reads it. For each audit programme whose period has
started and overlaps those months, whatever its status: each item an approval has included and that
is not removed, with its audits in the period and how many of those parts are audited, in progress,
overdue, planned, due or not yet due, as the programme's page works them out, over the programme's
whole period; items waiting for approval and removed items are not counted. Each month: the audits
started and the reports signed, and of those reports the audits planned from a programme's item and
those planned from none. The findings of the reports signed in those months, withdrawn ones left
out, by the class they were recorded with and by the area of each programme item their audit is
planned from, as the item reads now (a finding counts under each of its audit's areas; the findings
of audits planned from none are given apart, under the table), each with how many are closed and
open today. The open
findings of every audit whose response date has passed, by class and by how many days ago: 1 to
30, 31 to 90, or more than 90. Classes and areas are compared as trend rules compare areas. The
laboratory's date is read when the page starts to be drawn, every table is counted from one reading
of the records after it, and the
page shows no finding's text, evidence or requirement. The page shows counts only, with no score,
rate, target or judgement, and links the responses past their date to the findings list showing
them. Which figures a review needs is the laboratory's decision; the choice of these figures is
this product's.

### Management reviews

Use **Management reviews** under **Quality** to record the meeting date, period covered,
participants, minutes, decisions and follow-up actions. Supervisors and administrators with access
to every region manage the register. With **Region access** on, they need a current
**Every region** grant. They can assign an action to any active human staff member.
Assignees can read their current assignments and complete open actions. An assignment gives
access to the action details and its originating review number. The meeting and the histories of its
review and actions require management access.

The review shows live counts across the deployment for both dates of the period and the days
between them. The counts reflect current source records. They include authorized ticket and
service figures, exclude restricted tickets and add figures for enabled quality modules.
The saved meeting record and its history contain the entered text and dates. Only eligible
supervisors and administrators can correct the meeting or action details, correct a completion
outcome or withdraw an open action. Each correction or withdrawal requires a reason and is
attributed in history.

### Lab eVal

Staff can read the software register while the module is on. A supervisor sets the risk
scale and records a system with its owner, supplier, intended use and connections. A
proposed version includes its configuration and the change from the previous approval.
The version under evaluation and the version approved for use are distinct.

The owner or a supervisor prepares a plan. Each requirement has a risk rating and a way
to evaluate it. The laboratory can plan a test, accept existing evidence with a reason,
or give a reason for requiring no test. A staff member with the plan approval grant
signs a particular revision before testing. An approved revision stays in the history.

Record a scripted or unscripted test against the requirements it covers. Each result
keeps the tester, time, observations and evidence. A correction adds a reason and a
new record. The coverage page shows missing work and open failures. For an exception,
record its impact, correction and retest or the reason for accepting it and any limits.

The release decision brings the evidence, exceptions, gaps and readiness answers together.
The owner signs in one capacity and a person with the quality grant signs in the other.
Both sign the same facts. The second signature cannot change the proposal. Approval,
approval with limits and rejection are separate outcomes. A rejected proposal leaves
the previous approval in place. An approved version has a printable package and a ZIP
archive with its evidence and checksums. Each export is recorded.

Record a supplier release or other change and the functions it affects. Either give the
reason it needs no new validation or start a new evaluation from the approved version.
A supervisor can set the review interval for each system. The signed review gathers
changes, exceptions and linked nonconformances. Retirement records why use ended and
where the records remain readable. It preserves the approval history.

### Recurring checklists

The Checklists module schedules recurring staff work such as opening the dispatch desk. The
laboratory writes the checklist and sets the schedule. With Checklists on, active staff can find
their assigned runs under **Quality**. Staff can work runs assigned to them or to an active team
they currently belong to. Supervisors and administrators with access to every region can manage
templates and work any run.

A template fixes the title, item order, assignee and daily, weekly or monthly schedule. The
first due date anchors the entire schedule. For a monthly schedule, a short month uses its last
day and a later month uses the original day when it exists. An optional performing laboratory
identifies the work's location. A linked controlled document is available to readers with
current access while Controlled documents is on.

A scheduled job creates one run per due date using the deployment's calendar day. It catches
up missed dates in batches when the scheduler next runs with Checklists on. To change a schedule,
retire the template with a reason and create a replacement. Retirement ends generation but leaves
created runs available. A manager can cancel an open run with a reason.

Record each item's result as **Done**, **Failed** or **Not applicable**. **Failed** and
**Not applicable** require a comment. Corrections before signing require a reason and preserve
earlier entries. After every item has a result, an eligible staff member signs the run as
**Reviewed**. The signature binds the exact results and comments reviewed and locks further
result changes. The laboratory can require an independent signer for **Checklist run** in
the signing policy. With this setting on, any result entry counts as a contribution, including
an earlier entry that was later corrected.

A current failed result can start one internal ticket or nonconformance, even after signing.
Staff open the form and supply the details. The new record follows its own access rules.
The link appears only to eligible readers, and correcting a result preserves any link on the
earlier entry. [Workflow](workflows.md#recurring-checklists)

### Client onboarding checklists

With Checklists on, account managers, client services staff and administrators can start a
checklist from an active client organization they can open. Choose **Account setup** or **Account
change** and write the steps the laboratory needs. Each checklist has a fixed title and order
of steps. A client organization can have several checklists.

Choose an active staff member with current access to the organization and set a due date for
the steps. A manager can change the assignee or date of a pending step with a reason. Staff
with current access to the organization and at least one assigned step can read the checklist
and its history. They can record or correct their own steps. Managers can record or correct
any step for organizations they can open. Pending assignments appear as **Onboarding step**
in **Due**.

Record **Done** or **Not applicable**. An inapplicable step needs a comment. Corrections need
a reason and keep the earlier result in **Record history**. Once every step has a result, a
manager can finish the checklist. A manager can also cancel an open checklist with a reason.
Finished and cancelled checklists and their history stay readable to eligible staff.

An inactive organization keeps its checklists. Managers and assignees can continue existing
work under the same access rules. Starting a checklist requires an active organization.
Finishing records the manager and time without a signature. The checklist records the
laboratory's work. Staff carry out portal account changes or other work in the relevant
workspace. [Workflow](workflows.md#client-onboarding-checklists)

### Inventory

Staff with access to every region can check internal supplies by performing laboratory.
Supervisors and administrators with that access register items and receive, issue and
recount lots at active laboratories. A recount needs a reason. The history keeps each
movement and the balance it produced. The laboratory chooses each unit and optional minimum.
Changes to a name, minimum, location or expiry date require a reason and keep earlier values.

Available stock excludes lots past their expiry date. The register flags low stock, empty
items and lots with stock that have expired or will expire within 30 days. Inventory and
[client supply counts](#low-stock-for-client-supplies) are independent. See the
[Inventory guide and demonstration](inventory.md).

### Equipment register

With Equipment on, active staff can read the register across performing laboratories. Supervisors
and administrators with access to every region register, edit and retire equipment. Each record
has a permanent equipment number, a unique tag, a name, a custodian and optional identifying
details. Equipment can name a performing laboratory or apply to the whole organization.

The current custodian and staff who manage equipment can record and correct calibration and
maintenance events. Each event has a date, a note and an optional next due date. Recording an
event sets or clears the date for its own type. A staff member who manages the register can
also change either date directly. The laboratory sets the dates.

Corrections keep earlier values and a reason in the history. Correcting an earlier event leaves
the current schedule in place. Correcting the latest event's next date updates the current date
only if it still matches the event's previous next date. Retirement removes
equipment from current work and preserves its record, events and history.

With Nonconformance and corrective action also on, the owner or a supervisor can link equipment
from an open nonconformance. Staff can open the linked record from either page. Retirement
keeps those links. [Workflow](workflows.md#equipment-register)

### Suppliers and referral laboratories

With Suppliers and agreements on, supervisors and administrators with access to every region
can use **Suppliers** under **Quality**. The register covers suppliers, service providers and
referral laboratories. Keep the service description, approval status, evaluation date and notes,
and an optional certificate number. The laboratory makes the approval decision and enters the
certificate number from its own records.

A supplier can have several agreements, each with its own term and file. Staff can replace a
file and still open earlier versions. Corrections and retirement require a reason and preserve
earlier values in **Record history**. Retirement prevents adding an agreement to that supplier.
Existing agreements stay available for updates and can be ended with a reason.
[Workflow](workflows.md#suppliers-and-referral-laboratories)

### Client agreements and their review

With Suppliers and agreements on, eligible staff see **Agreements** on the client organization.
Account managers, client services staff and administrators who can open the organization can add,
edit and end its agreements. Other staff who can open the organization can read only agreements
currently assigned to them. The same access covers earlier files and history. Client portal
accounts cannot open these records.

A new client agreement needs an active organization, a file, a named reviewer with current
access to the organization and a first review date. Only the current named reviewer records a
review. The review keeps the file current at the time, the outcome, the note and the next date
if one was entered. Further reviews preserve earlier reviews. The **End recommended** outcome
records the reviewer's recommendation. An agreement ends when a manager uses **End agreement**
and enters a reason. An inactive organization keeps its agreements and eligible staff can
continue existing work.

While an open agreement has a review date, the reviewer can find **Agreement review** in **Due**
under **My work**. Team views include reviews assigned to team members on agreements the
reader can open. Supervisors who can manage clients can see those reviews in **Oversight**
within their organization access. Only the current eligible reviewer receives reminders.
[Workflow](workflows.md#client-agreements-and-their-review)

### Service disruptions and continuity exercises

With Service disruptions on, active staff supervisors and administrators with access to every
region can open **Service disruptions** under **Quality**. Log an outage or period of limited service
with its start time, what was affected and actions taken. The record shows **Ongoing** until
you enter an end time, when it shows **Restored**. The start and end use the laboratory’s
time zone.

You can link a posted [client notice](#client-notices), including an expired or withdrawn
notice. The disruption shows the notice’s current status and links to the staff notice.
The staff notice also links back to the disruptions that reference it. Posting and withdrawing
notices follow the client notice workflow. Both registers are internal to the laboratory.

Open the **Continuity exercises** tab to record an exercise’s date, scenario and lessons learned.
Each disruption and exercise has a permanent number. Updates and corrections require a reason
and keep earlier values and authors in **Record history**. The registers record work entered
by staff. The laboratory manages its continuity plan separately.
[Workflow](workflows.md#service-disruptions-and-continuity-exercises)

## Dashboards

Staff land on **My work** unless they have the supervisor role, including through the
administrator role, in which case they land on **Desk oversight**. Tabs offer their other
dashboards. Portal users land on their own [home page](#client-portal-rules).

| Dashboard | Who sees it | What to check |
| --- | --- | --- |
| My work | All staff | Personal queues and deadlines |
| Desk oversight | Supervisors and team leads | Open tickets by team, age and member, work due soon or overdue, complaints and service measures. Opens [Desk reports](#desk-reports) for monthly figures |
| Client accounts | Owners of active organizations and account managers | Tickets and complaints for the organizations they own, longest waits, missing contacts and portal access ending within 30 days |
| Quality work | Supervisors and the approvers and auditors of enabled quality modules | Their decisions, overdue work, document reviews due within 30 days and links to the available summaries |
| Laboratory setup | Administrators | Empty teams, missing service targets, certificates expired or expiring within 90 days, scheduled jobs and notices |
| Records review | Staff with Can review access and audit records | Audit review dates, emergency access to review and unused accounts |

With Lab eVal on, **Due** includes dated reviews of systems you own. **Quality work** shows
overdue reviews across the laboratory to supervisors, administrators and holders of either
software approval permission.

Every dashboard keeps these rules:

- Each row counts what one list shows when it is opened with the filters the row names, read
  through the same permissions as that list. The count and the list agree at the moment of
  reading, so a restricted ticket a person may not read is never counted. A ticket can be counted
  in more than one row.
- A row shows only to a person who may open its list, and only while the optional module it needs
  is on.
- A row that counts nothing still shows, at zero. A row that cannot be counted says so, and the
  rest of the page shows. A row whose audience cannot be worked out is left out.
- The page is counted on each visit, in one reading, and shows the time of the count in the
  reader's display time zone. Figures share that moment. Service clocks use their saved
  calendars, ticket days use the performing laboratory when there are several laboratories,
  and organization-wide dates use the deployment time zone. The page is served fresh on each
  visit.
- Rows count tickets and quality records. They never show form answers, person-level keys or
  patient-marked values, so no figure counts or names a patient. The only people a row can name
  are staff, by their work.

My work answers what to pick up next and what is about to go wrong for the person. Each row
opens a list. The **Due** row opens the personal list across the modules in use.

| Row | What it counts | Shown to |
| --- | --- | --- |
| My open tickets | Tickets assigned to the person that are open or waiting, with how many have a service clock past its due time and how many are due soon. The oldest is measured from the latest assignment to the person. | Every staff role |
| To decide | Waiting approval steps the person can decide, with the overdue part. | Every staff role |
| My tasks | Open ticket tasks assigned to the person, with the overdue part. | Every staff role |
| Waiting for our answer | Tickets assigned to the person, open or waiting, where the client spoke last: the latest portal reply or logged contact from the client has no reply from the laboratory, and no logged contact that reached the client, after it. A voicemail or a call with no answer is not an answer, a withdrawn reply counts for neither side, and internal notes change nothing. The oldest is measured from the client's entry. | Every staff role |
| Unassigned in my teams | Open or waiting tickets in the person's teams with nobody assigned. | Every staff role |
| My complaints with no decision recorded | Complaints assigned to the person, not closed, with no decision recorded on whether to investigate. | Every staff role |
| Active organizations without an active contact | Active client organizations with no active contact. | Client services, account managers and administrators |
| Due | The items in the person's [Due list](#dated-work-and-reminders), with the earliest date and a link to just the overdue items. | Every staff role |
| Waiting on the client too long | Tickets assigned to the person that have waited on the client for more than the laboratory's number of days, counted in whole laboratory days from the latest change to that status. | Every staff role |

The ticket list includes filters for Waiting for our answer, Waiting on client since before
a date, and complaints with No decision recorded. The findings list also offers Mine, response
overdue.

The number of days after which a ticket has waited on the client too long is the laboratory's
setting. It starts at 7, which is a starting value and not a rule, and an administrator changes
it to any whole number from 1 to 90, with a reason, on the Dashboard settings page. Each change
is recorded in the audit history with the number before and after. A change saved after the form
was opened refuses the save and keeps what was typed. The setting changes what the Dashboard
counts and nothing else: no ticket is chased, changed or closed by it.

Desk oversight shows which complaints a supervisor may review independently. It also flags
complaints still waiting for a decision more than 5 laboratory days after logging. An
administrator can set this interval to 1 through 60 days with a reason. Both rows exclude
restricted tickets. Open work and age tables follow the reader's ticket access.

The service measures compare the last four full weeks with the previous four. Weeks run
Monday through Sunday in the deployment time zone. The comparison uses the totals for each
period. A missing denominator gives no percentage. Tickets without targets and tickets in
restricted categories are excluded.

| Measure | Counted in the week | Numerator |
| --- | --- | --- |
| First response on time | Tickets with a first response due | Answered by the due time |
| Resolution on time | Tickets with a resolution clock, at their latest resolution | Resolved by the due time |
| Reopened | Changes to Resolved | Changes from Resolved to Open or a waiting status |

Reopenings can exceed resolutions. A ticket that changed status several times appears once in
the linked list. Client accounts uses 90 laboratory days including today for its service history
and leaves out restricted categories. Its current work follows the owner's access.

### Desk reports

Supervisors and administrators can review one calendar month of desk activity at a time.
Team leads see only the teams they currently lead. The figures use current ordinary ticket
access, including team and location limits, and exclude restricted categories for every role.
The month follows the deployment time zone. The current month runs through today.

Desk reports shows ticket openings by team, category, client organization and channel. Service
targets use the definitions from Desk oversight. First responses are grouped by when they were
due, with unanswered targets that are still within time shown as pending. Resolution targets
count the latest completed resolutions in the selected month. Elapsed times measure from
ticket opening to the recorded response or resolution, and include waiting time. Complaints
opened and closed use the dates of those events. Time worked uses the work date and the current
corrected minutes, grouped by person, team, category or client organization.

**Service by client** puts each client organization’s openings, first response and resolution
outcomes and complaints in one row. It includes organizations with activity on older tickets
even if they opened no tickets that month. Tickets with no organization have their own row.
The same dates and access limits apply to the table and its CSV.

**Problem reasons** counts eligible tickets once in the month they opened, using each ticket's
current client organization, site, category and reason. It includes closed tickets, reasons
later retired, and tickets in the eligible categories with no reason recorded. Staff can see the
same monthly breakdown for one organization on its detail page, limited to tickets they can
read through ordinary access. Both pages and the report download exclude restricted ticket
categories for every role. Client portal accounts cannot see these counts.

Staff can download each report table as CSV for the selected month. The export checks access
again and records the account, table, month, row count and checksum. The figures and downloads
exclude conversation, hidden drafts, form answers and person-level external keys.

### Service ratings

From **Desk reports**, an administrator with unrestricted region access can open
**Service rating settings** and give a reason to turn ratings on or off. Ratings start off.
Only a change to **Resolved** while ratings are on can offer the question. Closing an
unresolved duplicate does not qualify.

Only the account that raised the ticket through the portal can answer. At resolution and
when answering, the account and its client organization must still be active and match
the ticket. A ticket for a site requires a current grant covering that active site.
A requester can rate their own ticket raised without a site even without a grant.
Restricted and privacy tickets are excluded from the question and the counts.

The portal asks “How satisfied were you with the service on this request?” The requester
can choose **Satisfied**, **Neutral**, **Dissatisfied** or **Skip** once while the ticket is
**Resolved**. The choice is final and leaves the ticket resolved. A reply reopens the
ticket and ends that invitation. Resolving the ticket again can start a new one.
Turning ratings off prevents answers and keeps the counts. Turning them back on restores
pending questions only for resolutions that are still eligible.

**Service ratings** and its CSV count each eligible resolution in its resolution month
within the reader's current Desk reports scope, including after a reopening or closure.
A later answer counts in that same month. Responses include only the three ratings.
A skipped or unanswered question still counts toward eligible resolutions.

### Request and approval counts

From **Desk reports**, open **Request and approval counts** for the same month. The page uses
the same readers, ordinary ticket scope, deployment calendar and audited CSV downloads as Desk
reports. Tickets in restricted and privacy categories are excluded for every role.

The reports cover tickets that started with a ticket form and an approval plan. For each form,
they show tickets raised, approval outcomes and elapsed decision times by step, decisions by
client organization, and open tasks and tasks finished late by team. Events count in the month
they occurred. Tasks still open count at the end of the selected period. A request for an
approval decision counts as past due in the month of its deadline if still waiting after it.

In **Edit form**, an administrator can choose one active **Number field for approval totals**
that holds no patient information. Tickets keep the choice made when they were raised. The
report totals the recorded amounts at the time of each decision, by form, step, number field
and decision outcome. Marking a field as patient information excludes its amounts from reports,
including earlier decisions. The figures are aggregates and omit individual approvers, client
contacts, patient information and notes.

## Inbound API

The laboratory can connect external systems to open and follow nonconformances, attach
external references to tickets and read selected order and pickup information. Administrators
choose each token's scopes and the connection's client, site and category grants. Restricted
tickets stay out of the API. Staff can review calls in **Audit review → Inbound API** with
the audit review capability. [Inbound API setup and reference](inbound-api.md)

## Outbound webhooks

Administrators with access to every region can register a receiver for an external system
that is already connected. The deployment supplies the exact HTTPS address. Administrators
choose which events to send and give a reason when they register, change or stop the
subscription. Subscriptions start off. Ticket events include opening, status changes and
closing within the system's current organization, site and category grants. With the
nonconformance module on, a system can also receive status changes for nonconformances it
opened and CAPAs currently linked to those records.

The scheduler signs and sends each message. Messages carry the event and record number, plus
the new status code for nonconformances and CAPAs. The scheduler checks current scope and
subscription approval before delivery. The system's **Outbound webhooks** page shows recent
deliveries and records who changed its subscriptions. [Setup and delivery reference](webhooks.md)

## Assistant access

A laboratory can enable [assistant access](assistant-access.md) for selected staff roles and
portal accounts. The laboratory chooses available look-ups and each optional ticket action.
Every call needs the connection grant and current access to the record. An administrator or the
person who connected the assistant can end its access. The application calls no AI model.

Ticket actions start off and each needs its own approval. Staff can approve logging a ticket
for a client organization, adding an internal note or taking a ticket themselves. A portal
account with current access can approve raising a ticket from an eligible service form or
replying on a ticket it raised. Use the portal for forms that require patient information and
for replies that would reopen a ticket. Ticket entries credit the account and show the
assistant's name, including on the first note or portal message.

Patient information starts off and needs a separate agreement statement, registration,
staff capability and personal approval. Each permitted read returns one value and leaves
an access record. The **Assistants** list in Audit review records the outcome of calls
without keeping the conversation or returned values.

## Roles and capabilities

| Account or grant | Access |
| --- | --- |
| Any staff role | Read and work authorized tickets. Log contact, assign tickets, manage non-person links, fill form details and save personal views. Acknowledge the controlled documents they are asked to read. |
| Client services or account manager | Maintain client organizations, sites, contacts and portal access. Import organization data. |
| Supervisor | Read restricted tickets across teams within their location scope, review eligible complaints, withdraw replies or files, read a ticket's audit history and who opened it, share saved views and manage team membership. Choose the owner of a nonconformance, close one they do not own with a signature, reopen one and withdraw its files. Open a CAPA and choose its owner, approve its plan with a signature, verify done actions that are not their own and that they did not mark done, grant or refuse more time asked for by someone else, close one they do not own with a signature, reopen one, and keep the CAPA lists, the recurrence watch period included. Write, change and retire trend rules and record each trend's CAPA decision. Record whether a possible recurrence of any CAPA is one (its owner can too). Manage controlled documents: add them, upload versions, send them for approval, set the day each takes effect, withdraw versions, retire documents and assign them for reading. Plan internal audits, be named as an auditor, write and approve the audit programme, keep the list of finding classes, start a CAPA from a finding, close the findings of audits they do not manage, withdraw an audit's files and see who downloaded them. |
| Administrator role | All operational roles plus laboratory settings, security and privacy contacts, the laboratory director, the Security settings page, optional modules, the dashboards' settings, teams, team access, taxonomy, forms, catalogs, external systems, regions, laboratories, regional staff grants, placement and ticket rules, business calendars, targets and scheduled jobs. |
| Superuser | Manage identities and explicit grants through the admin console, including an optional last day for a capability given directly to an account. The staff workspace still requires a role. |
| Can view patient information | An explicit grant to a staff account or group. It permits protected person-link actions and protected form-field actions on authorized records, and privacy work within ordinary scope while Privacy records is on. |
| Can access tickets across teams | An explicit grant to a staff account or group, effective with a laboratory role. When team access is on, it permits access to unrestricted tickets across teams within the holder’s location scope. A superuser can give a direct grant a last day. |
| Can use emergency access | An explicit grant to a staff account or group, effective with a laboratory role. Nobody holds it until a superuser gives it. After giving a reason, its holder can, for 60 minutes, open one eligible restricted ticket within their location and team scope to read it without changing it, and, without Can view patient information, reveal the patient-marked answers and person-level key of one ticket they may open (Emergency access, below). |
| Can review access and audit records | An explicit grant to a staff account or group, effective with a laboratory role. It opens the Audit review workspace for change events, access records and account sign-in history, filtered and exported, and counts of them by person over a period, with each use recorded. Its holders also record and sign reviews of these records, add notes to them and set how often reviews are due. They also open Access review: every account with what it holds and who gave it, and the accounts unused for a period they set; and they record and sign access reviews there, deciding to keep or remove each grant the accounts hold, and review each use of emergency access. |
| Can approve procedures, Can approve policies, Can approve forms, Can approve external documents, Can approve client instructions | Explicit grants to a staff account or group, one for each type of controlled document, effective with a laboratory role. Nobody holds them until a superuser gives them. Eligible holders sign approvals or returns for versions of that type in review and read every version, its history and who has read it. Administrative withdrawal requires a supervisor. |
| Can conduct internal audits | An explicit grant to a staff account or group, effective with a laboratory role. Nobody holds it until a superuser gives it. Where the internal audits module is on, its holders plan internal audits and change their plan and checklist, and write and change the audit programme, as supervisors do, may be named as auditors, and as auditors named on an audit record it and close its findings unless they are its manager. |
| Can approve software validation plans | Staff with this grant can sign a Lab eVal plan. |
| Can sign software releases for quality | Staff with this grant can sign a Lab eVal release in the quality capacity. The other capacity belongs to the system owner. |
| Client account | Raise, read and reply to tickets within its portal scope. |

### Staff team access

**Team access** starts off. An administrator can switch it on under **Setup** with a reason.
The change requires recent identity confirmation and is recorded in the setting’s history.
Prepare team memberships first. Staff with no team can lose ordinary ticket access when the
setting is on.

With the setting on, staff normally see only tickets assigned to their teams. Administrators
and supervisors can read across teams. **Can access tickets across teams** extends access to
unrestricted tickets. Restricted categories still require membership of the responsible team
or a supervisor or administrator role. When **Region access** is on, everyone must also have
access to the ticket’s region or performing laboratory. Client portal accounts use their
organization and site rules.

A current approval or task assignment can let staff open an unrestricted ticket for that
work even when they lack ordinary ticket access. With **Team access** on, the ticket must
also be within their location scope. Assignment alone gives no access through ordinary
queues, search, counts or client timelines. It gives no permission to reveal patient
information, send a staff reply or make other ordinary ticket changes.

### Staff region access

Regional access starts off. Before turning it on, an administrator must give every active
staff account an effective region grant or team membership. Named grants and the separate
**Every region** grant can carry a last day and appear in access reports and signed reviews.
No role grants every region. With the policy on, staff can read tickets in a region they hold
or at a performing laboratory where they belong to a team. A named region grant also
covers the region's tickets worked at another laboratory. **Every region** covers
tickets without a recorded region. Otherwise those tickets require membership at their
performing laboratory. Restricted categories, patient-information permissions and emergency
access still apply inside this scope. A move or correction that puts a ticket outside a
person's scope ends their access and preserves the history.

The client directory uses each organization's current country and those of its active sites.
Staff can read organizations whose own or active site country is mapped to a region they
hold, or whose tickets include one they can read.
**Every region** covers organizations without a mapped country, too. Directory searches,
lookups, imports, portal account administration and the client dashboard use this scope.
Moving a portal account requires access to both organizations.

## Client portal rules

A portal account belongs to one organization. It can be granted access to the whole
organization or to listed sites. It can also read tickets it raised in its current organization.
Without an effective access grant it sees only those tickets and raises tickets without a site.
Staff may give the access a last day. After that day ends, in the laboratory's time zone, the
access grants nothing and the account is treated as one without a grant until staff set it again.
Moving an account to another organization resets its access, including its last day and approval
settings. A grant can authorize client decisions for the whole organization or for active sites
within its reading scope. Approval access expires with the grant. Client accounts have no staff roles. Replies from staff identify the team and the laboratory.

The home page links to **Needs my decision** when there is a current client step the account
can decide. It also shows tickets waiting for the account and the five latest laboratory replies
it has yet to open, using that account's own ticket openings. A withdrawn reply drops out.
The service menu, open and resolved tickets, contacts for the organization and laboratory,
and a reminder in the last 30 days of the account's grant use the same scope. A resolved
ticket eligible for automatic closing shows the day it can close, when the laboratory has
set a period. A client reply before closing reopens it. **Instructions** opens the
[client instructions library](#client-instructions-library) when Controlled documents is on.

## Client notices

Administrators and supervisors with unrestricted region access can post and withdraw notices for
active client organizations, active sites, or organization types. Use notices for general updates
such as changes to opening hours. Keep patient information, results, reports and other sensitive
information out of the title and text. Choose one way to select recipients and review the wording
and audience before posting. One notice can reach up to 500 portal accounts. For a larger group,
choose smaller, separate audiences. A change to the audience after review requires a fresh review.

The post fixes which accounts are recipients, even when its first day is in the future. Selecting
an organization or organization type includes its active portal accounts, including accounts
without a site grant. Selecting a site includes accounts with a current whole-organization
grant or a grant to that site. Each account counts once. To keep access, the account must
still be active and belong to the same active organization. A site notice also requires
access to at least one active site the account qualified through when the notice was posted.
An account added later never joins an earlier notice.

The portal shows notices during their effective dates, including both the first and optional last
day in the deployment time zone. A client can acknowledge a notice once when asked. Staff can
see which accounts acknowledged and open an internal follow-up ticket for an eligible account
that has yet to acknowledge. Posting keeps the original text and audience in staff history. To
remove a notice from the portal, withdraw it with a reason.

With email configured, recipients with an email address can get a generic link to sign in and
read their notices. The email carries only the availability message and sign-in link. Portal
availability and acknowledgement do not depend on email. The notice records its intended
audience, and the acknowledgement records the individual account's response.

## Ticket email

An administrator with access to every region can enable **Ticket email** after the deployment
configures incoming mail through a signed SendGrid webhook or scheduled polling of a
dedicated POP3 mailbox. The channel starts off. An administrator chooses the category for
new tickets. It must be an active, unrestricted client category with no ticket form. Privacy
categories are excluded, including descendants of a privacy or restricted group.

A new plain-text email to the ticket mailbox can open a ticket. The sender must match exactly
one active contact at an active client organization and pass sender verification. A contact
with one eligible site opens work for that site. A contact with no sites opens work for the
organization. When several sites are recorded, the desk holds the message for review.
Replies are matched to a previously sent staff reply. They follow the same ticket and site
access checks, reopen eligible tickets like a portal reply and never reopen a closed ticket.
A contact's email address grants no portal access. All eligible polled messages wait in
**Held email** for an independent verification of the sender and message before release.
The mail server controls retention in the POP3 mailbox.

Staff replies visible to the client can be emailed to the ticket's recorded contact. The email
has the ticket number, a fixed event description, the laboratory name, a sign-in link and a
reply address. The laboratory may allow the staff reply's plain text in selected eligible
categories. Patient-marked answers and person-level links disallow copying the text. Files,
form answers and link values stay in the application. When the same address is eligible for a
portal notice about the reply, one contact delivery can cover it. The portal notice waits
while delivery is pending and can still go out if the contact delivery is dropped or fails
and the portal account still has access.

**Held email** is available to supervisors who can view patient information and have access
to every region. They can release a message held for sender verification only after checking
the sender and message independently through a trusted contact method already on record.
The original contact, ticket or intake category, and site must still be eligible. All retained
files must be available and pass inspection again. The files added to the ticket enter its scan
queue when scanning is enabled. A supervisor can still dismiss a message with files awaiting
scan or quarantined. Other holds can only be dismissed. Both decisions require a reason and
leave a record. See [Ticket email setup and recovery](operations.md#ticket-email).

## Notifications

When email is configured, client recipients with access can receive a notice after a staff
reply or a change to Waiting on client or Resolved. Eligible portal approvers can receive
a notice when a client decision is requested and reminders if configured. Portal readers can
receive an update when the overall approval changes. Assignment and client replies can notify the
assignee, and a passed service target notifies the people responsible (see Service clocks).
Notices use the ticket number, a fixed event description, the laboratory's name and a sign-in
link. Standard notices carry only those details. The optional ticket email policy governs
the separate delivery to a ticket's contact. Staff may disable their own notices. Supervisors are also told when a trend rule reaches a trend, with the trend's number only
(Trends, above), and a CAPA's owner when a new nonconformance may be a recurrence of its problem,
with the two records' numbers only (Recurrence watch, above). The demonstration disables email.

When a ticket closes as a duplicate, the account that originally raised it can receive a
notice if it is still eligible to read the closed ticket. Staff receive it according to
their **Email notices** setting. The message links to the closed ticket after sign-in.
That page shows which ticket continues when the reader has access. If the creator also
follows the closed ticket, the duplicate notice takes the place of the follow notice for
the closure.

The staff **Email notices** setting covers follow and mention notices. A change that would
send both a follow notice and a regular assignee notice sends one email to that recipient.
Before delivery, the application checks the recipient's current ticket access and email
preference. Unfollowing cancels pending follow notices, even if the staff member follows the
ticket again before delivery.

The account holder also gets an email notice about a change to how their account signs in: when a
superuser marks their password as compromised or removes a sign-in factor in the admin console.
The person's own two-factor pages also send a notice when they add or remove an app or key,
rename a key, or replace their recovery codes. When adding or removing a factor also creates
or removes recovery codes, the same notice says so. The notice names
the laboratory, the account's username, what changed and when (in UTC), and says "an
administrator" where a superuser made the change. It tells the person to contact the laboratory's
security contact on the original performing laboratory's profile if they did not make or expect
the change. The notice uses the name, email address and phone number recorded when it is sent, or
says "your laboratory's administrator" when no security contact is recorded. After a compromised
mark it also says what to do next: sign in with the second factor and choose a new password, or
use Forgot your password? (or an emailed sign-in code, where offered)
without one, or that a new password has been chosen since. It carries no code, secret, network
address, browser, key name or ticket content, and its only link is the site's address. These notices are
sent whatever the person chose under Email notices, and are not sent to an inactive account or one
without an email address when the notice is sent. A password changed by the person or set by a
superuser, and a change of email address, send no notice.

Each notice is recorded with the change that raised it and sent once that change is saved. A
notice the mail server does not accept is retried by the scheduled jobs, after 5, 15 and 30
minutes and then 1, 2, 4 and 8 hours, and marked failed after the eighth attempt. Before every
attempt the application checks again that the recipient may still read the ticket and that the
event still applies: a reply not withdrawn, the ticket still waiting on the client or still
resolved, the person still the assignee or still responsible for a passed target. It holds what
that check read until the notice is sent, so a change made meanwhile waits for it; a notice whose
ticket or recipient is being changed at that moment is tried again a minute later. A notice about
sign-in factors is checked against the account instead: it still exists, is active and has an
email address. When email is off, emails queued at the time are recorded as not sent and are
never sent later.

### Scheduled jobs

One command, `manage.py run_scheduled_jobs`, run by the deployment's scheduler every few minutes,
retries notices, sends service target notices, evaluates timed ticket rules, closes resolved
tickets after the configured period, and prepares approval and [Due
reminders](#dated-work-and-reminders). It creates dated [checklist runs](#recurring-checklists)
before checking Due reminders. It opens tickets and checks missed windows for [standing
pickups](#standing-pickups). It queues email for [client notices](#client-notices)
that come into effect after posting. It counts the nonconformance module's trend rules and
removes typing kept across a sign-out after 24 hours. It sends and retries [outbound
webhooks](#outbound-webhooks) for connected systems. It also checks stored signatures,
including those in disabled modules and historical audit and access reviews. Without a
scheduler, notices triggered by changes are attempted once after each change, and trend rules
are counted only when a supervisor saves them. Webhooks wait for the scheduler. The Scheduled
jobs page shows administrators
when each job last ran, warns when no run happened in the last 30 minutes, and lists notices
that failed or wait to be retried. Future-dated client notices become visible in the portal
on their start date, even when the scheduler is unavailable. A notice about sign-in factors
appears as Account notice, with the account kept private. Changes the jobs make are recorded
under a "Scheduled jobs" account that cannot sign in. Timed rule actions use the separate
"Automation rules" account. With regional access on, only administrators with **Every region**
see organization-wide totals for ticket jobs. The demonstration has no scheduler.

### Checking audit records

The scheduler checks earlier seals, then adds change events, sensitive access records, sign-in
events and sign-offs in linked batches. An administrator with access to every region can see
the last scheduled result and the number still waiting in Security settings. An operator can
check the chain on demand and retain a signed checkpoint outside the database. The checkpoint
covers records through the selected seal. The operator controls its storage and signing key.

## Dated work and reminders

**Due** shows work with dates that staff can open in the modules the laboratory uses. **My work**
shows your own assignments and work you are eligible to do. Team leads can choose the active teams
they lead, and supervisors can choose any active team or **Oversight**. Each view keeps the
source module's access rules, including ticket scope and capabilities. Some work has no team, such
as scheduled access reviews, and appears in personal or oversight views for eligible staff.

| Work | Dates shown |
| --- | --- |
| Ticket approvals and tasks | Waiting decisions with a target and open tasks with a due date. Approvals use their exact target time and tasks use the performing laboratory's day. |
| Nonconformance and CAPA | Open corrective actions, planned or open CAPA actions, pending extension decisions for eligible supervisors, and dates from which CAPA effectiveness checks can be recorded. |
| Service risks | Only the current review date, in the owner's My work, team views for that owner and supervisors' Oversight. Retired risks leave Due. |
| Proficiency testing | The event's due date appears for the assigned signer at the current step and for supervisors when the evaluation is ready. |
| Quality indicators | Earliest completed period awaiting review for each indicator, due on the last day of the following month. Eligible staff see their own or their selected team's assignments and all outstanding reviews in Oversight. |
| Internal audits | Planned audit starts and open finding response deadlines. A planned audit becomes overdue after its planned end. |
| External assessments | Open finding deadlines in the owner's My work, eligible team views and supervisors' Oversight, while Internal audits is on. |
| Management reviews | Open action deadlines in the owner's My work and in team views and Oversight for supervisors and administrators with access to every region. |
| Equipment | Calibration and maintenance due dates for current equipment. Each date appears in the custodian's My work and in eligible team views for the custodian's active teams. Supervisors and administrators with access to every region can see all current equipment dates in Oversight. |
| Controlled documents | Document reviews in the module's due or overdue window and requests to read effective versions. Reading uses the day asked. |
| Training and Lab eVal | Training expiry or repeat dates, current competency assessment repeat dates for active staff, and periodic reviews of active software. |
| Personnel credentials | Last valid day for open credentials with end dates for active staff. My work includes your credentials and those of staff you directly supervise. Team views follow authorized records of members of the selected team. Administrators see all dated open credentials for active staff in Oversight. |
| Staff declarations | Next signing dates on active assignments for active staff, including the first deadline. My work includes your assignments and those of your direct reports. Team views follow authorized assignments for team members. Oversight shows direct reports to supervisors and all active assignments to administrators. Review work stays in Staff declarations. |
| Checklist runs | Due dates for open runs. My work includes runs assigned to you or your active teams. Team views include authorized runs assigned to the team or its members. Supervisors and administrators with access to every region can use Oversight for all open runs. |
| Onboarding steps | Due dates for pending steps on open client checklists. My work includes your assignments and team views show eligible assignments for team members. Supervisors with a client management role see pending steps in Oversight for organizations they can open. |
| Audit and access reviews | Activity reviews with an interval and a prior signature, and scheduled reviews of staff or all portal accounts for eligible reviewers. |
| Privacy requests | Deadlines on requests that still await notification and that the reader can access with the patient-information capability. |
| Certificates, licences and accreditations | Expired or ending within 90 days. Owners see their entries. Team views follow the owner. Administrators and supervisor Oversight see all entries. |

Use **Work type** or choose **Overdue only** under **Timing** to narrow the list. Work starts
with overdue items, then other dated work, earliest first in each group. A start or reading request date can appear
without an overdue state. Open a row to reach the source record or list.

Administrators with access to every region can open **Reminders** from **Due**. Reminders start
off. The laboratory sets how many days ahead to send the first reminder (0 to 365) and how often
to repeat while overdue (1 to 365 days). Enter both intervals or leave both blank. Each change
takes a reason and is recorded. The scheduled job uses the personal list to remind staff who
accept email notices and have an address. It records one overdue notice per item and deadline for
an eligible supervisor with access when the work type allows escalation. Onboarding step
and staff declaration reminders go only to the assigned person. The email gives the laboratory name and a sign-in link
to **Due**. Delivery checks current access and whether the reminder still applies. Ticket
approvals keep their own reminder schedule.

## Passkeys and security keys

Staff and client portal accounts can add and manage their own passkeys and security keys in
**Two-factor authentication**. Use a key as a second factor after a password, emailed code or
staff single sign-on when the deployment requires the local check. A key enrolled with
**Passwordless** can also sign you in on its own. The browser asks the device or key to verify
you in that flow. Add, rename and remove actions can ask for recent reauthentication. Shared
demonstration accounts cannot change their sign-in factors.

The first app or key creates a set of recovery codes when the account has none. The person can
save the codes and use each one once as a second factor. Adding another factor keeps existing
codes. Removing the last app or key on the person's own settings page also removes the codes.
Superusers can remove one lost factor in the admin console. The account's recovery-code record
can be removed there as a separate action. Each change is recorded in account audit history.
[Operator workflow](workflows.md#set-up-and-use-a-key)

## Staff single sign-on

A laboratory can offer staff sign-in through one OpenID Connect provider. A superuser links an
existing active staff account with a laboratory role to the provider's exact issuer and the
person's exact subject for this deployment. Account creation, roles and other access stay in
OpenBGA Lab Ops. Client portal, machine and shared demonstration accounts use their existing
access paths. Local sign-in remains available to staff, including the first administrator.

By default a provider sign-in still follows the account's local second-factor rules. A deployment
can trust the provider to satisfy the sign-in second factor for that session. Sensitive actions
and signatures use their own local checks. Where a local password was marked as compromised,
the person must still replace it before going on to their work.

Adding or removing a link requires a reason and an administrator's confirmation. Removing a link
ends that account's sessions started through the provider and prevents future sign-in using the
removed link. Local sessions can continue. The account's audit history records the link change,
and sign-in history shows the sign-in method or why a session ended. Neither history shows the
subject or provider credentials. [Set up staff single sign-on](operations.md#staff-single-sign-on)

## Security settings and contacts

Each performing laboratory's profile records its security and privacy contacts, with a name or
office, title, email address and phone number. Every staff member reads them on the profile. An
administrator records, changes or clears a contact with a reason, and the profile history keeps
the details before and after. Staff use the contacts to route reports under the laboratory's own
procedure. **Security settings** shows the original performing laboratory's security and privacy
contacts and their history. Notices about a person's sign-in factors use that security contact.

Each laboratory's director has a separate panel on its profile and the same fields and change
history as the other contacts. Controlled documents show a director beside approvals for
reference, according to the document's performing laboratory. These entries document contact
details. Account permissions are set separately.

The Security settings page, for administrators, lists what protects sign-in, sessions and patient
information in the running deployment and who sets each item: this release's code, the
application's configuration, a deployment setting, each person, the admin console or a setup page.
It shows the password rule, the failed sign-in limit, sign-in with a passkey or emailed code, whether staff
single sign-on is configured and whether it satisfies the second factor, what changing
access and security settings asks for, the session limits and what ends a session, how many active staff accounts with a role can view patient information, use emergency access or review access and audit records,
whether staff confirm it is them before the first reveal of patient information in a session,
how many active staff and portal accounts have a second factor, how many form fields hold patient
information, and the HTTPS and content security policy settings. The Electronic signatures panel
shows the active signing policy and lets an administrator edit it with a reason. Signature integrity
shows the latest full scheduled check and warns of a newer incomplete check. When region access is
on, these results require Every region. **History protection** checks the live database schema
for the expected history triggers, including those for modules switched off. **Field encryption
at rest** shows whether the deployment has configured a key. The page follows
deployment settings read from the environment and names any setting that the deployment has changed
in `config/settings.py`. Administrators set the session limits on this page, separately
for staff and for client portal accounts: after how long without activity a session is signed out
(5 to 60 minutes) and how long a session may last at most (1 to 24 hours), starting at 30 minutes
and 12 hours. Each change needs a reason and is kept in the page's history with the values before
and after. The laboratory chooses the periods; the application does not.

Administrators also choose on Security settings which accounts must have a second sign-in factor:
every staff account, staff with chosen roles (administrators do every role's work, so any role
covers them), staff who can view patient information, accounts that can open the admin console,
and client portal accounts. Nothing is required until the rule is first saved, with a reason, and
each change is kept in the page's history. Whether the rule covers an account is decided when it
signs in. An account it covers without an authenticator app, passkey or security key is taken
to Set up a second sign-in factor and opens only the setup pages until it adds one. Recovery codes alone do not count as setup. The
session then goes on to the page it was opening. A staff provider sign-in satisfies the rule for
that session when the deployment trusts the provider's second factor. Sessions the rule did not
cover when they signed in are not interrupted
when it changes. A session it covered is sent to set up a factor whenever its account has none while
the rule still covers it, for example after the last app or key is removed. A
shared demonstration account cannot add one. The panel counts the active accounts the rule covers
and how many have no second factor yet.

Pages warn 2 minutes before signing out for no activity, with Stay signed in, and 5 minutes before
the longest session ends; the admin console does not warn. Opening a page, saving, searching or Stay signed in counts as
activity; reading or typing on a page does not. Signing in again returns to the page. When a limit
signs the person out, what they were typing in a ticket's reply, note or logged contact, in a new
ticket, in a reply in the portal, in a new portal ticket, in a nonconformance form (the record,
its investigation, impact, status, owner, effectiveness check, closing and reopening, its actions,
linked tickets and files, starting a CAPA and its CAPA decision), or in a CAPA form (a new CAPA, its
details, owner, status, investigation, linked nonconformances, plan actions, marking an action done,
verifying it, asking for or deciding on more time, sending or returning the plan, planning and
recording the effectiveness check, closing and reopening, and the CAPA lists), or in the decision
on a possible recurrence is kept for 24 hours,
in the database
and for that account in that browser only: it comes back in the same form the next time they sign
in there and open the page, with a notice and Discard, and also when they press Send after the
sign-out. Ticked choices and quantities come back with the text. A new ticket comes back with its
category and that category's intake guidance, the ticket form chosen with its fields, and its
organization, site and contact while they are still active; one deactivated since, or a ticket form
no longer offered, is left out and the notice says that something was not put back. A new ticket
typed in the form dialog over the ticket list opens again on its own page when they sign in again,
and so does a nonconformance or CAPA form typed in the dialog over its record. A nonconformance or
CAPA form keeps the version of the record (or, opened from a complaint, of the ticket) it was typed
against: when
the record changed since, the page says so and saving is refused with the typing kept on the form,
as for any form opened before a change, so nothing typed is saved over a later change; it comes
back even where the form is no longer offered, such as after the record was closed. Files they had chosen, fields that hold
patient information and typing in any other form are not kept. Sign out discards whatever was
kept. Signing in again after a reply was refused opens the ticket. Deactivating an account ends its sessions at once,
and a new password ends the account's other sessions. Pages shown to a signed-in person are
marked not to be stored by the browser.

A new password needs at least 15 characters, or 8 for an account the laboratory's second-factor
rule covers when the password is chosen, and is refused when it is a common password, a common
password (where it has at least four letters) or a name of the laboratory, the application or the
account with only digits, symbols, spaces or letter case changed, one character or a text of fewer
than 15 characters repeated, a run such as 123456789, or close to the account's username, names or
email address as they stand when it is checked. Nothing asks for particular kinds of
characters and passwords never expire. Each form that sets a password, on the account pages,
through an emailed reset link and in the admin console, states the rule for its account; the
`setup_lab` and `changepassword` commands and the demonstration's seed check it too. A password
chosen earlier keeps working until it is next changed. A reset link mailed to an account does not
work while the account is a shared demonstration account. Failed sign-ins are counted in the
database, so a deployment running several server processes counts them together rather than in each
process. Django's own `createsuperuser` command checks the password rule only when it asks for
the password, and lets its operator go past it; `setup_lab` always checks it.

A superuser marks an account's password as compromised from its page in the admin console, with a
reason, when someone else may know it: for example, the person typed it into a page posing as the
laboratory's. Every session of the account ends at once, and the password no longer signs the
account in on its own: a sign-in with it alone is signed out at once, with a notice saying what to
do. Staff single sign-on, an emailed sign-in code, a passwordless passkey, or a password with
the account's second factor opens only Choose a new password after any required setup. The account must
save a new password to go on. A person can also reset their password through Forgot your password?
if the deployment sends email and the account has an email address. A superuser can set a new
password from the account's password page. A deactivated account
that is marked cannot sign in until it is made active again, and then must choose a new password
(after setting up a second factor first where the laboratory requires one). Any new password lifts the mark, and the marked password is
refused as a new one, then and later. Superusers cannot mark their own password, a shared
demonstration account's or that of an account without a password, and a password changed after the
marking page was opened is not marked. Where the deployment sends email, the person is emailed
that their password was marked and what to do next (Notifications, above); the marking page says
whether the notice can reach the person (it is sent only if the account is active and has an email
address when it is sent), or why not (email off, or the account deactivated or without an email
address at present), and asks the superuser to tell the person too. Each
mark is kept, with who made it, when, the reason and when it was lifted, and is recorded in the
audit history without the password.

Every signed-in person, staff or client portal, opens Where you are signed in from the account menu.
It lists their own open sessions with the browser and the address each one reported when it signed
in, when it signed in and when it was last active, and marks the one they are using. They can sign
out any other session, or all of them at once; that browser goes to the sign-in page at its next
request, with a notice that it was signed out from another session. A shared demonstration account
sees only its own session there, because the others belong to other visitors. A superuser ends every
session of an account (on their own account, every one but the one they are using) from its page in
the admin console, with a reason, for example when someone leaves or loses a device; the person can
sign in again unless the account is also deactivated. Each ending is kept in the audit history with
the sessions ended, without their browsers or addresses.

Every signed-in person, staff or client portal, also opens Sign-in history from the account menu,
or from Where you are signed in. It lists their own entries of the last 90 days, at most the 100
most recent, newest first. Sign-ins show the method used, including a passwordless passkey or
a key used as the second factor. Sign-outs show why the session ended. The history also shows
failed attempts when the account could be identified, attempts refused by the failed sign-in
limit before a password, code or key was checked, and sign-ins refused when an account is
deactivated, a key is removed before sign-in finishes, or a marked password is used on its own.
The list also includes failed reauthentication and signing refusals.
Each entry shows the browser and the address the request
reported; a sign-out shows those its session reported at sign-in. A warning above the list counts
the failures and refusals shown. A wrong password, or one the failed sign-in limit refused, is kept
only when the username or email address given names exactly one account; one that names no
account, or several, stays only in the sign-in log. A refused sign-in is kept for the account whose
password, emailed code or passkey was accepted, or whose staff sign-on identity was verified.
An unsuccessful passwordless passkey attempt does not identify an account. Refusals by the
limit are kept at most once a minute for the same step and address. No entry holds a password,
a code, key details, or the username or email address as typed. A shared demonstration account sees its entries, with
the browser and address only for the session it is using. The application keeps these entries
permanently and protects them against changes. Staff with the capability to review access and
audit records can read an account's full history in the Audit review workspace (below).
The history starts at the upgrade that added it.

Before a change to access or security settings, the application asks the person making it to
confirm it is them. They give their password if they have one and, where enrolled, confirm a
second factor with an available code or a fresh key check. An account without a password confirms
with a code or a key. In the admin console it asks a superuser who adds an account or saves
an account's page, its password page, Mark as compromised or Deactivate, removes an authenticator, or adds or
saves a role; on Security settings it asks an administrator who saves the session limits, the
second-factor rule or the confirmation before revealing patient information. Once they have confirmed, they are not asked again in that browser for 5
minutes. A password change, a new factor, removal of the factor used, or a new sign-in can make
the application ask again. Signing in does not count. Each method given on a page of its own
counts for five minutes from when it was given. Without the confirmation nothing is saved and no change is
recorded, and what else they typed, new passwords aside, stays on the form. A password, code or
key that is checked and rejected is kept in their Sign-in history and counts toward the failed sign-in limit; what they type is never stored or
logged. An account with neither a password nor an authenticator cannot make these changes. Ending an
account's sessions does not ask, so it stays quick when a device is lost, and neither do the
changes to laboratory profiles, contacts, logos, certificates, optional modules, the retention
statement or announcements.
A person's own Change password asks for the current password instead, and their own two-factor
pages ask with their own confirmation. It counts here once the password and an available second
factor have each been confirmed, where required.

Administrators can also ask staff to confirm it is them before the first reveal of patient
information in a session. It is off until an administrator turns it on, on Security settings, with
a reason, and each change is kept in the page's history. When it is on, the first Reveal of a
patient-marked answer or Reveal key of a person-level link in a browser session takes the person
to Confirm it is you. The same password and second-factor confirmation applies. Nothing is read,
revealed or recorded about the protected value before confirmation. Staff then return to the page and choose
Reveal or Reveal key again. The same policy covers an export with **Include patient information**
selected. After confirming, select the option and choose the export format again.
Later reveals are not asked for the rest of that sign-in: Sign out, a new sign-in (even of the same
account in the same browser), a session limit,
a new password set for the account or a deactivation. A confirmation given in that session in the
last 5 minutes for another change counts; the sign-in does not. Failed confirmations are kept in
Sign-in history and count toward the failed sign-in limit, and an account with neither a password
nor an authenticator cannot reveal while it is on. Staff without the patient-information grant who
send a reveal are asked first too, then refused, so the answer says nothing about the value, unless
they have emergency access in force on that ticket. The same confirmation applies to reveals under
emergency access. It is
not asked before a search by a person-level key, or for what a client portal account sees, which is
shown without a reveal. Each reveal is recorded whether or not it is asked. No rule the
application follows requires this confirmation; it is the laboratory's choice.

Sensitive reads leave an access record. Each time a staff or client portal account opens a
ticket's page (also when it is drawn again after a refused reply, note or contact), its audit
history, its Who opened it page, its Form details page or one of its complaint forms (which show
the complaint's rationale and findings), downloads one of its files, is shown one of its
patient-marked answers (staff by revealing it, which also records a change event; a client portal
account on its own ticket's page, where such answers are shown without a reveal) or its
person-level key (a staff reveal, which also records a change event), is shown its entries on a
client organization's timeline (once per ticket for each page drawn) or opens a new ticket with
Request again from it, the application records the account, the time by the database's clock, the
capacity it read in (laboratory staff or client portal), the ticket, the file, answer or link, and
the server's ID for the request, and, when a staff account read a restricted ticket it opened with
emergency access, that use (Emergency access, below). A record never holds what was shown: no subject, text, answer,
file name, key or content. A read that is refused records nothing, nor does a HEAD request or a
page replaced before it was sent (a session signed out in another tab while it was drawn); a page
whose record cannot be written is not shown. Records are kept apart from the change history, so a
ticket's audit history still lists only its changes. The database protects access records
against changes and deletion. Supervisors read a ticket's records, newest first, on its
Who opened it page, from the ticket's More menu. Rows shown in a list or a search, the search text
and the action pages that show only a ticket's number are not recorded. A download of a
nonconformance's file is recorded on that record instead (Nonconformance and corrective action,
above). Each change event recorded
from this release on also keeps the ID of the request that made it, which the server's access log
line and the X-Request-ID response header carry; events of scheduled jobs and commands have none.

The Audit review workspace brings together activity from across the laboratory. Staff
with a laboratory role who hold the capability "Can review access and audit records", which a
superuser grants to a person or to a role group and no role has otherwise, open it from the
staff menu's Oversight section. The activity lists show the newest records first, 50 rows a page.
Changes and Access records follow the reviewer's current ticket and client scope when either team
or region access is on. Sign-ins covers every account. [Assistants](#assistant-access) shows
assistant activity. [Inbound API](#inbound-api) shows calls from connected systems. A call with
targets appears only while the reviewer can read every target. Workspace use shows review
activity and applies scope to the records named in each use.

Filter by date in the deployment time zone and by the kind of activity. Inbound API filters by
system and scope where the other lists use a person and an action or event. All except Workspace
use support a client organization and an outside-hours filter. Changes, Access records,
Assistants and Inbound API also accept a ticket number. On Changes, a ticket filter includes
related records such as entries, files, service clocks and approval reminders. An organization
filter includes its own record, related records such as contacts and sites, and its tickets.

Every page, and the export, rechecks current access and uses the first page's cutoff. A
row still being saved at that moment (or a change saved by a server whose clock runs behind) can
appear on a later page. Organization filters use current account and ticket membership.
The outside-hours filter uses an active calendar's current weekly hours and holidays in its
own time zone. Set both dates and choose a period of at most 366 days.
Sign-ins can group failed and refused attempts. The Access records list distinguishes patient
information shown from information sent to assistants.

Export CSV gives every matching row up to 10,000 rows. Narrow larger results before exporting.
The export treats cells that could run as formulas as text. Changes identifies the actor, record,
action and time without revealing changed values or reasons. Inbound API identifies the system
and lists target record numbers.

When team and region limits are both off, reviewers can see activity for restricted categories
beyond their ordinary ticket access.
Privacy tickets and Inbound API calls still require ordinary access to the tickets involved.
Opening a ticket always requires ticket access. Sign-ins omits the browser and address of a
shared demonstration account. Viewing or exporting a list leaves the underlying records
unchanged. Each page shown and each export is recorded with the account, the
time, the list, the accepted filters (ids, codes and dates, never text as typed), the rows matched
and the request ID, before the page or file is sent; these records are append-only too.

The workspace's People tab summarizes activity by account over at most 366 days (30 by default).
It counts sign-ins, failed or refused attempts, tickets opened, files downloaded and changes.
It counts patient information shown and patient information sent to assistants separately.
The first active business calendar by name is the default for counting activity outside hours.
Reviewers can choose another calendar or turn off that comparison.

Filter by person, an organization's current portal accounts or activity outside business hours.
Sort by person or count and export the results. For an existing account, a nonzero activity
count opens the matching list. The outside-hours total narrows People to that person's
activity outside hours. Later pages and exports reuse the first page's cutoffs, subject to
current access, membership and calendar hours. Pending writes and clock differences can
affect later counts. Workspace use records each page shown and each export.

The workspace's Reviews tab keeps the laboratory's record that its activity records were reviewed
([45 CFR §164.308(a)(1)(ii)(D)](https://www.ecfr.gov/current/title-45/section-164.308), information
system activity review, and §164.316(b), a written record of it, both read 2026-11-25). A holder of
the capability records a review for a period of at most 366 days that ends today or earlier: the
workspace lists examined (including People) or other records examined,
the outcome (nothing that needs follow-up, or findings that need follow-up, which must then be
described), the findings and the follow-up. They sign it in the same step using the laboratory's
signing policy. A refusal keeps the review entries for another attempt and clears the signing
credentials.
The review gets a number (AR-000001) and keeps the signer's name, username and roles as they stood,
the meaning Reviewed, the time by the application's clock and a SHA-256 checksum of exactly what was
signed. The database refuses to change or delete a review. Its page shows everything, opens each
list examined on the period as the list stands now, and takes the checksum again to say whether the
review as stored still matches it. A correction, or what the follow-up came to, is added as a note
with its author and time, outside what was signed, and cannot be changed or deleted either. The tab
lists the reviews newest first, 50 a page, with a CSV export, and shows where reviews stand: the
review interval in days the laboratory sets (none ships, and each change keeps a reason), the next
review due that many days after the last one was signed (overdue, due today or in how many days),
the last day reviewed, and the runs of days between reviewed periods that no review covers. Its
pages, each review shown and each export are recorded as Workspace use, and signing, notes and
interval changes are change events. The application keeps every review; how long to keep them is
the laboratory's (§164.316(b)(2)(i) names six years from creation or from when the record was last
in effect, whichever is later). A scheduled review appears in [Due](#dated-work-and-reminders)
after the first review is signed. A review has no second approver, and counts are not stored with
it. New reviews link to the shared sign-off. Historical reviews keep their original signature
and checksum.

Access review, also under Oversight and for the same holders, shows who can do what. Its Accounts
tab lists every account, staff, client portal and the scheduled jobs' own, with its kind and
status, admin console access, roles, capabilities (given to the account or through a role or
group; a capability given directly shows its last day, or is marked ended once that day has
passed), teams, portal access (with its last day, or what the account sees once it has passed), whether it has a second factor and whether the laboratory's rule
requires one, and its last sign-in. For each role, capability and admin console access it names
who gave it and when, read from the change history, or says "Not in the change history" when no
recorded change gave it; a deactivated account names who deactivated it. It filters by kind,
status, role, capability, person, team, organization, admin console access and second factor,
sorts by person or last sign-in, and exports as a spreadsheet file. The Unused accounts tab lists
the active accounts with no sign-in for the period the laboratory sets (1 to 366 days, changed with
a reason; none ships, so nothing is listed until a reviewer sets one), longest unused first, with an
export. Both tabs show the accounts as they stand when each page is drawn and change nothing; each
page and export is recorded as Workspace use.

The Reviews tab of Access review keeps the laboratory's signed access reviews
([45 CFR §164.308(a)(3)(ii)(B)](https://www.ecfr.gov/current/title-45/section-164.308), workforce
clearance, and §164.308(a)(4)(ii)(C), access establishment and modification, both addressable,
read 2026-11-26). A holder of the capability chooses the staff accounts or the client portal accounts, of
every organization or of one. The form lists every active account in that choice with each grant it
holds now: admin console access, superuser status, each role or other group it belongs to (with the
capability the group gives, if any), each capability given to it directly whose last day has not
passed, with that day, and for a portal account the portal account itself with what of its
organization it may see and the last day of that access. The scheduled jobs' account and
staff accounts that hold no role, group, capability or admin console access are left out. One review
covers at most 500 accounts and 900 grants. The reviewer decides Keep or Remove for every grant, with
no default, may add findings and follow-up, and signs in the same step using the laboratory's
signing policy. New reviews use the shared sign-off. Earlier reviews keep their original signature
and checksum. If an
account or its grants changed after the form was opened, a last day included, or a last day passed
in the meantime, signing is refused and the form is drawn
again as they stand, keeping the decisions on grants that did not change and marking the others "New
or changed". The review gets a number (AC-000001) and keeps every grant with its decision, the
signer's name, username and roles as they stood, the meaning Reviewed, the time and a SHA-256
checksum of what was signed; the database refuses to change or delete it. The review records
decisions and removes nothing: a superuser removes a role, capability or admin console access, or
deactivates a portal account, on the account's page in the admin console. The review's page shows,
for each grant decided for removal, whether the account still holds it, read as the accounts stand
when the page is drawn and not part of what was signed, and checks the checksum against the review
as stored. The list and each review's decisions export as spreadsheet files. Each page, export and
drawing of the form is recorded as Workspace use, and each signing is a change event.

Reviewers with access to every region can set separate schedules for staff accounts and for portal
accounts across all organizations. Both schedules start off. Set a first review date if the
group has never had a full review, and a repeat interval from 1 to 366 days. Once a full review
exists, the next date is the latest full review's signing day in the deployment time zone plus
the interval. Reviews of a single organization leave the portal schedule as it stands. Clearing
the interval stops scheduling that group. Each change takes a reason and is recorded. Scheduled
reviews appear in [Due](#dated-work-and-reminders) for eligible reviewers. Staff reviews can
appear for region-limited reviewers, while due dates for all portal accounts require access to
every region. Access review signatures have no notes or second approver.

A capability given directly to an account and a portal account's access may each have a last day,
set by a superuser on the account's page in the admin console and by client services, account
managers and admins on the portal account's Set access page. A newly chosen day must be today or
later and within the next 100 years; a day left as the page showed it keeps the end as saved, even
after a change of the laboratory's time zone. The grant gives nothing from the start of the next
day in the laboratory's time zone, and every check of the grant compares the end with the
database's clock. An ended grant stays on the
account, giving nothing, until someone removes it or sets a later day; setting or moving an end is
recorded in the account's or the access's change event. A capability given through a role or group
has no end date, and neither do roles, admin console access or team memberships. Administrators
can set a last day on region grants, which the access report and signed reviews also record.
Nothing reminds
anyone before an end, and nothing removes an ended grant.

A superuser deactivates an account with Deactivate on its page in the admin console. The page shows
what the account holds now, worded as Access review words it (its kind and organization, admin
console access, roles, capabilities with how each is held, teams and portal access), how many
sessions are open and how many open tickets are assigned to it, and asks for a reason; a page opened
before a change of what the account holds is refused and drawn again with the current list. Every
save that deactivates an account, there or by clearing Active on the account's page, records what
the account held just before, who saved, when, the reason (given only on Deactivate) and how many
tickets went back to their team queues. The account's page shows the latest record, and the database
refuses to change or delete one. Deactivating takes nothing off the account: its roles,
capabilities, team memberships and portal access give nothing until it is made active again, which
gives back each of them whose last day has not passed. An account deactivated before this release, or by a path that does not save
the account, has no record.

The [safeguards reference](safeguards.md) states,
for each safeguard the roadmap cites, what the application does today and what stays with the
laboratory and its host.

### Emergency access

Staff sometimes need, urgently and when nobody who can is available, the patient information on a
ticket that is hidden from them, or a restricted ticket in their access scope. Emergency access lets
staff the laboratory names reveal the patient information on one ticket, or open one restricted
ticket, for a short time, with a reason, and keeps each use for a review by someone else. The
emergency access procedure (45 CFR §164.312(a)(2)(ii), required) is the laboratory's; this gives it
a recorded means in the application.

A superuser gives the capability "Can use emergency access" to a person or to a role group in the
admin console, as for the other capabilities; given to the person, it can have a last day. Nobody
holds it until then, so emergency access is off. It works for an active staff account with a
laboratory role; a client portal account never has it. Security settings shows how many active staff
accounts hold it. Each use is for one ticket and gives one of two things: the patient information on
the ticket, to a person who does not hold "Can view patient information", or opening the restricted
ticket, to a person who cannot otherwise open it, whether or not they hold "Can view patient
information". For either, the person chooses a reason (reporting a critical or urgent result, an
urgent request from someone treating the patient, an urgent problem identifying a sample or a
patient, or another emergency), says in their own words what the emergency is, without patient
information, and confirms it is them (their password, and a code where they have an authenticator
app, unless they confirmed in that browser in the last 5 minutes). Whether the person may use
emergency access on that ticket is decided before they confirm it is them, so a refused request
checks no password. A use lasts 60 minutes from its start, by the database's clock, fixed in this
release, and a banner on the ticket says until when. A ticket must remain within the account's
team and location scope. Privacy tickets require ordinary access and Can view patient information.
Removing the capability or the role, or deactivating the account, stops what a use gives at once.
Restoring access before the use ends lets the account continue. Starting the same kind of use
again on the same ticket leaves the existing use in force.

On a ticket the person may open that holds a person-level link or a patient-marked answer with a
value (a cleared answer has none) hidden from them, the ticket's page shows Patient information
hidden with **Use emergency access**; emergency access to the patient information starts only on
such a ticket. During the use they can reveal that ticket's patient-marked answers and person-level
key, one at a time. In the ticket's Links, the current person-level link then shows its masked label
and Reveal key, without its link page or actions; a removed one still shows only that a patient was
linked. Each reveal is recorded as any reveal is, with an access record on Who opened it and a
change event that also names the use; where the laboratory asks for it, the first reveal in a
session asks the person to confirm it is them. It gives nothing else: no other ticket, no Find by
patient key, no person-level link page, no entering or correcting patient information and no adding,
changing or removing a person-level link.

To open a restricted ticket, the person types its number in Find. If the ticket is within their
location and team scope, and they can use emergency access but cannot open the ticket, Find shows
its number and offers **Use emergency access**. An out-of-scope number gives no match. Privacy
tickets are ineligible. The page that follows shows only the ticket's number and its team. If the
person can already open the ticket, the page says so. During the use, its number in Find opens it, and the
person reads it as its team's members do: its details, conversation, form details and links, and its
files, which download. They change nothing: the page offers no Take it, Assign, Status, More menu,
Add entry or entry form, no Edit form details, no link actions or links to link pages and no
complaint actions, and every request that would change the ticket answers Not found to them. Its
audit history and Who opened it stay with supervisors. Its patient information stays hidden unless
the person holds "Can view patient information"; from the opened ticket they can start emergency
access to its patient information as well, a separate use with its own reason, notices and review.
The ticket stays out of the person's lists, search results, counts, client organization timelines
and notices. Each access record of what they read on it that way (opening the ticket, downloading a
file, being shown a patient-marked answer or the person-level key) names the use, and Who opened it
and the Audit review workspace show the use's number, such as EA-000012, with the record's capacity.
A person who joins the ticket's team meanwhile reads it the usual way, and their records
then name no use.

Starting a use records, in one step, the use (the person's name, username and roles as they stood,
the ticket, what it gives, the reason, the explanation, the start and the end), a change event with
what it gives, the reason and the times but not the explanation, and an email notice to every active
supervisor (the supervisor or admin role) and every staff member with a laboratory role who holds
"Can review access and audit records", except the person who started the use. Recipients need
an email address. When either access setting is on, recipients must be able to read the ticket
through their ordinary access. The notice gives
the ticket number, a fixed sentence (that a member of staff used emergency access to the patient
information on the ticket, or to open the restricted ticket), the laboratory's name and a sign-in
link: to the use's page for a reviewer, to the ticket's Who opened it page for other supervisors. It
never holds the person's name, reason or explanation, and it is sent whatever each recipient chose
for their own email notices. With email off, as on the public demonstration, it is recorded as not
sent.

Holders of "Can review access and audit records" find uses within their review scope on the
Emergency access tab of Access review, newest first, 50 a page, by status (In force, Waiting for review or Reviewed), with
what each gave under its ticket and how many wait for review. A use's page shows who used it, the
ticket, what it gave, the reason and explanation, the start and end, and what was revealed under it,
read from the change history and named by the field's label or the link's record type, never by the
value; for a use that opened a restricted ticket, it shows instead what the person opened under it,
read from the access records that name the use and named as on Who opened it, never by what was
shown. Once the use has ended, someone other than the person who used it records its review: an
outcome (Appropriate, or Not appropriate: follow-up needed) and a note of what they checked and
found, with their name, username and roles and the time. Each use has one review; of two sent at the
same moment, the second is refused. The database refuses to change or delete a use or a review, a
review by the person who used it and a review of a use still in force. Each page of the tab and each
use's page shown is recorded as Workspace use, and starting and reviewing are change events. The
application does nothing further with the outcome, sends no reminder about uses waiting for review
and sets no time to review them.

Emergency access gives no way to change a ticket, is not available to client portal accounts and
gives no access while the application is unavailable. The second-factor rule's choice of staff who can view
patient information does not cover holders of "Can use emergency access" who lack that permission;
an administrator who wants them covered chooses their role or every staff account. Who is eligible,
when to use emergency access, how to follow up a use found not appropriate and how staff obtain
information while the application is unavailable stay with the laboratory.

## Field encryption at rest

When the deployment activates field encryption, Lab Ops encrypts stored authenticator secrets,
pending authenticator setup secrets and recovery-code data. It also encrypts person-level link
keys and every saved answer and correction note on a filled ticket form, including prior
versions and answers in unmarked fields. Encrypting those answers also protects them if a
field is later marked as patient information.

Staff use the same permissions and confirmation before revealing protected values. Staff with
access can still use **Find by patient key** with the complete key. Attachments, ticket subjects,
conversation text and other free-text records rely on the deployment's storage and backup
protections. [Activation, rotation and recovery](operations.md#activate-field-encryption-at-rest)

## Record keeping and laboratory policy

The laboratory sets its own targets, retention policy and procedures. The software records
actions and changes with an actor and time. Ticket history, recorded answers, complaints and
uploaded files can contain sensitive information. The demonstration uses synthetic records.

Staff can read the laboratory's retention statement and its recent changes in **Record
retention**. Administrators can open a review list for tickets, files, quality records,
privacy records, or audit and access records. Each list follows the current access rules of
its records. An administrator with access to every region can set or clear the review period
for each class. All periods start unset. The current period applies to records already in
that class as well as new records. A record is past its period starting the day after its
period end in the deployment time zone.

An administrator can place a hold on an individual record in their scope, including one that
has yet to reach its period end or has no end date. A hold can be released with a reason.
Period changes, hold placements and releases keep the actor, time and reason in permanent
history. Records stay in the application when a period ends or a hold is released.
[Review records and holds](workflows.md#review-record-retention)

These US references explain design decisions in this release, checked November 18, 2026.
Complaint records provide space to document a reported problem and a decision on investigation.
[42 CFR §493.1233, General Laboratory Systems](https://www.govinfo.gov/content/pkg/CFR-2024-title42-vol5/pdf/CFR-2024-title42-vol5-part493-subpartK.pdf)

The nonconformance record provides space for the elements that US laboratory rules and
laboratory standards describe for corrective action: what was done, an evaluation of results
already reported, telling the client, the cause, the actions and a review of their
effectiveness. It does not decide what a laboratory must record or when.
[42 CFR §493.1282, Corrective actions](https://www.ecfr.gov/current/title-42/part-493/section-493.1282),
[42 CFR §493.1239, General laboratory systems quality assessment](https://www.ecfr.gov/current/title-42/part-493/section-493.1239)
and [42 CFR §493.1291(k), Test report](https://www.ecfr.gov/current/title-42/part-493/section-493.1291),
read November 17, 2026. Laboratories accredited to ISO 15189 or ISO/IEC 17025 will find the
corresponding elements in their clauses on nonconforming work and corrective action. No source
names who closes a record. Closing by someone other than the owner is this product's choice.

Controlled documents record who approved which version, when and with what meaning, and keep every
version. The CLIA rules ask that the laboratory director approve procedures before they are used
([42 CFR §493.1251(d)](https://www.ecfr.gov/current/title-42/part-493/section-493.1251)), and the
surveyors' guidance says the director cannot delegate that approval and that an annual review is
not required ([CMS State Operations Manual, Appendix C](https://www.cms.gov/regulations-and-guidance/guidance/manuals/downloads/som107ap_c_lab.pdf),
D5409). ISO/IEC 17025:2017 §8.3 and ISO 15189:2022 §8.3 describe the control of documents, and,
where Part 11 applies, [21 CFR §11.50 and §11.70](https://www.ecfr.gov/current/title-21/part-11)
describe what a signed record shows and how a signature stays linked to it. These were read on the
dates the [roadmap's sources](roadmap.md#sources) give. The application lets the laboratory name the
approvers of each type of document; who must approve, and whether its records meet a rule that
applies to it, remain the laboratory's decisions. Where documents are assigned for reading, they also
record who was asked to read each version, from which day, and who acknowledged it and when; whom
to ask is the laboratory's decision.

For a US deployment that handles protected health information, assess the role of the hosting,
backup and other service providers and which business associate agreements are needed.
[HHS guidance on business associates](https://www.hhs.gov/hipaa/for-professionals/privacy/guidance/business-associates/index.html)
and the [operations guide](operations.md) cover the legal context and deployment tasks respectively.
