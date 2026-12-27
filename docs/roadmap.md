# OpenBGA Lab Ops roadmap

OpenBGA Lab Ops is a free, open-source laboratory service desk. A clinic can use the
client portal to [order supplies](#sample-pickups-and-supply-orders)
and see when the laboratory has filled part of the order. Staff can check
[who needs to approve it](#ticket-approvals-and-tasks) and what work remains.

Browse the [current features](#built), check the [Next](#next) and [Later](#later)
lists, or see [what stays in other systems](#not-planned). Laboratory feedback helps
prioritize [ideas under consideration](#exploring).
Reviewed 2026-12-26.

The [stable releases](https://github.com/openbga/lab-ops/releases) come from `main`.
After version 1.0.0, maintenance prioritizes regressions and fixes to builds and deployments.
Planned features continue on `develop`, where the public demo previews changes.

## What the planned work claims

Lab Ops can require an approval before staff resolve a ticket. In Lab eVal, laboratory
staff record and sign their decision about whether a system is fit for its intended use.
The laboratory remains responsible for accreditation, certification, compliance and validation.

For laboratories subject to HIPAA, the roadmap includes safeguards for patient information.
Laboratories are responsible for risk analysis, policies, training, agreements, hosting, backups
and physical safeguards. Hosting and deployment fall outside this roadmap.

The laboratory sets intervals, approvers, deadlines and retention periods. Legal deadlines have
no default. Each proposal or rule still awaiting its effective date is identified.

Switching a quality or privacy module off hides its pages, menu entries and links.
Lab Ops keeps its records.

## How work is taken from this list

Contributors take the first ready item in [Next](#next), then [Later](#later). An item
is ready when its dependencies are built and it has no **Skip until** line. That line
identifies what the team still needs, such as a decision, feedback, funding or access.
When only part of an item has to wait, **Leaves out** explains which part and why.
Build the rest using the defaults in [open decisions](#open-decisions).

The **Basis** line names the rule, standard or guidance behind each item. Check the text
again before building. The [sources](#sources) include the dates of the original checks.

Work is done when it runs in the public demo with synthetic data and has page help, tests and a
changelog entry. Use tests for unavailable demo dependencies such as a scheduler or mail route.
Large items can ship in useful parts. Keep the item in place with its remaining work until the
last part ships, then move it to Built in that same change.

## Built

The service desk works on its own. Administrators can turn on quality and privacy
modules as needed. The [product scope](product.md) covers permissions and settings.
The [workflow guide](workflows.md) walks staff and clients through each task.

### Client organizations and sites

When a laboratory serves several clinics, an account manager can
[set portal access](workflows.md#10-maintain-organizations-sites-and-portal-access)
so one coordinator follows requests across the group while a receptionist covers
a single site.

| Feature | What you can do |
| --- | --- |
| Client organizations | Open a client record to see its sites, contacts, ticket timeline and identifiers in other systems. For a bulk update, preview the CSV to see which records will change. If a colleague is editing an organization name, code or group or a site code, the import waits. Lab Ops checks the account owner when it saves the changes. |
| [Client notices](product.md#client-notices) | Supervisors and administrators with unrestricted region access can post a dated notice to selected organizations, sites or organization types. Portal accounts can acknowledge it. Staff can see pending responses, start a follow-up ticket and reference the notice on a nonconformance. Email can announce its availability without the notice text. |
| Countries on addresses | Performing laboratories, client organizations and sites accept a country. Client records can be filtered by country and their CSV imports accept country names and two-letter codes. Older addresses keep their blank country until corrected |
| Regions and performing laboratories | One organization can run several laboratories. Each team belongs to one laboratory. The ticket records the country, region and laboratory responsible for the work. Transfers and country corrections need a reason. Adding a region or second laboratory makes location filters and grouping available. |

### Quality reviews and credentials

| Feature | What you can do |
| --- | --- |
| [Management reviews](product.md#management-reviews) | With the module on, supervisors and administrators with access to every region can record minutes, decisions and follow-up actions. Live counts cover the period reviewed and exclude restricted tickets. Staff members see and complete their assigned actions in Due. |
| [Quality indicators](product.md#quality-indicators) | Supervisors with access to every region set monthly measures, targets, owners and review intervals. Ticket measures exclude restricted categories for every role. Staff can record external figures with notes and review decisions with a correction history. Due follows the earliest completed period still awaiting a review. |
| [Service risks](product.md#service-risks) | Supervisors assign an owner, action and review date. The owner or a supervisor records what changed and sets another date or retires the risk with a reason. Due shows only the current review. Each review stays on record and can link a preventive CAPA. |
| [Proficiency testing](product.md#proficiency-testing) | Supervisors register an external program’s event, due date, analyst and director. The analyst and director sign in order. Supervisors record the supplied score and evaluation. An unacceptable outcome opens a nonconformance. Due follows the next step. |
| [External assessments](product.md#external-assessments) | Staff can review inspection and accreditation visits separately from internal audits. Findings name an owner, response date and plan of correction. Authorized staff can open a nonconformance or CAPA and trace the link from either record. Due follows open findings. |
| Laboratory credentials | In Regions and laboratories, select a laboratory to record its certificates, licences and accreditations. Administrators can assign owners and attach evidence. Staff can review expiry dates and download current records. Due follows the owner and administrators can review all expiries. |

### Service desk and complaints

A clinic calls about a late report. Staff can [find the ticket](workflows.md#2-find-a-ticket)
by its linked order number and check what the laboratory last told the clinic. If the
caller makes a complaint, the team can resolve the immediate problem while an independent
supervisor reviews the response.
[Follow a complaint](workflows.md#6-handle-a-complaint)

| Feature | What you can do |
| --- | --- |
| Client-services desk | Staff can [log a call](workflows.md#1-log-a-ticket-from-a-phone-call) or record a request received by email, fax or in person. Clients can open tickets in the portal. Staff choose a team, assignee, status and priority, and can assign several tickets at once. Use **Find** or a saved view to locate a request. Restricted categories limit who can open a ticket. Replies and attached files can reach clients. Notes and logged contacts stay internal. A complaint requires a recorded decision and an independent supervisor's review before closing. Each form shows the same ticket revision. Removing access waits for a save already in progress. New changes require current access. |
| Reply templates | Administrators with unrestricted region access manage templates for client replies or internal notes, for all staff or one team. Staff can insert ticket-specific text into a draft and edit it before sending or saving. Edits and retirement keep attributed history |
| Ticket tags, followers and mentions | Staff use laboratory-managed tags on tickets, in filters and in saved views. A retired tag stays on tickets that carry it until removed. Staff can follow a ticket for notices of replies, status changes and assignments. An internal note can notify colleagues the author selects from staff who already have ordinary access to the ticket. |
| [Ticket record export](product.md#ticket-record-export) | Staff can print one ticket or download a ZIP with its permitted files. The record includes the conversation, timeline, current form answers, history and any verified staff approval signatures. Protected answers and person-level keys require the capability and an explicit choice. Each export identifies the operator and time and is recorded. |
| [Duplicate tickets](product.md#duplicate-tickets) | Staff review two tickets for the same organization and close one as a duplicate with a reason. Conversations and files stay on their original tickets. Staff and portal readers see reciprocal links when they can open both. The account that raised the duplicate can receive a sign-in notice. |
| Desk queue | Open a ticket from a queue and use **Previous** or **Next** to follow its order. A saved view keeps the order you chose without changing your usual sort. Returning to the queue, including after a bulk change, uses your current sort and page size unless you chose different settings. |
| [Shift handovers on open tickets](product.md#shift-handovers) | Flag an internal note with the next step. The **Shift handovers** queue follows the ticket's current team and ordinary access. Another team member can acknowledge each note. Resolution clears pending notes from the queue, with the outcome kept on each note. |
| Sample and requisition problem reasons | Administrators maintain a reason list for each of the two ticket categories. Staff can record one reason per ticket. Desk reports and the client record show monthly counts by organization, site, category and reason, excluding restricted tickets for all roles. |

### Desk reports and work queues

| Feature | What you can do |
| --- | --- |
| [Request and approval counts](product.md#request-and-approval-counts) | Use **Desk reports** to check ticket volume by form, approval outcomes and elapsed times, missed deadlines, client decisions and team tasks by month. A form can name one number field for totals by outcome. Each table has an audited CSV. Restricted tickets are excluded for all roles. |
| [Service ratings](product.md#service-ratings) | Laboratories can ask the original portal requester to rate service or skip the question once per resolution. **Desk reports** and the CSV count eligible resolutions and responses by rating for the month of resolution. Restricted and privacy tickets are excluded. |
| [Service by client](product.md#desk-reports) | Use **Desk reports** to compare monthly ticket openings, service target outcomes and complaints for each client organization. The table and its CSV include activity on older tickets and exclude restricted tickets for all roles. |
| Desk reports and list export | Supervisors and administrators see monthly ticket counts, service targets, elapsed times, complaints and corrected time worked within their current ticket scope. Team leads see the teams they lead. Restricted tickets are excluded from every report for every role. Each report table downloads as a CSV. Staff can also export the Tickets queue within their ordinary access, with its current filters and order. Every download is recorded |
| Staff navigation and ticket workspace | Staff see their queues and counts beside the ticket list on wide screens. Split view and single-key shortcuts are individual choices, both off initially. Each opening records access. A highlight alone opens nothing. Service clock sorting groups tickets by urgency. On smaller screens, queues and record sections open from a button |
| Nonconformance progress | A record shows the date it last reached each step, the first requirement for closing and links to the decisions, actions, CAPA and effectiveness check. The list gives the step number beside the status |

### Ticket routing and staff access

A laboratory can send pickup requests to the team serving the client's region. When a
different laboratory takes the work, the ticket keeps its number and history. Staff access
follows the new assignment and the laboratory's access rules.
[Set up routing](workflows.md#set-up-regions-laboratories-and-placement)

| Feature | What you can do |
| --- | --- |
| Ticket rules | Administrators can [try a rule](workflows.md#set-up-and-check-a-ticket-rule) before using it. One rule can set a team or priority and email staff on any of several triggers, including ticket creation. Rules that run only after intake can also add an internal note. Each run records the rule version. Staff can only see runs for tickets they can open. |
| Decision tables | A rule can look up a team or priority from a versioned CSV table. Imports check for overlap and show the differences before publication. Each run records the table version and the matching row |
| Performing laboratory profiles | Staff select a laboratory in **Regions and laboratories** to see its address, contact details, logo, security and privacy contacts, director, certificates and profile history. Administrators manage profiles and see certificates across laboratories. The original laboratory supplies the portal home's contact information and logo, the deployment's security and privacy contacts, and the director for controlled documents. Module switches are in **Regions and laboratories** and apply across the deployment |
| Placement at intake | Rules can match the country or region, a category or group, and a choice on the request form. The most specific matching rule with an active destination selects the team and its laboratory. The ticket keeps the rule version. Administrators can try rules, preview CSV imports and retire rules. A supervisor or current team lead must explain an exception. |
| Staff access by region and performing laboratory | With the policy enabled, a staff account reads tickets in its granted regions or at its teams' laboratories, subject to category and capability checks. Every region is a separate grant. The access report and signed reviews record grants and last days. A move outside a reader's scope ends their access |
| Staff access by team | An optional setting limits staff ticket access to their own teams. Administrators and supervisors can read across teams within their location scope. A superuser can give staff an explicit grant for unrestricted tickets across teams and set a last day on a direct grant. Lists, searches, counts, timelines and notices follow ordinary ticket access. While a decision or task is assigned, staff can open its unrestricted ticket for that work within their location scope. |
| Client organizations by region | With the policy enabled, a staff member can read a client organization through a country mapped to a region they hold on the organization or an active site, or a ticket they can read. Directory functions, imports and portal account administration use this scope |

### Sample pickups and supply orders

A clinic can use **Request a pickup** for a single collection. For a regular Tuesday
pickup, staff can set a weekly window at the site. If staff record a collection after the window ends,
the record shows both the missed window and the eventual collection.

| Feature | What you can do |
| --- | --- |
| [Ticket forms](product.md#ticket-forms) | Administrators can offer a form to named clients, organization types or both. Matching either list is enough. Forms distinguish client answers, shared details and staff notes. Staff need permission for patient fields and a reason for corrections. **Request again** copies eligible answers. The client must enter dates, times, confirmations and patient information again. |
| [Standing pickups](product.md#standing-pickups) | Staff [set a weekly pickup window](workflows.md#schedule-and-follow-standing-pickups) for a client site. The scheduled job opens one ticket per service date and alerts eligible staff to a missed window. Staff give a reason when recording or correcting an outcome. The client sees the window and outcome in the portal. |
| [Supply orders](product.md#supply-order-fulfilment) | Offer a catalog to everyone or to selected organizations. After any required approvals, staff record supplies by item. The desk and portal show how many were requested, supplied and remain. Supplying six of ten boxes leaves four due. The order shows **Partly filled** until all items are supplied. Staff review earlier supplies and check approvals after order corrections. [Record fulfilment](workflows.md#record-fulfilment-of-an-order) |
| [Low stock for client supplies](product.md#low-stock-for-client-supplies) | Team leads record counts and optional minimums by item and performing laboratory. On orders their team members can open, staff see their laboratory’s latest count, unit and date beside the item. Three boxes against a minimum of four shows **Low stock**. A second laboratory with no count sees **Not counted**. Recounting six clears the flag and keeps earlier counts. The client sees order quantities. |
| Links | Staff can link a ticket to orders, samples, reports and other records in laboratory systems. Optional person-level links stay masked. Adding, removing, showing or hiding a link changes the ticket. Most edits require the latest ticket revision, but a correction of form details checks the fields it changes. |

### Service targets and time worked

A ticket can spend a day waiting for the client and take ten minutes of staff time.
Lab Ops tracks the response deadline, the time to resolution and the minutes staff
record separately.

| Feature | What you can do |
| --- | --- |
| Service clocks | First-response and resolution targets can vary by performing laboratory, region, category and priority. Business calendars use local opening hours and holidays. The resolution clock pauses while the laboratory waits on the client. On transfer, time already counted stays on the earlier calendar and time remaining can use the destination calendar |
| Time worked on a ticket | Staff enter their own minutes and an optional work note, separately or with a reply, note or logged contact. The staff ticket shows current minutes by person, the total, elapsed time to resolution and an attributed correction history. The ticket list can filter by recorded time and show the total. An administrator with unrestricted region access can require at least one current minute at resolution for all or selected categories. The rule starts off |
| Local ticket days and display time zone | Once a second laboratory is added, ticket age, waits and automatic closing use the performing laboratory's time zone. Staff can follow their active teams' common zone or choose a display zone. Organization-wide dates and the portal use the deployment zone |

### Client portal and email

A client who replies to a resolved ticket reopens it. After the ticket closes, the
client can start a linked follow-up. Internal notes and call logs stay on the staff desk.
[Follow a ticket in the portal](workflows.md#22-follow-a-ticket-and-reply)

| Feature | What you can do |
| --- | --- |
| Client portal | Clients can open tickets for their organization or permitted sites. They can also follow tickets they raised for their current organization. If the lab closes a ticket while a client is typing, the client can copy the reply into a follow-up. The reply form matches the conversation on screen. |
| [Client instructions library](product.md#client-instructions-library) | When the laboratory enables **Controlled documents**, signed-in portal accounts at active client organizations can download the approved versions in effect of documents marked **Instruction for clients**. This type has its own approval permission. An administrator can link an instruction from a ticket form, and the download follows the document as new versions take effect. |
| Notifications | Standard email notices of replies, status changes and assignments carry no ticket content, and staff can turn off their own. The account holder always gets a notice when a superuser marks their password as compromised or removes their authenticator app, key or recovery codes. They also get a notice when they add or remove an app or key, rename a key or generate recovery codes. Each names what changed, when and the security contact from the original performing laboratory's profile, and carries no code, network address or ticket content |
| Ticket email | An optional channel sends staff replies to a ticket's recorded contact through the SMTP outbox. The message is a sign-in notice by default. The laboratory can allow plain-text replies in eligible categories. Signed SendGrid Inbound Parse mail can open a ticket or append a reply for a verified contact. Alternatively, the scheduled job can poll one dedicated POP3 mailbox over TLS. An eligible supervisor must verify the sender independently before releasing a polled message to a new or existing ticket. Activation requires deployment settings and a laboratory decision. The public demonstration has no mail route. [Ticket email setup](operations.md#ticket-email) |

### Privacy and audit records

| Feature | What you can do |
| --- | --- |
| [Record retention](workflows.md#review-record-retention) | Administrators set review periods for tickets, files, quality records, privacy records, and audit and access records. The review list shows unheld records past their period. Individual holds and releases keep a reason. Nothing is deleted. |
| [Attachment scanning](operations.md#attachment-scanning) | A local ClamAV service can check stored uploads. Files await a scan before release. Quarantined files stay unavailable and show a reason. Unchecked uploads show Not scanned when the service is off, including on the demonstration. |
| Safeguards: access control and history | Roles and explicit capabilities for patient information, for access and audit review and for emergency access, checked on the server. Change history is attributed and append-only, and change events keep the request identifier. Person-level keys are masked, and each reveal is audited. Files are inspected and given checksums. The application uses HTTPS and a content security policy, and its logs carry no ticket content. Signed-in pages are marked not to be stored by the browser. A Security settings page lists what protects sign-in, sessions and patient information and who sets it. The deployment's security and privacy contacts are on the original performing laboratory's profile. A [safeguards reference](safeguards.md) describes what the application does for each safeguard this page cites |
| Tamper-evident audit records | A scheduled job seals changes, access records, sign-in history and sign-offs in linked batches. Security settings shows the latest scheduled result. An operator can check for changes and gaps against a signed checkpoint kept outside the database |
| Encryption of sign-in secrets and patient information | A deployment key protects stored authenticator and recovery-code data, pending authenticator setup secrets, person-level link keys, and all stored ticket form answers and their correction notes. Exact person-key search uses a keyed digest. Security settings reports whether a key is configured. The [operations guide](operations.md#activate-field-encryption-at-rest) covers activation, rotation and recovery |
| Access records and [audit review](workflows.md#13-review-the-activity-records) | A supervisor can open **Who opened it** to see who read a ticket or downloaded a file. Access records identify the account, time and record without copying what the person saw. They stay separate from the change history. Authorized reviewers can investigate activity outside business hours, export records and sign their findings. They can also review unused accounts and decide which grants to keep or remove. The laboratory sets the review interval. |
| Privacy requests and identity verification | An optional Privacy records module provides six restricted staff intake categories and forms for any laboratory. Register the date received and calculate a due date from the laboratory's period. Record one extension, the decision and when the person was told. Staff record identity and authority checks against an authorized ticket or logged contact using the laboratory's methods. Corrections keep the original history |
| Disclosure log | Record what was disclosed, the date, the recipient and the purpose or request reference. An entry can apply to its ticket or to a person link on it. Staff with patient-information access can export the current entries linked to one person on tickets they can open for a period they choose. The laboratory reviews and delivers the accounting |
| Security incident and breach assessment records | Supervisors with patient-information access record discovery, containment, mitigation, related systems and records, the four assessment factors, their conclusion and notice dates. A list by discovery year helps the laboratory prepare its own reports. Incidents retain earlier revisions and may link to corrective work when that module is on |
| Safeguards: emergency access | Staff the laboratory names can, after giving a reason, reveal the patient information on one ticket, or read one restricted ticket within their location and team scope, for 60 minutes. Privacy tickets require ordinary access and Can view patient information. A banner shows while emergency access lasts. Supervisors and reviewers get email notices, the access records name the use, and someone else reviews each use |

### Sign-in and account settings

| Feature | What you can do |
| --- | --- |
| [Staff single sign-on](operations.md#staff-single-sign-on) | A superuser links an existing staff account by issuer and subject. The laboratory can trust its provider for the second factor. Local sign-in stays available. |
| Passkeys and security keys | Staff and portal users can add, name and remove their own keys. A key can serve as a second factor. People can also enroll a passkey for passwordless sign-in. Recovery codes remain available. |
| [Passwords and sessions](product.md#security-settings-and-contacts) | Administrators can require a second factor for staff, selected roles or portal accounts. Passwords need at least 15 characters, or 8 where a second factor is required. Each account holder can review sign-in attempts, see active sessions and sign out other devices. The laboratory sets separate session limits for staff and clients. A superuser can end sessions or mark a password as compromised, with a reason. Affected users must choose a new password after confirming their identity. |
| Safeguards: typed text and stale saves | When a limit signs a person out, what they were typing is kept for 24 hours and given back in the same form when they sign in again in the same browser. This covers a ticket's reply, note or logged contact, a new ticket logged by staff (with its category, organization and ticket form), a portal reply, a new portal ticket, and a nonconformance form, including a form typed in the form dialog on its own page. A nonconformance form keeps the revision it was typed against, so its save is refused, with the typing kept, when the record changed since. An account page refuses a save when the account changed after the page was opened, and password changes save only the password |
| Platform | Page help on every page, announcements, a deployment retention statement, What's new, and a synthetic demonstration. Each person's list layouts, page sizes, sidebar state and What's new visits are saved for their account and read for each page, so a change in one tab or on one workstation shows on the next page in the others. The limit of 300 saved preferences holds when two are added at the same moment |

### Dashboards by role

An unanswered call and a conversation with the client have different effects on the
queue. If the client asked for an update, leaving a voicemail keeps the ticket in
**Waiting for our answer**. Logging that staff reached the client clears it from that list.

| Feature | What you can do |
| --- | --- |
| [Dashboard counts](product.md#dashboards) | People with several roles can switch between dashboard tabs. Each count opens the list behind it, with the same filters and permissions. The time shown tells you when Lab Ops counted the records. Reload to refresh. A count that fails has its own message, so other counts stay visible. Disabled modules and lists a person cannot open stay out of view. Counts omit form answers, patient information and personal identifiers. |
| My work | Staff see assigned tickets, overdue work, unanswered clients, unassigned team tickets and complaints awaiting a decision. Client services and account managers also see active organizations without an active contact. **To decide** opens approvals, **My tasks** opens assigned work and **Due** lists deadlines across enabled modules. An administrator can change the threshold for tickets waiting too long on a client from seven days to any whole number from one to 90, with a reason. |
| Desk oversight | Supervisors land here and see counts within their ticket scope. Leads can check their own teams. Complaint decisions and reviews, open work by age and assignee and eight full weeks of service measures link to the tickets behind them. Restricted tickets are excluded from complaint and service measures |
| Client accounts and portal home | Owners see waits, missing contacts, expiring grants and 90 days of service. Each portal account sees its own new replies, waiting and resolved tickets, services, contact details and any upcoming end to access |
| Quality work | Supervisors, approvers and auditors see applicable decisions and deadlines across the quality modules in use |
| Laboratory setup and Records review | Administrators see gaps in routing and service targets, expiring certificates across laboratories, jobs and notices. Reviewers see audit dates, emergency uses and unused accounts |

### Signatures and document control

When the laboratory updates a procedure, staff can see which version is in effect and
who approved it. Supervisors can [assign the new version for reading](workflows.md#15-control-a-document)
and follow up with anyone who still needs to sign.

| Feature | What you can do |
| --- | --- |
| Electronic signatures | Staff enter their current username and password for each signature, plus an authenticator code when the laboratory requires it. Failed attempts have a separate limit and pause. A refusal appears in sign-in history and audit review. Signatures keep the record revision, meaning, printed name, time, sign-in method and factors used. Audit and access reviews use the same signatures as quality decisions. Historical reviews retain their original evidence. Security settings, a scheduled job and the `check_signatures` command report discrepancies. The laboratory can require independent signers by kind of decision ([open decision](#open-decisions) 11) |
| Record history | Record history follows each supported record’s current read rules. Staff can see what changed, who changed it, when and why, and compare two saved revisions. Changes after creation require a reason. An administrator can offer saved wording that staff can edit before saving. Ticket form history follows ordinary staff ticket access and excludes patient-marked fields and their corrections. Signing forms for covered approvals, closings and reviews show the changes since the last applicable verified signature tied to a revision. The printable history and CSV include authorized fields, available history and verified signatures. Each export is recorded. Security settings and `check_history` check the database protections. Earlier events can be incomplete. Operators can keep a signed audit checkpoint outside the database. Validation records for Lab Ops itself remain [under exploration](#exploring) |
| [Nonconformances](product.md#nonconformance-and-corrective-action) | When a client reports a problem, staff can [open a nonconformance](workflows.md#7-record-a-nonconformance) from the complaint. Record containment, review the orders and reports involved and decide whether to notify the client. Link affected records by identifier and attach evidence. Lab Ops does not verify the identifiers in the other system or link directly to people. Assign actions, check their effectiveness and record whether a CAPA is needed. A supervisor other than the owner signs the closing. Reopening requires a reason and preserves earlier signatures. Recalls and reports to authorities stay in the laboratory's own quality system. |
| [Controlled documents](product.md#controlled-documents) | Upload a revised procedure under its laboratory number and send it to an authorized approver. When the new version takes effect, it replaces the previous one on the current list. Supervisors can set review periods and assign [required reading](product.md#reading) by team, role or person. An acknowledgement identifies the exact file each reader signed. Export the master list or see who still needs to read a version. Pending reading leaves other work available. Staff edit documents outside Lab Ops and manage printed copies separately. |
| Quality records: [Training records](product.md#training-records) | An optional module for supervisors to record completed sessions by topic or controlled document version, with attendees, trainer, method and optional expiry or repeat interval. Record types cover general training, bloodborne pathogens, hazardous materials shipping, privacy and security awareness. A supervisor outside the attendee list can review each revision. Corrections keep the original records and reviews. Staff see their own training alongside their document acknowledgements when Controlled documents is on. |
| [Change control](product.md#change-control) | Supervisors and administrators can propose a change or planned deviation, including from a CAPA action. The named approver signs the proposal. Closing it records the effective document versions and completed training for the work planned. |

### Laboratory operations and staff records

| Feature | What you can do |
| --- | --- |
| [Service disruptions and continuity exercises](product.md#service-disruptions-and-continuity-exercises) | Log an outage or reduced service, its impact, actions and restoration time. Link a posted client notice. A separate register keeps the date, scenario and lessons from each exercise. The laboratory keeps its continuity plan separately. |
| [Suppliers and referral laboratories](product.md#suppliers-and-referral-laboratories) | Record the service, approval, evaluation and certificate number. Each agreement has dates and a file. Earlier evaluations and files remain available to authorized staff. The laboratory checks certificates and decides which agreements it needs. |
| [Client agreements and their review](product.md#client-agreements-and-their-review) | Client managers assign a reviewer and a date on the organization. Due follows the current reviewer. Each review preserves the file it covered, its outcome and any next date. |
| [Inventory](product.md#inventory) | Track internal supplies by performing laboratory and lot. Check available quantities, minimums and expiry dates. Each receipt, issue and recount keeps the person, time and resulting balance. |
| [Equipment register](product.md#equipment-register) | Each item has a custodian, an optional performing laboratory and separate dates for calibration and maintenance. Event corrections keep their history. Due shows the dates the laboratory entered. Staff can link an open nonconformance to equipment, including a retired item. |
| [Client onboarding checklists](product.md#client-onboarding-checklists) | Client managers start a checklist from an organization. Each step has a staff assignee and a due date. Due lists open steps and the organization shows progress. Assignment changes, corrections, completion and cancellation stay in history. |
| [Recurring checklists](product.md#recurring-checklists) | A daily, weekly or monthly schedule creates dated runs for a person or team. Staff record results and corrections, follow up failures with tickets or nonconformances and sign completed runs. Open runs appear in Due. |
| [Staff declarations](product.md#staff-declarations) | Supervisors and administrators assign the laboratory’s statement and repeat interval. Staff sign and disclose interests. A different manager reviews each disclosure, which stays on record even when the assignment stops. Due reminds only the signer. |
| [Personnel records](product.md#personnel-records) | Training brings together credentials, position descriptions, training, competency and task authorizations. Administrators name one supervisor per person. Only the staff member, that supervisor and administrators see the credentials and their files. End dates appear in Due. Position descriptions link to controlled documents the reader can open. |
| [Competency and task authorization](product.md#competency-and-task-authorization) | With Training records enabled, supervisors can record and correct staff assessments for administrative work, such as dispatch desk handoff. The laboratory names the elements and methods and sets the repeat interval. Staff can see their own history and next due dates. Supervisors can record, withdraw and regrant task authorizations. These records keep the named assessor or authorizer and who entered each change. Access to Lab Ops follows each account’s roles and grants. |

### Internal audits and corrective action

An audit finding can lead to a corrective and preventive action (CAPA) plan. A supervisor
reviews the plan before work starts. Staff can then trace each action to the evidence
that someone checked it and see whether the change worked.

| Feature | What you can do |
| --- | --- |
| [Internal audits](product.md#internal-audits) | A lead auditor records the scope and criteria. Auditors declare their independence, complete a checklist and link the records they examined. A finding can lead to a nonconformance or CAPA. When the finding's class requires corrective action, it needs a linked record before it can close. A supervisor signs the report and the responsible manager acknowledges it. [Follow an audit](workflows.md#19-plan-conduct-and-follow-up-an-internal-audit) from planning through verification. This module covers internal audits. It does not include checklist libraries, scoring, supplier or client audits, or cancellation of a planned audit. |
| [Audit programme](product.md#audit-programme) | Plan up to three years of audits by area, process or requirement. The laboratory decides how often each item needs an audit and why. A supervisor signs each approved revision. Start an audit from an approved item and see which periods it covers, where an audit is overdue and which findings remain open. The [audit summary](product.md#audit-summary) covers the past twelve months for management review. It reports counts without imposing targets. |
| [CAPA plans](product.md#corrective-and-preventive-action) | A supervisor can open a CAPA for a finding, trend or potential problem. For a complaint, link the plan to the resulting nonconformance. Record the risk using the laboratory's scale and explain how the team identified the root cause. Give each correction or action an owner, a due date and a way to verify completion. A supervisor other than the CAPA owner approves the plan and its effectiveness check before work begins. Changes need fresh approval. Lab Ops keeps each approved revision. A preset risk scale remains an [open decision](#open-decisions) (item 4). |
| [CAPA actions and evidence](workflows.md#16-work-a-capa) | Staff can attach files or link records to show what they did. The CAPA owner or an eligible supervisor verifies the work or returns it with a reason. Staff can request more time and see the original due date and every extension. Once all actions are verified or removed and the planned date arrives, record whether the change worked. An ineffective change sends the plan back for revision and a later check. A supervisor other than the owner [signs the closing](product.md#signed-closings). Reopening requires a reason and keeps each signed closing. |
| [Trends](product.md#trends) and [recurrence](product.md#recurrence-watch) | A supervisor can set a threshold for repeated problems, such as complaints from one client. Restricted tickets never count. Each trend shows which records counted and the supervisor's decision about corrective action. A supervisor can set a watch for 1 to 730 days after a CAPA closes. If a new nonconformance matches, the CAPA owner or a supervisor checks whether the problem returned. Watches are off by default. The [quality summary](product.md#quality-summary) covers twelve months of nonconformances, CAPA closures and action deadlines for management review. |
| Quality records by performing laboratory | Nonconformances, CAPAs, internal audits, audit programme items and controlled documents record a performing laboratory or Whole organization. Lists filter and sort by laboratory, and the quality and audit summaries count work by laboratory. The document master list and reading reports export filtered views. A document for a named laboratory reaches readers through their teams there. Organization-wide documents can be assigned across laboratories. Quality permissions apply across the deployment and linked tickets use their own access scope. Document versions and effective dates apply to the document as a whole. |

### Software validation and integrations

| Feature | What you can do |
| --- | --- |
| [Lab eVal](product.md#lab-eval) | Staff can follow the software register, intended use, risk-rated requirements, signed plans, test results and corrections, evidence, exceptions and release decisions. The owner and quality signer sign the same release record. Each approved version has a printable record and an archive. Changes, periodic reviews with linked nonconformances, and retirement remain in the system history. The module starts off. |
| [Inbound API](inbound-api.md) | Administrators with access to every region connect a system and issue scoped, expiring tokens. A system can open nonconformances, read statuses and add references. When the module is off its API is hidden. A system can also attach typed references and temporary values to eligible tickets and read permitted order and pickup fields. Grants are explicit. Restricted tickets and patient-marked answers are excluded. Person references need separate permission and are never returned. Audit review shows recorded calls. The laboratory can rotate tokens and revoke them with a reason |
| [Outbound webhooks](webhooks.md) | Administrators choose which changes a connected system receives at an approved address. Signed notices carry a ticket number and event, or the new status and number for a nonconformance the system opened or a CAPA linked to it. The scheduler rechecks each delivery and retries interruptions. |
| [Assistant access](assistant-access.md) | A laboratory can allow selected assistants to read a limited set of records with the signed-in person’s permission. The connection can be ended by the person or an administrator. Patient information has separate controls. Reviewers can trace each call. With separate approval for each action, staff can log a ticket for an organization, add an internal note or take a ticket. Portal accounts can raise tickets from their service menu and reply on their own tickets when no status change is needed. Each entry identifies the assistant. Patient-marked answers must be supplied on the site. |

### Ticket approvals and tasks

A laboratory can ask a client to approve a change to a request. An authorized client
sees **Needs my decision** in the portal. If a task depends on final approval, it waits
for the decision. Staff cannot resolve the ticket while a decision is pending or a task
is still open. [Ask a client to approve a change](workflows.md#ask-the-client-to-approve-a-change)

| Feature | What you can do |
| --- | --- |
| [Ticket approvals and tasks](product.md#ticket-approvals-and-tasks) | A form can ask for up to three decisions in order. Conditions determine which steps apply. A step can name staff, a team, an approver from a table or a client organization. Portal approvers can decide the current client step. An increase over the last approved amount plus the configured margin can trigger a new decision. If no eligible portal approver is available, staff can record a client decision received elsewhere. Administrators can start from twelve tracking presets. Deadlines and reminders flag outstanding work. |
| [Signed approval decisions](product.md#signed-staff-decisions) | An administrator can require an electronic signature on a staff approval step for future tickets. The approver reviews the disclosed answers and uses fresh signing credentials. Staff see verified evidence in Step history, and ordinary ticket access includes the signed decision in printable and CSV ticket form history. Portal approvals remain attributed decisions. |
| [Reminders and due lists](product.md#dated-work-and-reminders) | Staff see dated work from the modules in use, subject to the access rules of each source. Team leads see their teams, and supervisors can choose an active team or Oversight. Due includes dated ticket approvals and tasks, corrective actions and CAPA work, audits and findings, document reviews and reading, training renewals, competency reassessments, credential expiry dates, software reviews, scheduled activity and access reviews, privacy requests, and laboratory certificates. Staff and all-portal access review schedules start off. The laboratory can turn on email reminders and one notice to an eligible supervisor per overdue item and deadline. Ticket approval reminders are scheduled separately. |

### Scheduled jobs and release checks

| Feature | What you can do |
| --- | --- |
| Scheduled jobs | One management command, run by a scheduler every few minutes, sends email notices from a durable outbox with retries. It sends service target notices to the people currently responsible, evaluates timed ticket rules and closes resolved tickets after any configured period. An administrators' page shows the jobs' last runs and the notices that need attention. Ordinary jobs and timed ticket rules use separate non-sign-in accounts. The public demonstration has no scheduler and keeps email off |
| [Accessibility](accessibility.md) | The browser suite checks the page inventory at phone and desktop widths in both themes. The accessibility statement describes the keyboard and screen reader journeys, criteria, conditional examples and known gaps. |
| Release checks | Weekly checks cover application code and workflows, locked and vendored dependencies, committed secrets and the container image. Every push gets a secret scan. Each image scan produces a software bill of materials, which is attached to published releases. The security policy lists which changes trigger each check. Penetration testing, a bug bounty and scanning of deployments are outside the project |

## Why this order

Shift handovers and supply order quantities help with work already under way. Staff can
see who acknowledged a promised callback, and a clinic can see what is still due on a
partly filled order. Service risk reviews help staff follow up on a preventive action,
such as testing a backup courier route. When the laboratory enables service ratings,
clients can rate the service after their requests are resolved.

Stock counts build on the item list in supply orders. The responsible team can see a
dated count for its laboratory alongside the quantities still due on an order.

The maintainers prioritized quality records ([open decision](#open-decisions) 1):

1. Corrective and preventive action (CAPA) is built, including trends and management review counts.
   Every complaint and ticket trend excludes restricted tickets for every role.
2. Internal audits are built, including the work examined, the audit programme and its management
   review summary. Findings can open or join a CAPA.
3. Document control is built, including review periods, the master list and read acknowledgement.
   Each version records whether people need to read it again.
4. Shared signatures and record history are built. Staff can compare revisions before signing.
5. The inbound API is built for opening and following quality records, attaching references and
   reading supply orders and pickups.

CAPA began with files and linked records for evidence, verification and audit findings. Building
signatures fourth brings CAPA closings, audit reports and acknowledgements up to date in one pass.
The API needs nonconformance status and its CAPAs. The five areas have useful parts that can
ship independently.

Laboratories can use privacy records independently of the quality modules. When the
corrective action module is on, staff can link incidents to existing corrective work.
Lab Ops supports field encryption.
The scheduled job seals changes, access records, sign-in history and sign-offs. Ticket email and reminders use the outbox.
Due draws on dates set by each module and uses the laboratory’s reminder intervals.

The safeguards under Built came first for laboratories handling patient-linked tickets. Sign-in,
sessions, re-authentication, sensitive-read records, the audit review workspace, access reports and
signed reviews, grant end dates, deactivation records and emergency access address safeguards
named in the HIPAA Security Rule.

The 2026-12-07 request study led to ordered approval steps with conditions, time targets
and reminders. A form can also create tasks independently of approval. Presets combine these
settings. Client organizations can make decisions, and staff can sign decisions when a step
requires it. Desk reports include monthly counts.
Example requests include clinical send-outs, add-ons, new tests and amended reports, and industrial,
contract or research requests for analysis, rush work, retests and technical support.

- Each laboratory sets who approves, the triggers, the sequence and the deadline on each form.
  The research found send-outs approved by pathologists, trainees, directors, genetic counselors,
  named specialists or committees. Some laboratories reviewed every unlisted order. Staff working on a
  specimen decided on add-ons.
- A ticket keeps its status while a separate approval records approved, approved with changes or
  declined. It can wait for both a decision and a client's answer. Lab request systems studied
  offer a fixed sequence with settings. In configurable service desks, the study found approvals
  that waited indefinitely, approvers who left without replacement and rules that had to run in
  order. A workflow engine with drawn statuses, transitions or scripts is
  [not planned](#not-planned). The rules added on 2026-12-11 choose among fixed parts.
- The work waits for a decision. In the published accounts, silence never counted as approval.
  Overdue steps are flagged, approvers get reminders and a supervisor is told.

The 2026-12-09 dashboard study found every role landed on four desk queues and recently added
organizations. Supervisors, account owners, quality approvers, administrators and access
reviewers needed their own work there. The resulting dashboards show work for the account's
roles and the modules in use ([decision 19](#open-decisions)).

The staff dashboards and portal home link to the lists behind their counts.
My work links to To decide, My tasks and Due. Monthly counts are available in Desk reports.

The 2026-12-10 queue study compared five layouts with demo data. Staff can now use their
queue beside the ticket or open each ticket on a full page. The count and list share the
reader's scope. Both ways of opening a ticket use its normal access and change checks
([decisions 23 to 25](#open-decisions)).

The 2026-12-11 routing study found that a category alone could not identify the team for
every new ticket. The same event-driven engine handles placement, other intake decisions,
later changes and elapsed time. Approval steps reuse the engine's condition and table
choices ([decisions 26 to 29](#open-decisions)).

- A rule is an event, conditions and actions, each chosen from a fixed list. The service desk
  products whose documentation could be read work this way. The laboratory writes no script and
  draws no status, and a rule changes a ticket only through the checks a person's change goes
  through.
- A rule's change never causes another rule to run. Each event is one pass over the rules in their
  order, and each rule applies at most once. In the documentation read, one product starts its list
  again whenever a rule changes the ticket, one keeps rules from starting each other unless a
  setting allows it and then stops a chain after ten, and one never lets a rule start another. The
  research on such rules gives methods to check
  that a set of them ends and reaches one result, because not every set does.
- A decision with thousands of combinations is a table that a rule reads. One row may match a
  ticket, and an import with two rows that could match the same ticket is refused. Order then
  decides nothing inside a table, and the laboratory keeps the table as a file.
- Every rule that ran is recorded with what it did, and a rule can be tried against sample values
  before it is used. The 2026-12-07 study found rules that had to run in a set order and approvals
  that waited for ever. The order is shown, and decision 16 stands: a rule never approves, declines
  or closes.

An organization with laboratories in three regions described why it wanted a single
deployment on 2026-12-11. It had a separate copy of its request system for each region,
and those copies had drifted apart. It routes requests by product line and country with a
manager's exception. Some of its laboratories serve one region and others serve several or all.
This led to countries on addresses, regions and performing laboratories, placement,
staff and client directory access, and local time and calendars. An empty placement condition
lets staff describe exceptions and set a catch-all without writing every combination. These are in Built.
The quality modules later gained laboratory filters and counts while continuing to share one
quality system. The multi-site study informed this design ([Sources](#sources)).

The request's region and the laboratory performing the work are recorded separately. Regional
staff can follow work sent to another laboratory, and a laboratory serving multiple regions can
see the work it receives without an **Every region** grant. Both operate in one database.
Application access depends on the current grant or team membership and the ticket's recorded
places. The intake country-to-region mapping stays with the ticket until someone records a
correction. Reports that connect directly to PostgreSQL would need separate database permissions
and are being explored. The organization remains responsible for where it hosts and processes
its data. The design references include multi-site accreditation policies, examples of service
desk routing and the 2026-12-11 organization account ([Sources](#sources)).

Outbound webhooks, staff single sign-on and the pickup and supply order updates followed
the quality modules. Laboratories can now use these features in their daily desk work.

Lab eVal came from a 2026-12-08 study of software validation in laboratories, covering LIMS
upgrades, instrument software, spreadsheets, interfaces and hosted services. The five parts are built ([decision 18](#open-decisions)). They cover the
register, plans, testing, release and review. The laboratory decides which evidence to
accept and whether software is fit for its intended use.

- One record serves all industries. The sources call for intended use, the laboratory's own
  requirements, testing sized to risk, supplier evidence for unchanged software and local checks
  of configuration, calculations and interfaces. Laboratories keep pre-use test evidence,
  record failures and their resolution, name a release signer and reassess and test changes
  before use. The laboratory chooses terminology, formality, signers, review intervals and
  retention. The product supplies none by default.
- A spreadsheet may need a page and a LIMS upgrade a full plan. Testing may be scripted or
  unscripted. The guidance calls for depth to match risk.
- The findings most often concerned a supplier change whose effects went unrecorded or a system
  that was never reviewed again. Keep every approved version and start the next change from it.

Four items in [Next](#next) extend Lab eVal after a 2026-12-18 review of validation
projects for laboratory systems ([sources](#sources)). The projects kept requirements, matrices and lists of
deliverables in documents and spreadsheets that repeated each other. Few stated which
deliverables a minor release or an urgent fix needs. The first three can be built in any order and the
fourth needs the first. Each describes an outcome. The build researches the details and the laboratory supplies its own
categories, profiles, questions and controls ([open decision](#open-decisions) 40).

Assistant access was proposed on 2026-12-09 ([open decision](#open-decisions) 30). It uses
the Model Context Protocol to let an assistant act as the person who connects it. The
laboratory decides whether to turn it on and which assistants may connect. Connections and reads followed Lab eVal ([open decision](#open-decisions) 31).
Ticket actions require separate approval for each change the assistant may make.

- Connections come first. They identify the signed-in person and return no ticket or
  quality records. Look-ups then apply the same permissions as the record's page, and
  access to patient-marked fields has its own approval.
- Each call checks the person's current permissions and the access they approved for the
  connection. Someone whose role is removed or whose account is deactivated loses the
  corresponding access on the next call.
- An assistant can misread text a client wrote as an instruction. Look-ups are limited
  and paged. Signatures, approvals and reviews stay in the application.
- Counts and indicators stay on the pages that define them.

A 2026-12-17 comparison with service desk, laboratory client service and laboratory quality
products led the maintainers to put help articles and reports first in [Next](#next),
ahead of multiple languages.
Multiple languages is a large item that ships over many runs, and an evaluating laboratory meets
help and reports first:

- Help articles come first in Next. A clinic looks for packing instructions or opening hours
  before it raises a ticket, and ISO 15189:2022 §7.2.2 expects that information to be available.
  Suggestions on the new ticket page and staff articles build on the same records.
- A report the supervisor sets up follows in Next. It answers questions the fixed monthly tables
  cannot, such as weekly pickup requests by site, and reuses the fixed reports' scope, so
  restricted tickets stay out.

The 2026-12-26 review moved seven quality management system (QMS) items into Next
after [saved reports](#saved-reports). Each builds on an existing Lab Ops module.

- [Competency of testing personnel](#competency-of-testing-personnel) comes first. In 2024,
  the US Centers for Medicare & Medicaid Services ([CMS](#sources)) reported deficiencies in
  competency assessment at 778 laboratories.
  Supervisors need the evidence for each test and the dates of first-year and repeat assessments.
  [Assessor designations and follow-up](#competency-assessors-and-follow-up) depend on those records.
- [Audit checklist templates](#checklist-templates-for-internal-audits) let auditors reuse
  questions for the next audit while preserving the questions used in the last one.
- [Lab eVal](#requirement-sets-and-a-traceability-matrix-in-lab-eval) starts with tracing
  requirements to tests. Teams can then see which requirements need new evidence after a
  change. The laboratory defines which deliverables each change needs and records its risk
  assessment. Reusable requirement libraries depend on the matrix.

[Later](#later) still starts with multiple languages. Staff account provisioning follows.
Deactivation comes first because an account left active after someone leaves is the larger
risk. Creating accounts follows and never grants a role. Courier routes then turn pickup
requests and standing windows into a daily list. Recording collection and receipt lets the
laboratory review transport times.

Merging ticket conversations, live chat, a mobile application and shipment tracking were
considered and left out: duplicate tickets already close with reciprocal links, chat and texts
would need their own staffing and consent design, the interface works on phones, and the supply
order form already has a tracking number shown to the client.

## Next

### Help articles for clients

- **Delivers:** Supervisors and administrators write help articles that signed-in portal accounts
  can read and search, such as how to pack a refrigerated box, the opening hours of each
  laboratory or how to make a complaint. An article (`KB-000123`) has a title, a one-line summary,
  a body of paragraphs, bulleted lists and links, the ticket categories it concerns, the
  organizations or organization types it is offered to (matching either list is enough, as for
  ticket forms) and an optional link to a controlled document of type **Instruction for clients**.
  An article is **Draft**, **Published** or **Retired**. Publishing makes the current text the
  next numbered revision. Editing a published article starts a new draft while readers keep the
  published revision. Retiring takes a reason. The portal gains **Help** in its menu: a list by
  category, a search over title, summary and body, and the article page with its last published
  date and a link to the ticket form for its category. Staff see every article with its state and
  revisions under **Help articles**.
- **Rules:** The portal shows only published articles offered to the account's current
  organization, checked on the server for the list, the search and each article. A linked
  instruction downloads only under the existing client instructions rules. Publishing, revising
  and retiring are attributed in record history with the revision. The form warns against
  patient information. Article text is shown as written and is not translated.
- **Check:** In the demo, a clinic portal account searches for "refrigerated" and finds the
  seeded packing article. An article offered only to research organizations does not appear for
  the clinic, in the list, in the search or by its address. A supervisor edits the published
  article; the clinic still reads revision 1 until revision 2 is published. A retired article
  disappears from the portal and keeps its history.
- **Basis:** ISO 15189:2022 §7.2.2 asks the laboratory to make information available to its
  users, including locations and hours, how to request and collect samples, advisory services and
  the complaint process. The Knowledge-Centered Service practices (KCS v6, technique 5.11) describe
  self-service through published articles.
- **Depends on:** [Client portal](#client-portal-and-email), [record history](#signatures-and-document-control)
  and, for linked instructions, the [client instructions library](product.md#client-instructions-library).
- **Leaves out:** Staff-only articles and links from replies (a later item), suggestions while a
  client raises a ticket (the next item), images, ratings of articles, read counts and translation.
  Articles are not controlled documents ([open decision](#open-decisions) 37).
- **Size:** One run. The models, staff pages, portal list, search and article page.

### Suggested articles when a client raises a ticket

- **Delivers:** On the portal's new ticket page, once the client has chosen a form, up to five
  published articles for its category appear beside the form, with those whose words match the
  subject first. Opening one shows it in a dialog, so the client keeps what they typed. **Desk
  reports** gain a monthly table of each article's showings and openings, with its CSV.
- **Rules:** The suggestions follow the same server-side offer rules as **Help**. The counts are
  per article and month only, and record no account, organization or ticket. A client who
  submits after reading an article raises the ticket as before.
- **Check:** A clinic account picks the pickup form and sees the packing article. Opening it and
  closing the dialog leaves the typed subject and details in place. The month's table shows one
  showing and one opening for that article, and the CSV download is recorded like other reports.
- **Basis:** KCS v6, techniques 5.11 and 5.12, on self-service and measuring its use. ISO
  15189:2022 §7.2.2 b) on how to request and collect samples.
- **Depends on:** [Help articles for clients](#help-articles-for-clients) and
  [Desk reports](product.md#desk-reports).
- **Leaves out:** A claim that a ticket was avoided, suggestions by email and a per-person trail.
- **Size:** One run, small.

### Staff articles and article links in replies

- **Delivers:** An article can be for staff only, optionally limited to named teams, for
  internal procedures such as how to log a missed pickup. Staff search articles from the ticket
  page. In a reply, staff can insert a link to a client article. The conversation shows the
  article and the revision linked, and the client opens it in the portal. On the article, staff
  see how many tickets they can open link to it.
- **Rules:** A staff article never reaches the portal or a reply. Inserting a client article is
  refused when the article is not offered to the ticket's organization or is not published. The
  count follows each reader's ordinary ticket access and excludes restricted tickets.
- **Check:** A Client services account finds the staff article from a ticket and links the
  packing article in a reply. The clinic follows the link from the portal conversation. A link to
  the research-only article is refused on the clinic's ticket. A Technical staff account outside
  the named team does not find a team-limited article.
- **Basis:** KCS v6, techniques 3.1 and 3.3, on searching articles while handling a request and
  linking the article used to the request.
- **Depends on:** [Help articles for clients](#help-articles-for-clients) and
  [reply templates](#service-desk-and-complaints).
- **Leaves out:** Writing an article from a ticket automatically, article approval workflows and
  read acknowledgement, which stays with [controlled documents](product.md#controlled-documents).
- **Size:** One run.

### A ticket report you set up

- **Delivers:** In **Desk reports**, supervisors and administrators, and team leads for their
  teams, choose one measure from a fixed list: tickets opened, tickets resolved, first-response
  and resolution targets met and missed, median time to first response and to resolution,
  complaints opened, and minutes worked. They group rows by one of organization, site, category,
  form, team, assignee, priority, tag, region or performing laboratory, and columns by week,
  month or quarter over a range of up to 24 months. Filters cover the same fields. The page shows
  the table with totals and downloads it as CSV.
- **Rules:** The report reads the same ticket scope as the fixed reports and excludes restricted
  tickets for every role. Time measures use the service clocks and calendars already recorded.
  At most 500 rows are shown, with a message when the limit is reached. Each CSV download is
  recorded like other report downloads.
- **Check:** For one month and grouped by category, ticket counts and service target outcomes
  equal those in the fixed monthly report for that month. A team lead sees only their teams'
  tickets. A restricted ticket never counts. Grouping by tag counts a ticket with two tags under
  each tag and says so above the table.
- **Basis:** ISO 15189:2022 §8.8.2 on quality indicators for pre-examination and
  post-examination processes, and ISO 10002:2018 §8.2 on analysing and evaluating complaints.
  The laboratory chooses its own measures.
- **Depends on:** [Desk reports](product.md#desk-reports) and
  [service clocks](#service-targets-and-time-worked).
- **Leaves out:** Saving and sharing a report (the next item), charts, measures over quality
  records, form answers and patient information, and direct database access, which stays in
  Exploring.
- **Size:** One run. Reuse the fixed reports' queries and scope.

### Saved reports

- **Delivers:** A person who can set up a ticket report saves it with a name, keeps it private or
  shares it with teams they belong to, and opens it again from **Desk reports**. The owner can
  rename, change or retire it.
- **Rules:** A shared report gives no extra access: each reader sees results within their own
  ticket scope. Changes and retirement are attributed in record history.
- **Check:** A supervisor shares "Pickup requests by site, weekly" with the dispatch team. A team
  lead in that team opens it and sees only their teams' tickets. After the owner retires it, it
  leaves the list and keeps its history.
- **Basis:** As for [a ticket report you set up](#a-ticket-report-you-set-up).
- **Depends on:** [A ticket report you set up](#a-ticket-report-you-set-up).
- **Leaves out:** Scheduled email of results and dashboards built from saved reports.
- **Size:** One run, small.

### Competency of testing personnel

- **Delivers:** Supervisors mark a competency area as testing work and list the tests or test
  systems it covers. For each person in that area they record the date the person started testing
  patient specimens. The area holds the laboratory's own first-period rule: its length in months,
  how many assessments it needs and their interval. **Due** uses that interval until the person
  has that many passing assessments dated within the first period, then the repeat interval. Each
  element of an assessment records a result of **Satisfactory** or **Not satisfactory** and its
  evidence: a file, a link to a [proficiency testing](product.md#proficiency-testing) event, or
  the identifier of a record in another system. A new assessment starts from the area's elements
  last used.
- **Rules:** An assessment with a Not satisfactory element cannot be recorded as Pass. Files are
  inspected, given checksums and withdrawn with a reason, as on other quality records. A
  reference to a patient, participant or donor is refused. Corrections keep the earlier revision.
  Lab Ops supplies no element list and no period ([open decision](#open-decisions) 4).
- **Check:** A seeded technical staff member started testing on 2026-07-01 in an area whose
  first period is 12 months with two assessments six months apart and a 12-month repeat. A pass on
  2026-12-15 shows the next date 2027-06-15. A second pass on 2027-06-10 shows 2028-06-10. An
  assessment with a Not satisfactory element cannot be saved as Pass.
- **Basis:** 42 CFR §493.1451(b)(8)-(9) and §493.1413(b)(8)-(9). The CMS brochure on assessing
  personnel competency (revised May 2025) explains the six procedures for each test, two
  assessments in the first year and annual assessment after that. ISO 15189:2022 §6.2.2 and
  ISO/IEC 17025:2017 §6.2.5 ask for competence criteria, assessment and records.
- **Depends on:** [Competency and task authorization](product.md#competency-and-task-authorization).
- **Leaves out:** Assessors and follow-up (the next item), checking qualifications and any gate
  on testing, which stays in the laboratory's own systems.
- **Size:** One run.

### Competency assessors and follow-up

- **Delivers:** Administrators record who may assess each testing area: the staff account, the
  areas, the start date, who delegated it with their role, an optional delegation file and an end
  with a reason. In a testing area, the assessor is chosen from the current designations and signs
  the assessment with an electronic signature (meaning **Assessed**). A result of **Further work
  needed** asks for a follow-up: the training planned, an optional link to the training record and
  a reassessment date no later than the next due date. **Due** shows the reassessment to the
  supervisor and the assessor, and the person's record shows **Further work needed since** that
  date until a pass is recorded.
- **Rules:** No one assesses themselves. The signature uses the existing signing rules and keeps
  the revision it signed. Ending a designation keeps the assessments it covered. Only supervisors,
  administrators and the person see the follow-up.
- **Check:** The assessor designated for the chemistry area signs a demo assessment. An
  undesignated supervisor cannot be chosen. Further work needed with a reassessment date one
  month later appears in **Due**, and the next pass clears the note from the person's record.
- **Basis:** The CMS brochure (revised May 2025) on who may assess testing personnel and written
  delegation. 42 CFR §493.1451(b)(8) and §493.1413(b)(8). ISO 15189:2022 §6.2.3 on authorization.
- **Depends on:** [Competency of testing personnel](#competency-of-testing-personnel),
  [electronic signatures](#signatures-and-document-control) and
  [training records](product.md#training-records).
- **Leaves out:** Checking an assessor's qualifications, which the laboratory does.
- **Size:** One run.

### Checklist templates for internal audits

- **Delivers:** Supervisors and holders of **Can conduct internal audits** keep checklist
  templates: a name, the area or process, and questions, each with its requirement or clause.
  Editing a template publishes its next version, and retiring takes a reason. While an audit is
  planned or in progress, its lead auditor adds the questions of a template version or of an
  earlier audit planned from the same programme item. The audit records the source and version.
  Questions can also be imported from a CSV file after a preview.
- **Rules:** Added questions are copies. Later template changes do not alter an audit. Removing a
  copied question follows the existing checklist rules. Templates carry no scores.
- **Check:** A supervisor publishes "Client services desk" version 2 with six questions. A planned
  audit adds them and shows "from Client services desk, version 2". A seventh question added to the
  template later does not appear in that audit. A CSV with an empty question is refused with the
  line number.
- **Basis:** ISO 19011:2018 §6.3.4 on preparing checklists and other work documents for an audit.
  ISO 15189:2022 §8.8.3 and ISO/IEC 17025:2017 §8.8.2 on planning the audit programme.
- **Depends on:** [Internal audits](product.md#internal-audits) and the
  [audit programme](product.md#audit-programme).
- **Leaves out:** Scoring, supplier and client audits, and a shipped question library.
- **Size:** One run, small.

### Requirement sets and a traceability matrix in Lab eVal

- **Delivers:** A requirement in a Lab eVal plan gains an identifier that stays with it across
  plan revisions and versions, a group such as an area or workflow, and a type the laboratory
  names. Requirements can be imported from a file after a preview. The coverage page becomes a
  matrix: it gains the identifier, group and type, shows each test's latest result and can be
  downloaded. The printable package already lists requirements and coverage and gains the same
  columns. The build decides the fields, the file format and the layout of the matrix.
- **Rules:** The existing plan rules stay: a signed revision does not change, and a change starts
  the next revision with a reason. Identifiers are unique within a system. The download is
  recorded like other exports.
- **Check:** A seeded plan imports a file of requirements in two groups. After testing, the matrix
  shows which requirements passed, failed or have no test, and the same identifiers appear in the
  next version's plan.
- **Basis:** 21 CFR §11.10(a) on validating systems. EU GMP Annex 11 (2011) §4.4 on requirements
  traceable through the life cycle. The FDA guidance on computer software assurance (2026) on
  assurance sized to risk. Validation projects reviewed on 2026-12-18 kept between 100 and 200
  requirements per system in spreadsheets that doubled as the matrix
  ([Sources](#sources)).
- **Depends on:** [Lab eVal](product.md#lab-eval).
- **Leaves out:** Writing long requirement documents in the application, which remains under
  [exploration](#exploring), and any shipped requirement list.
- **Size:** One run, small.

### Deliverables by software category and kind of change in Lab eVal

- **Delivers:** The laboratory keeps its own list of software categories and of kinds of change,
  such as a first validation, a major release, a minor release and an urgent fix. A reusable
  profile says which deliverables each combination needs, for example an assessment, a plan,
  testing of a given depth, a summary and a release decision. A system has a category and a
  proposed version has a kind of change. The version then lists the deliverables its profile asks
  for, with the state of each, who is responsible and the record or file that meets it. The
  release decision shows what is outstanding. The build decides how a deliverable links to
  existing Lab eVal records, controlled documents and uploaded evidence.
- **Rules:** Profiles are versioned. A version under validation keeps the profile it started
  with. Leaving out a deliverable the profile asks for takes a reason that the release signers
  see. A laboratory with no profiles uses Lab eVal as it does today. Lab Ops ships no category
  names and no profile ([open decision](#open-decisions) 40).
- **Check:** A seeded laboratory has two categories and three kinds of change. A minor release of
  a configured system lists fewer deliverables than its first validation. One deliverable left
  out with a reason appears on the release decision.
- **Basis:** EU GMP Annex 11 (2011) §4.1, §4.2 and §10 on validation documents and controlled changes.
  The FDA guidance on computer software assurance (2026) and ISPE GAMP 5, Second Edition, an
  industry guide, on effort that follows the kind of software and its risk. ISO/IEC 17025:2017
  §7.11.2 on validating changes before use. In the validation projects reviewed on 2026-12-18,
  one procedure stated which documents each class of change needs. The others decided release by
  release ([Sources](#sources)).
- **Depends on:** [Lab eVal](product.md#lab-eval).
- **Leaves out:** A shipped set of categories or profiles, and any statement that a profile meets
  a regulation. The laboratory writes and approves its own.
- **Size:** One run.

### A signed system assessment in Lab eVal

- **Delivers:** Supervisors keep reusable sets of assessment questions, such as whether the
  system holds regulated records, uses electronic signatures or affects results. A system is
  assessed against a set: an answer and comment for each question, the software category where the
  laboratory keeps categories, a risk rating with its reasons and a conclusion. The assessment is signed and each version's plan
  shows the assessment it rests on. A later version can confirm the earlier assessment or start a
  new one from it. The build decides whether the risk rating can be calculated from factors the
  laboratory scores.
- **Rules:** Question sets are versioned and an assessment keeps the set it answered. A signed
  assessment does not change. The rating uses the laboratory's risk scale. The build decides
  whether it sets the version's existing risk rating or sits beside it. Lab Ops supplies no questions and no scoring scale
  ([open decision](#open-decisions) 40).
- **Check:** A supervisor publishes a set of six questions. A seeded system is assessed and
  signed, and its plan names that assessment. A question added to the set later does not appear
  in the signed assessment.
- **Basis:** 21 CFR §11.1 on the records Part 11 covers and the FDA guidance on its scope and
  application (2003). ICH Q9(R1) on quality risk management. EU GMP Annex 11 (2011) §1 on risk
  management through the life cycle. Each validation project reviewed on 2026-12-18 opened with
  an assessment of this kind ([Sources](#sources)).
- **Depends on:** [Lab eVal](product.md#lab-eval) and
  [electronic signatures](#signatures-and-document-control).
- **Leaves out:** A shipped question set, and any conclusion drawn by the application about
  whether a rule applies.
- **Size:** One run.

### Reusable requirement libraries and regression scope in Lab eVal

- **Delivers:** Supervisors keep libraries of requirements that several systems share, such as the
  laboratory's controls for audit trails, access and electronic signatures. Each entry can name
  the clause or policy it answers. A plan copies the entries it needs and records the library
  version. When a new version starts from an approved one, the plan marks which requirements the
  change affects and which earlier results it relies on, so the testing to repeat is visible. The
  build decides how an entry maps to clauses and how regression runs appear in the matrix.
- **Rules:** Copied entries are copies. A later library change does not alter a signed plan.
  Relying on an earlier result takes a reason and names that result, where today it takes a
  reason and a file.
- **Check:** A library of four controls is copied into the plans of two seeded systems. A minor
  release of one system marks two requirements as affected. The matrix shows those two awaiting
  tests and the others resting on the earlier version's results.
- **Basis:** 21 CFR §11.10, §11.50 and §11.300 as examples of controls a laboratory may list. EU
  GMP Annex 11 (2011) §10 and §11 on changes and periodic evaluation. The FDA guidance on computer
  software assurance (2026) on relying on earlier and supplier evidence. The validation projects
  reviewed on 2026-12-18 applied one control list to several systems ([Sources](#sources)).
- **Depends on:**
  [Requirement sets and a traceability matrix](#requirement-sets-and-a-traceability-matrix-in-lab-eval).
- **Leaves out:** A shipped control library and the text of any standard.
- **Size:** One run.

## Later

### Multiple languages

- **Delivers:** The application is in English today. The staff interface, the client portal,
  emails and notifications become available in the ten most widely spoken languages by total
  speakers: English, Mandarin Chinese, Hindi, Spanish, Standard Arabic, French, Bengali,
  Portuguese, Indonesian and Urdu. Arabic and Urdu use a right-to-left layout.
- **Check:** A page, an email and a notification read in each of the ten languages. Arabic and
  Urdu pages read right to left at phone and desktop widths.
- **Basis:** Ethnologue 200, 2026 edition, ranks languages by total speakers. The maintainers
  chose the first ten on 2026-12-13.
- **Depends on:** nothing unbuilt.
- **Built so far:** each signed-in account chooses its language on a Language page in the
  account menu, kept with its other display settings. A shared demonstration account keeps it for
  the sign-in. Arabic and Urdu pages read right to left at phone and desktop widths. The client
  portal menu and the ticket queues on the portal home page read in all ten languages, including
  prompts to reply or review an approval. So do the account and theme menus, help and footer links,
  shared form and notice text and the Language page itself.
- **Remaining:** the rest of the portal home page, other client portal pages, sign-in pages, the
  staff interface, emails and notifications, and page help.
- **Leaves out:** Translating what people enter, such as ticket text, reply templates and form
  names, and locale-specific date, number and currency formats, which stay in Exploring.

### Staff account provisioning from the identity provider

- **Delivers:** An administrator with access to every region connects the laboratory's identity
  provider for provisioning and issues one expiring bearer token for it. The provider can list
  staff accounts linked to its sign-on issuer, find one by user name or external identifier, and
  deactivate one by setting it inactive. Deactivation follows the existing **Deactivate** path: it
  ends sessions, returns held tickets and keeps the deactivation record, with the connection named
  as the reason. Security settings show the connection, the token's expiry and the last call.
- **Rules:** Only staff accounts linked to the connection's issuer are visible. Portal accounts
  never are. Setting an account active again is refused with a message to ask an administrator.
  The token is shown once, can be rotated and is revoked with a reason. Each call is recorded in
  audit review like inbound API calls. The responses use the SCIM core schema and error format.
- **Check:** With synthetic requests, a provider token lists the two demo staff accounts linked to
  the demo issuer and not an unlinked one. Deactivating one ends its session and records the
  deactivation. A request to reactivate it, a request with a revoked token and a request for a
  portal account are refused and recorded.
- **Basis:** 45 CFR §164.308(a)(3)(ii)(C), procedures for ending access when employment ends
  (addressable). RFC 7643 and RFC 7644 define the provisioning schema and protocol.
- **Depends on:** [Staff single sign-on](operations.md#staff-single-sign-on) and the
  [inbound API](inbound-api.md) token handling.
- **Leaves out:** Creating accounts (the next item), groups, roles and capabilities
  ([open decision](#open-decisions) 38).
- **Size:** One run.

### Creating staff accounts from the identity provider

- **Delivers:** The provisioning connection can create a staff account and update its name and
  email. A new account is linked to the connection's issuer by the subject the provider sends. It
  holds no role, so it can sign in only after an administrator grants one. The staff account list
  shows **Provisioned, no role yet**.
- **Rules:** Creation never grants a role, a capability, a team or a region. A user name or
  subject already in use is refused with the SCIM conflict error. Changes are attributed to the
  connection in record history.
- **Check:** A synthetic request creates an account. It appears with no role and cannot open the
  desk. An administrator grants Client services and the account signs in through the demo
  provider. A second request with the same subject is refused.
- **Basis:** RFC 7644 §3.3 and §3.5.2 on creating and modifying resources.
- **Depends on:** [Staff account provisioning from the identity provider](#staff-account-provisioning-from-the-identity-provider).
- **Leaves out:** Roles and teams from provider groups, portal accounts and SAML or LDAP, which
  stay in Exploring.
- **Size:** One run.

### Courier routes and the day's run list

- **Delivers:** Supervisors and team leads set up courier routes for their team: a name, the
  performing laboratory, weekdays, a planned start time, the client sites in stop order and the
  courier, either a staff account on the team or a named outside courier. Changes take a reason.
  **Run list** shows a route's stops for a date. A stop includes the site's standing pickups for
  that day and open pickup requests at that site with a ready time on that date. Each stop shows
  the address, access notes, site contact, number of containers and handling requested. Pickups
  on no route are listed separately. Client services can move one pickup to another route for
  that day with a reason. The list prints on one page per route and fits a phone.
- **Rules:** The run list shows only tickets the reader can open. Printing is recorded like other
  exports. A route records no patient or specimen details ([open decision](#open-decisions) 39).
  Retired routes keep their history.
- **Check:** The demo route "North clinics" runs on Tuesdays with three sites. Tuesday's list
  shows one standing pickup and one one-off request in stop order. Moving the request to another
  route records the reason and changes both lists. A pickup at a site on no route appears under
  **Not on a route**.
- **Basis:** ISO 15189:2022 §7.2.5 asks the laboratory to keep the time from collection to
  receipt suitable and to evaluate its transport arrangements. 42 CFR §493.1242(a) on written
  procedures for specimen transport.
- **Depends on:** [Standing pickups](product.md#standing-pickups) and pickup
  [ticket forms](product.md#ticket-forms).
- **Leaves out:** Route optimization, maps and live location, which stay in Exploring, and a
  route shown in the portal.
- **Size:** One run.

### Collection and receipt on the run list

- **Delivers:** From the run list, the courier or Client services records each stop: the time of
  arrival, containers collected, nothing ready or site closed, and the transport condition
  observed, chosen from the laboratory's own list (such as refrigerated in range or out of range).
  At the laboratory they record the receipt time and the receiver. Saving records the standing
  pickup's outcome or fills the request's **Picked up at**, through the existing checks. A count
  that differs from the request, or a condition the laboratory marks as a problem, asks for a note
  and offers a nonconformance when that module is on. **Desk reports** gain a monthly table by
  route: stops, collections, missed stops, median time from collection to receipt and problem
  conditions.
- **Rules:** Corrections take a reason and keep the earlier entry. The client portal shows the
  collection time as it does today. Nothing is recorded about individual specimens or patients.
- **Check:** On the demo route, two of three stops are collected and one records site closed. One
  collection records an out-of-range condition and leads to a nonconformance with the route and
  date. The month's table shows three stops, two collections and the median collection-to-receipt
  time.
- **Basis:** ISO 15189:2022 §7.2.5 a), b) and c) on time and temperature in transport,
  notification when integrity is compromised and evaluation of transport arrangements.
- **Depends on:** [Courier routes and the day's run list](#courier-routes-and-the-days-run-list)
  and [nonconformances](product.md#nonconformance-and-corrective-action).
- **Leaves out:** Specimen-level chain of custody, which stays in the laboratory information
  system, temperature logger downloads and signatures captured on a device.
- **Size:** One run.

## Exploring

Periodic client surveys and calendar subscriptions are still under consideration.
These ideas need evidence of demand before the project schedules them.

- A periodic client survey covering service across several requests.
- A staff suggestion list.
- Writing and redlining documents inside the application.
- A progress summary on CAPA, internal audit and controlled document records, like the one on
  the nonconformance record, once laboratories have used that one.
- A record opened beside the list, as in the tickets workspace, on other lists, once
  laboratories have used the workspace.
- Read-through look-ups in one laboratory system, built with a laboratory that runs it.
- A flag and a redisclosure notice for records under 42 CFR Part 2, for laboratories that handle
  them.
- A restricted record of safety events and sharps injuries (29 CFR §1910.1030(h)), without health
  details.
- Confidential reporting of data-integrity concerns, and client audit requests, as restricted
  categories.
- A calendar feed of due dates.
- Disposal of records past their retention period.
- Validation records of Lab Ops itself and a map of its requirements to the tests that check
  them, as OpenBGA QM LIMS keeps.
- Opening supply orders and pickups from another OpenBGA product through the API.
- For Lab eVal: a record that data moved between systems arrived complete, results of automated
  tests sent by a test tool through the API, and qualification records of an instrument with its
  software, beside the equipment register.
- For Lab eVal: reviewers and signers outside the laboratory, such as a supplier or a client who
  approves a plan, and several signers with a stated meaning on one plan.
- Records particular to one laboratory type (biorepository, environmental, food, workplace drug
  testing) beyond the presets.
- Locale-specific date, number and currency formats, beside [multiple languages](#multiple-languages).
- Read-only reporting views limited by region and performing laboratory through PostgreSQL
  row-level security, for deployments that grant database access to a reporting tool.
- Reviewed emergency access to one ticket outside the account's regional and laboratory scope.
- Staff sign-in through SAML 2.0 or an LDAP directory, and roles or teams taken from the identity
  provider's groups. Each needs a library choice and a test provider or directory to build against.
- Single sign-on for portal accounts through a client organization's own identity provider, built
  with a client that runs one.
- Live courier location, maps and handheld scanning at a stop, which need devices or a courier
  service to test with.
- A structured test directory with specimen requirements, once the maintainers decide which
  OpenBGA product keeps the test menu.
- Supply orders that repeat on a schedule for a client site.
- For assistant access: files sent to an assistant, a reply to a client that an assistant drafts and
  a person sends from the application, and assistants approved through the laboratory's identity
  provider instead of one person at a time.

## Not planned

| Left out | Why |
| --- | --- |
| Testing, results, corrected reports and critical-result notification | They stay in the laboratory's own systems. Lab Ops holds a reference, never a result |
| Method validation records, reagent lots and reagent inventory | They belong with the analytic data in the laboratory's LIS or LIMS, such as OpenBGA QM LIMS, which keeps reagent and standard lots |
| Chemical inventory, safety data sheet indexing and waste records | They belong in an environment, health and safety system. The plans themselves can be controlled documents |
| Leave, appraisal, pay, health and disciplinary records, and staff scheduling | They belong in a personnel system |
| HL7 or FHIR interfaces | The desk references records. The inbound API receives links and quality records, and gives the status of nonconformances and of supply orders and pickups, to the OpenBGA products and to a relay the laboratory runs |
| Sales pipeline and quotes, invoicing and payments, payroll timesheets | A laboratory's work with its clients is service to existing accounts, and billing and payroll stay in their own systems. Lab Ops records staff time on tickets |
| Telephony and text messages | Calls are logged by hand. Automated texts raise consent rules that need their own design |
| AI features inside the application, where it would call a model to draft, summarize, sort or decide | Not asked for by evidence, and they add a data processor the laboratory did not choose. Assistant access is a different thing: the application calls no model, and the laboratory chooses which assistant, if any, may connect |
| Signing, deciding or reviewing through an assistant | A sign-off, an approval, a complaint review and a closing are a person's acts in the application, with the password typed there. No look-up or desk action reaches them |
| A workflow engine with drawn statuses, transitions or scripts | Each record type has the few statuses its rules need. Routing rules and approval steps are fixed mechanisms: the laboratory chooses among the events, tests and actions the product has, sets who decides, for which tickets, in what order and within what time, and draws no statuses, transitions or scripts. A rule's change starts no other rule |
| Hosting, backups, network controls and physical safeguards | They belong to whoever deploys. See [operations](operations.md) |

## Open decisions

Each changes the order or a design. Until the maintainers decide, the default applies.

| # | Decision | Default applied |
| --- | --- | --- |
| 1 | How far the product goes into quality records for the whole laboratory, beyond those that touch clients | Decided 2026-12-01: further. Full CAPA, internal audits, document control with read acknowledgement, signatures and record history were prioritized before an inbound API for the other OpenBGA products. The other quality records keep the order on this page |
| 2 | Who approves controlled documents | An approver designation per document type. Controlled documents show the recorded laboratory's director for reference, or name the original laboratory with its director for Whole organization. The laboratory decides who qualifies |
| 3 | What a sign-off asks for, and what the product says about signatures | The username and password are typed at each signing, and an authenticator code where the laboratory requires one for signing. A signing PIN apart from the password, as OpenBGA QM LIMS uses, is not planned unless the maintainers choose it. Counsel reads the wording under that item before a stable release |
| 4 | Whether a preset may carry a rule's elements or periods when it names its source (competency elements and timing, privacy request periods, training intervals) | No. The laboratory enters them |
| 5 | Patient information in quality and privacy records, and through the API | Reference an order or a ticket and warn on the form. Privacy and incident records are restricted. Quality records refuse person-level links. The API returns no patient-marked value or person-level key, and accepts person-level links on tickets only from a system the administrator allows |
| 6 | Whether the application ever disposes of records | Nothing is deleted. The retention item lists and holds only |
| 7 | Starting values for sign-out and passwords | 30 minutes without activity and 12 hours overall; 15 characters, or 8 with a required second factor |
| 8 | Which reads are recorded | Ticket, history and form detail opens, file downloads, patient-marked answers shown, and exports. Not each row of a list |
| 9 | Which inbound email route to use | Choose either a signed SendGrid webhook or a dedicated POP3 mailbox with independent sender verification. The laboratory enables one route at a time |
| 10 | Whether a CAPA is a record of its own or the nonconformance grows into one | A record of its own, linked to one or more nonconformances, so that one CAPA can answer several problems and a preventive action needs no nonconformance |
| 11 | Whether a signer may sign work they wrote or did | Refused by default for document approval, CAPA plan approval and closing, action verification and audit reports, and turned off for a kind of signature only with a reason. The CAPA owner and the person who did an action remain subject to the checks on those roles |
| 12 | Which OpenBGA product keeps deviations and CAPA for work done in OpenBGA QM LIMS | Lab Ops keeps nonconformances and CAPA. QM LIMS keeps its out-of-specification investigations and impact assessments and opens or references Lab Ops records through the API. QM LIMS lists deviation and CAPA records of its own as later work, which would duplicate these; the maintainers of both products decide |
| 13 | Which OpenBGA product takes bottle kit orders from environmental clients | Lab Ops, as a ticket form on the laboratory's catalog, which OpenBGA Environmental LIMS reads and references through the API. Environmental LIMS lists a bottle catalog and kit orders as later work of its own; the maintainers of both products decide |
| 14 | Who may see counts of tickets in restricted categories, in trend rules and summaries | Decided 2026-12-11. Exclude restricted tickets from all trend counts for every role |
| 15 | Whether the person working a ticket may decide an approval step on it | Yes, when the step names them: the staff who work a specimen decide most add-on tests. Only the person who raised a ticket with no client organization is refused. A laboratory that wants the two apart names approvers who do not work the tickets |
| 16 | Whether an approval step may ever be decided by time passing | No. A step past its time stays waiting, its approvers are reminded and a supervisor is told |
| 17 | Where requests that wait for a decision sit in the order | Ticket approvals, tasks and tracking presets followed assistant look-ups. Client organization approvals and signed staff decisions followed. Request and approval counts followed in Desk reports. |
| 18 | Where software validation records sit in the order, and what the module is called | Decided 2026-12-08. The module is Lab eVal. The five parts were built after document control and before ticket approvals. |
| 19 | Where the role dashboards sit in the order | Built after document control and before Lab eVal. |
| 23 | Where the staff shell, the tickets workspace and the nonconformance record's progress strip sit in the order | Built after the role dashboards and before Lab eVal |
| 24 | Whether a ticket shown beside the list is recorded as opened | Yes. The pane is the ticket's page, read by the same view, and writes the same access record. Moving the highlight through the list records nothing, as decision 8 has it for the rows of a list |
| 25 | What the tickets workspace changes for a person who has chosen nothing | Nothing. Tickets open on their own page, the single-key shortcuts are off, the list keeps the person's saved sort and the conversation stays latest first. The ticket beside the list and the shortcuts are settings each person saves. The maintainers can make the split what a new account starts with, or show the conversation oldest first with the entry form under it, once laboratories have used the workspace |
| 26 | Where the rules and multi-laboratory work sit in the order | Decided 2026-12-11. Ticket rules, decision tables, placement and the related address, access and calendar changes were built after the tickets workspace and ahead of Lab eVal. Approvers by rule and table followed approval steps by condition and in order. Quality records by performing laboratory followed the desk's placement, access and calendar changes. |
| 27 | What happens when several routing rules hold for one ticket | Decided 2026-12-11. The shared engine tries placement at intake first and stops at the first applicable placement with an active destination. Country precedes region or any, then category precedes group or any, then a choice-answer condition precedes no answer condition. Ordinary rules apply in order and a later rule can replace a value until an applied rule ends the pass. A decision table admits at most one match. |
| 28 | What routing to a region or to another laboratory means | A deployment serves one organization with one or more performing laboratories. The ticket records its country and region. Its team determines the laboratory at intake. A supervisor or current team lead can transfer work to another laboratory in the deployment with a reason. Transfer between deployments remains outside the scope. |
| 29 | Who receives a rule's notice and what it contains | A notice provides the ticket number and a sign-in link to eligible accounts with current access. The email-channel work defines any future category-specific mail content. |
| 30 | Whether an AI assistant may connect to the application | Decided 2026-12-09: yes, through a Model Context Protocol server that is off until the laboratory switches it on and acts as the signed-in person. The application still calls no model itself |
| 31 | Where assistant access sits in the order | Read-only access followed Lab eVal. Changes to existing tickets came next, followed by logging and raising tickets. |
| 32 | Patient information through an assistant | Off. Turned on for one assistant at a time after the laboratory records that an agreement covers it, for holders of the capability only, one value to a call. The inbound API keeps its own rule ([open decision](#open-decisions) 5). |
| 33 | Whether an assistant may change anything | Allow staff to log tickets, add notes and take tickets. Allow a portal account to raise tickets from its service menu and reply on its own tickets. Each action starts off and needs separate approval. Never a signature, a decision, a reply from staff to a client or a change of status |
| 34 | Whether a staff role reads every region | No. Supervisors and administrators follow the same location predicate as other staff. Every region is a separate, reviewable grant that also covers tickets without a region. |
| 35 | Whether earlier readers retain access after a transfer or country correction | Access follows the ticket's current region and laboratory. Readers who lose their only basis for access no longer see the ticket. Its change and access history is preserved. |
| 36 | Whether quality records are limited by performing laboratory | Records are labelled, filtered and counted by laboratory within one quality system. They retain the existing quality access rules. A ticket linked from a quality record keeps its own scope. |
| 37 | Whether help articles are controlled documents | No. An article has its own publish step and revision history. A laboratory that wants an approved, read-acknowledged text links the article to an **Instruction for clients** document. |
| 38 | What the identity provider may change through provisioning | It may list, create, rename and deactivate staff accounts linked to its issuer. It never grants or removes a role, a capability, a team or a region, never reactivates an account and never reaches a portal account. |
| 39 | What a courier route and its stop records hold about samples | Counts of containers, the handling requested and the condition observed. Nothing about an individual specimen or patient, which stays in the laboratory information system. |
| 40 | Whether Lab eVal ships software categories, deliverable profiles, assessment questions, requirement lists or control lists | No. The laboratory defines its own, as it does the risk scale. Whether to offer optional examples, such as categories named after an industry guide, waits for the maintainers. |

## Sources

Regulatory texts are United States federal sources unless a row names another. They explain why an
item exists. They do not say what a particular laboratory must do. Each laboratory identifies the
rules, accreditation and contracts that apply to it.

| Source | Read | Note |
| --- | --- | --- |
| Consortium for Service Innovation, [KCS v6 Practices Guide](https://library.serviceinnovation.org/KCS/KCS_v6/KCS_v6_Practices_Guide), techniques 3.1, 3.3, 5.11 and 5.12 | 2026-12-17 | Practitioners' method for searching and linking articles while handling requests and for self-service. Read in the guide's section overview. The article states it describes are not copied; Lab Ops keeps Draft, Published and Retired |
| US CMS, [2024 laboratory deficiencies](https://www.cms.gov/regulations-and-guidance/legislation/clia/downloads/cliatopten.pdf), D5209 | 2026-12-26 | CMS reported 778 laboratories with this finding. It covers written competency policies and whether laboratories follow them. The count does not identify the cause. |
| WHO, [Internal audit programme](https://extranet.who.int/lqsi/sites/default/files/attachedfiles/LQMS%209-1%209-3%20to%209-6%20Internal%20Audit.pdf#page=6), §9-4 | 2026-12-26 | International guidance on preparing a checklist from applicable standards and recording findings. Reusing a version is a product choice. |
| [EU GMP Annex 11](https://health.ec.europa.eu/document/download/8d305550-dd22-4dad-8463-2ddb4a1345f1_en#page=3), 2011, §§4.1–4.4 and [US FDA software assurance guidance](https://www.fda.gov/media/188844/download), February 2026 | 2026-12-26 | Annex 11 links user requirements to risk and calls for traceability over the life of a system. FDA discusses assurance based on risk for medical device manufacturers. Lab eVal leaves the choice of deliverables and evidence to the laboratory. |
| CMS, [What do I need to do to assess personnel competency?](https://www.cms.gov/Regulations-and-Guidance/Legislation/CLIA/Downloads/CLIA_CompBrochure_508.pdf), CLIA brochure, revised May 2025, with 42 CFR [§493.1413](https://www.law.cornell.edu/cfr/text/42/493.1413) and [§493.1451](https://www.law.cornell.edu/cfr/text/42/493.1451) | 2026-12-17 | Six procedures for each test, assessment twice in the first year of testing and yearly after, assessors who meet the technical consultant, technical supervisor or general supervisor qualifications, and written delegation. Training and personnel evaluations are not competency assessments. Guidance, not a rule; accreditation bodies can ask for more |
| ISO 15189:2022 §§6.2.2, 6.2.3, 7.2.2, 7.2.5, 8.8.2 and 8.8.3, in the [PJLA working document](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) (revised October 2025) | 2026-12-17 | Competence and authorization, information for users, sample transportation, quality indicators and internal audits. The licensed text was not read, so clause numbers can differ |
| ISO 19011:2018, Guidelines for auditing management systems, §6.3.4 | 2026-12-17 | Checklists among the documents an audit team prepares. Read in secondary copies of the clause; a newer edition may number it differently |
| [RFC 7643](https://www.rfc-editor.org/rfc/rfc7643.html) and [RFC 7644](https://www.rfc-editor.org/rfc/rfc7644.html), System for Cross-domain Identity Management, and public documentation of identity providers' provisioning clients | 2026-12-17 | Read for the user resource, filtering by user name, deactivation by setting active to false and bearer tokens. The providers are not named here. Synthetic requests can test the server without a provider account |
| Ethnologue, [Ethnologue 200](https://www.ethnologue.com/insights/ethnologue200/), 2026 edition | 2026-12-13 | The most widely spoken languages by total speakers, first and second language together. The multiple languages item takes the first ten. |
| UK Health and Safety Executive, [Shift handover](https://www.hse.gov.uk/Humanfactors/topics/shift-handover.htm) | 2026-12-12 | General workplace guidance on two-way communication, written logs and checks by incoming staff. Acknowledging a ticket note is a product choice. |
| Norman Regional, [Client lab supply form](https://www.normanregional.com/documents/Client_Supply_Form_2019.pdf), and ARUP Laboratories, [client supply ordering](https://www.aruplab.com/testing/resources/esupply) | 2026-12-12 | The form has a backorder column for individual items. The online service identifies backordered items and shows pending orders. |
| WHO, [Measuring laboratory client satisfaction](https://extranet.who.int/lqsi/content/measure-satisfaction-clients-laboratory), and Barnsley and Rotherham Integrated Laboratory Services, [Community user satisfaction survey](https://www.barnsleyhospital.nhs.uk/sites/default/files/2023-07/Community-User-Satisfaction-Survey-Report-2021.pdf), 2021, page 6 | 2026-12-12 | WHO describes gathering feedback directly. The survey reports responses about courier service. Asking one question in the portal at resolution is a product choice. |
| WHO, [Laboratory supplies and stock levels](https://extranet.who.int/lqsi/content/make-inventory-all-supplies-their-specifications-and-suppliers) | 2026-12-12 | Guidance on recording stock by item and choosing minimum quantities. The stock count covers client supplies only. |
| Maidstone and Tunbridge Wells NHS Trust, [Pathology quality manual](https://www.mtw.nhs.uk/wp-content/uploads/2024/03/Pathology-Quality-Manual.pdf), version 1.8, January 2024, section 16 | 2026-12-12 | One laboratory's use of a risk register to review progress and the effect of actions. Its local scores and review schedule stay local. |
| US [42 CFR §493.1242(a)](https://www.law.cornell.edu/cfr/text/42/493.1242) | 2026-12-12 | Background for recording scheduled pickups and missed windows. Each laboratory defines its own policies. The desk records appointments and leaves routing of couriers and custody to the laboratory. |
| US [42 CFR §493.1105](https://www.law.cornell.edu/cfr/text/42/493.1105), [45 CFR §164.316(b)](https://www.law.cornell.edu/cfr/text/45/164.316) and [§164.530(j)](https://www.law.cornell.edu/cfr/text/45/164.530) | 2026-12-12 | Minimum periods vary by record type. The six years for documentation required by the cited privacy and security rules run from creation or the last effective date, whichever is later. The laboratory chooses its own review periods and checks individual requirements. |
| Ticket copies in the United States, [42 CFR §493.1773(b)(5) and (c)](https://www.law.cornell.edu/cfr/text/42/493.1773) and [45 CFR §164.524(a) and (c)(2)](https://www.law.cornell.edu/cfr/text/45/164.524) | 2026-12-12 | Inspection records and choices of format for access requests. The laboratory determines applicability, scope and the copy it can release. See also the [published 2026 rule and its dates](https://www.federalregister.gov/d/2026-23429). |
| [PJLA assessment material for ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) §§7.6.4 and 7.8 | 2026-12-12 | Background for keeping separate records of limited service and continuity exercises. The laboratory sets its plans and decides when to exercise them. |
| PJLA assessment material for [ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) §§6.7.1 and 6.8 and [ISO/IEC 17025:2017](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) §§6.6 and 7.1 | 2026-12-12 | Background for supplier evaluations, agreed terms and review records. The laboratory decides the scope and timing of reviews. |
| US [42 CFR §493.1242(c)](https://www.law.cornell.edu/cfr/text/42/493.1242) and [45 CFR §164.308(b)](https://www.law.cornell.edu/cfr/text/45/164.308) and [§164.504(e)](https://www.law.cornell.edu/cfr/text/45/164.504) | 2026-12-12 | Background for referral laboratory records and written business associate arrangements. Recording a number or a file does not establish eligibility or legal adequacy. |
| Equipment records under US 42 CFR [§493.1254](https://www.law.cornell.edu/cfr/text/42/493.1254) and [§493.1255](https://www.law.cornell.edu/cfr/text/42/493.1255), and PJLA assessment material for [ISO/IEC 17025:2017](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) §6.4.13 and [ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) §6.4.7 | 2026-12-12 | Background for the register and its event history. The laboratory sets dates and decides what other records to keep. |
| Scheduled checks under US 42 CFR [§493.1254(a)](https://www.law.cornell.edu/cfr/text/42/493.1254) and [§493.1252(b)](https://www.law.cornell.edu/cfr/text/42/493.1252) | 2026-12-12 | Background for documenting recurring checks. The laboratory chooses the duties, frequency and acceptance criteria. |
| Impartiality and confidentiality in PJLA assessment material for [ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) §§4.1 and 4.2.3 and [ISO/IEC 17025:2017](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) §§4.1 and 4.2 | 2026-12-12 | Background for staff declarations. The laboratory chooses the wording, repeat interval and how to handle a disclosed interest. |
| United States federal regulations, 21 CFR [§58.81(a)](https://www.law.cornell.edu/cfr/text/21/58.81) and [§211.100(b)](https://www.law.cornell.edu/cfr/text/21/211.100), and [PJLA assessment material for ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) §5.5 c) | 2026-12-12 | Background for authorizing changes, recording reasons for deviations and considering the effect of changes. Each laboratory determines which requirements apply. |
| [42 CFR Part 493 Subpart M](https://www.law.cornell.edu/cfr/text/42/part-493/subpart-M), [21 CFR §58.29(b)](https://www.law.cornell.edu/cfr/text/21/58.29) and the [PJLA assessment checklist](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) for ISO 15189:2022 §6.2.5 | 2026-12-12 | Background for recording qualifications and current position descriptions. The laboratory decides what to record and how to verify it. |
| [PJLA assessment checklist](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf), ISO/IEC 17025:2017 §§7.1.1 and 7.1.5, and the [New York State ELAP checklist](https://www.wadsworth.org/sites/default/files/WebDoc/NYSELAP_QSChecklist_Final_11222023.pdf), TNI 2016 Volume 1 Module 2 §4.5 | 2026-12-11 | Background for customer agreement to work by an external provider and communication of changed arrangements. Each laboratory decides when to request a decision and whose approval to accept. |
| [45 CFR Part 164](https://www.ecfr.gov/current/title-45/part-164), HIPAA Security, Breach Notification and Privacy Rules | 2026-11-18 | eCFR text as of 2026-11-16. "Required" and "addressable" are the rule's own labels; an addressable specification is assessed, then implemented or the reason documented (§164.306(d)(3)) |
| [90 FR 898](https://www.federalregister.gov/d/2024-30983), proposed changes to the HIPAA Security Rule (2025-01-06, RIN 0945-AA22) | 2026-11-18 | A proposal, not in force. The [Unified Agenda](https://www.reginfo.gov/public/do/eAgendaViewRule?pubId=202510&RIN=0945-AA22) lists it as a long-term action with final action in July 2027 |
| Privacy records: [45 CFR Part 164](https://www.ecfr.gov/current/title-45/subtitle-A/subchapter-C/part-164), §§164.308(a)(6)(ii), 164.402–414, 164.514(h), 164.522, 164.524, 164.526, 164.528 and 164.530(d), (j) | 2026-12-11 | United States federal sources for incident response, assessment, notices, verification and privacy request records. See [Safeguards](safeguards.md) for what the application records |
| [91 FR 74848](https://www.federalregister.gov/d/2026-23429), HIPAA Privacy Rule final rule (United States, 2026-11-19) | Published text checked 2026-12-11 | See Dates in the published rule and its changes to §164.524. Lab Ops ships no response periods |
| [OCR Cybersecurity Newsletter, January 2017](https://www.hhs.gov/sites/default/files/january-2017-cyber-newsletter.pdf), audit controls | 2026-11-18 | Guidance |
| [NIST SP 800-66 Rev. 2](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-66r2.pdf) (February 2024) and [NIST SP 800-63B-4](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-63B-4.pdf) (July 2025) | 2026-11-18; SP 800-63B-4 §2.2.3, §5.1, §5.2 and its usability guidance on timeouts again on 2026-11-21; §3.1.1.2 (password verifiers), §3.2.2 (rate limiting), §4.3 (compromised authenticators), §4.5 and §4.6 (invalidation and notifications) on 2026-11-23; §2.2.3, §4.1.2.1 (binding an additional authenticator) and §5.2 (reauthentication) on 2026-11-24 | Recommendations, not HIPAA requirements |
| [45 CFR §84.84](https://www.ecfr.gov/current/title-45/section-84.84), accessibility of web content under Section 504 | 2026-11-18 | Applies to recipients of HHS funding |
| Management review in [PJLA’s assessment material for ISO/IEC 17025:2017](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) and [ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf), §8.9 in both | 2026-12-12 | Background for recording what management reviewed, decisions and action items. Each laboratory sets its own review schedule and agenda. |
| External assessments and proficiency events, United States federal regulations, 42 CFR [§493.1773](https://www.law.cornell.edu/cfr/text/42/493.1773), [§493.1816](https://www.law.cornell.edu/cfr/text/42/493.1816), [§493.801](https://www.law.cornell.edu/cfr/text/42/493.801), [§493.803](https://www.law.cornell.edu/cfr/text/42/493.803) and [§493.1236](https://www.law.cornell.edu/cfr/text/42/493.1236) | 2026-12-12 | Background on assessment records, corrective work, attestations and evaluations. Each external program supplies its own requirements and results. |
| Quality indicators, United States federal regulations, 42 CFR [§493.1239](https://www.law.cornell.edu/cfr/text/42/493.1239), [§493.1249](https://www.law.cornell.edu/cfr/text/42/493.1249), [§493.1289](https://www.law.cornell.edu/cfr/text/42/493.1289) and [§493.1299](https://www.law.cornell.edu/cfr/text/42/493.1299), and [PJLA assessment material for ISO 15189:2022](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) §§5.5 d) and 8.8.2 | 2026-12-12 | Background on documenting assessment and reviewing quality indicators. The laboratory chooses its own measures, targets and intervals. |
| [42 CFR Part 493](https://www.ecfr.gov/current/title-42/part-493), CLIA | 2026-11-17 and 2026-11-18; §493.1105, §493.1239, §493.1251, §493.1282 and §493.1289 again on 2026-12-01; §493.1289 again on 2026-12-04; §493.1239 again on 2026-12-04, in Cornell LII's copy | Applies to laboratories that test human specimens |
| [CMS State Operations Manual, Appendix C](https://www.cms.gov/regulations-and-guidance/guidance/manuals/downloads/som107ap_c_lab.pdf), Rev. 236 (2026-01-23) | 2026-11-17 | Guidance for surveyors |
| [29 CFR §1910.1030](https://www.ecfr.gov/current/title-29/section-1910.1030), [49 CFR §172.704](https://www.ecfr.gov/current/title-49/section-172.704), [21 CFR Part 11](https://www.ecfr.gov/current/title-21/part-11), [Part 58](https://www.ecfr.gov/current/title-21/part-58), [Part 211](https://www.ecfr.gov/current/title-21/part-211), and [40 CFR Part 792](https://www.ecfr.gov/current/title-40/part-792) and [Part 160](https://www.ecfr.gov/current/title-40/part-160) | 2026-11-17 and 2026-11-18; Part 11, §58.29, §58.35, §58.81, §211.22, §211.25, §211.100, §211.180 and §211.192, and 40 CFR §792.35, §792.81 and §160.35 on 2026-12-01, in the eCFR and for some sections in Cornell LII's copy; §58.35 and 40 CFR §792.35 and §160.35 again on 2026-12-06, in Cornell LII's copy | Each applies only to the activities it names |
| ISO 15189:2022, ISO/IEC 17025:2017 and TNI 2016 Volume 1 Module 2 | 2026-11-17 and 2026-11-18; clauses on documents, records, risks, corrective action, preventive action and internal audits again on 2026-12-01 | Read in public final drafts and in accreditation bodies' assessment material, on 2026-12-01 the PAB and EAS checklists for ISO/IEC 17025:2017, the NATA worksheet and PJLA checklist for ISO 15189:2022 and the PJLA checklist for TNI 2016. The licensed texts were not read, so clause numbers can differ |
| [21 CFR Part 820](https://www.ecfr.gov/current/title-21/part-820), the Quality Management System Regulation, and its final rule [89 FR 7496](https://www.federalregister.gov/d/2024-01709) (2024-02-02) | 2026-12-01 | In force from 2026-02-02 for device manufacturers. It brings in ISO 13485:2016, whose text was not read; its clause numbers are those the rule's preamble gives (comments 20 and 55) |
| FDA guidance: [Quality Systems Approach to Pharmaceutical CGMP Regulations](https://www.fda.gov/media/71023/download) (September 2006), [ICH Q10 Pharmaceutical Quality System](https://www.fda.gov/media/71553/download) (April 2009), [ICH Q9(R1) Quality Risk Management](https://www.fda.gov/media/167721/download) (May 2023), [Investigating Out-of-Specification Test Results, Revision 1](https://www.fda.gov/media/158416/download) (May 2022) and [CPG Sec. 130.300](https://www.fda.gov/regulatory-information/search-fda-guidance-documents/cpg-sec-130300-fda-access-results-quality-assurance-program-audits-and-inspections) (2007) | 2026-12-01; ICH Q10 §3.2.2 again on 2026-12-04 and §3.2.4 on 2026-12-05, in ICH's own copy; the Quality Systems Approach §IV.D.2 again on 2026-12-06 | Guidance, not binding |
| FDA guidance on electronic records: [Part 11, Scope and Application](https://www.fda.gov/regulatory-information/search-fda-guidance-documents/part-11-electronic-records-electronic-signatures-scope-and-application) (2003), [Data Integrity and Compliance With Drug CGMP, Questions and Answers](https://www.fda.gov/media/119267/download) (December 2018) and [Electronic Systems, Electronic Records, and Electronic Signatures in Clinical Investigations, Questions and Answers](https://www.fda.gov/media/166215/download) (October 2024) | 2026-12-01 | Guidance, not binding. The Scope and Application guidance was read in FDA's summary page only |
| Rules and standards on requests, referral and amended reports: 42 CFR [§493.1241](https://www.law.cornell.edu/cfr/text/42/493.1241), [§493.1242](https://www.law.cornell.edu/cfr/text/42/493.1242) and [§493.1291](https://www.law.cornell.edu/cfr/text/42/493.1291); ISO/IEC 17025:2017 §7.1 and §7.8.8; ISO 15189:2022 §6.7, §6.8, §7.2 and §7.4.1.8; TNI 2016 Volume 1 Module 2 §4.4 and §4.5 | 2026-12-07 | The CFR sections in Cornell LII's copy, because the eCFR did not answer. The standards in accreditation bodies' checklists that restate them: the [PJLA working document](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) and the [NATA worksheet](https://nata.com.au/files/2021/05/ISO-IEC-17025_assessment_worksheet.pdf) for ISO/IEC 17025:2017, the [PJLA checklist](https://www.pjlabs.mx/downloads/LF-56-15189-11.pdf) for ISO 15189:2022 and the [New York State checklist](https://www.wadsworth.org/sites/default/files/WebDoc/NYSELAP_QSChecklist_Final_11222023.pdf) for TNI 2016. The licensed texts were not read, so clause numbers can differ |
| [WHO Technical Report Series 1052, Annex 4](https://cdn.who.int/media/docs/default-source/medicines/norms-and-standards/guidelines/quality-control/trs1052_annex4.pdf), good practices for pharmaceutical quality control laboratories (2024) | 2026-12-07 | Guidance. The test request form, the review of a request before testing and its record |
| Published accounts of referred test review, in the Journal of Applied Laboratory Medicine ([review by pathologists in training](https://academic.oup.com/jalm/article/11/4/832/8512153); [governance of referred testing and new test requests](https://academic.oup.com/jalm/article/10/1/4/7931444)), a study of [restricted send-out tests](https://pmc.ncbi.nlm.nih.gov/articles/PMC4344785/), and Clinical Laboratory News on [unlisted orders](https://myadlm.org/cln/articles/2025/marchapril/miscellaneous-methods-to-manage-the-miscellaneous) and on [declining send-outs](https://myadlm.org/cln/articles/2019/october/how-to-say-no-to-sendouts) | 2026-12-07 | What single laboratories did, not rules. Read for who approved, what made a request need review, the outcomes and the counts kept. In the first, 35% of 1,597 reviewed requests were cancelled |
| A [five-year study of add-on testing](https://pmc.ncbi.nlm.nih.gov/articles/PMC4458334/) and a [survey of revised pathology reports](https://academic.oup.com/ajcp/article/155/4/553/5903110) in the American Journal of Clinical Pathology | 2026-12-07 | Add-on tests were checked for specimen type, stability and volume by the staff who work the specimen. Of 172 respondents, about half saw no consistent notice to the provider of a revised report |
| Procedures and forms that laboratories publish: a [model practice for changing a test menu](https://aphl.org/docs/default-source/technical/phl-model-practices-qms18-process-management.pdf?sfvrsn=f6ab6514_1) from the Association of Public Health Laboratories, the [sample submission procedures](https://www.epa.gov/sites/default/files/2019-10/documents/sample-submission-procedures-rev15.pdf) of an EPA regional laboratory, and request forms and service terms of hospital, university, core facility and commercial laboratories | 2026-12-07 | Examples of practice. Read for the fields a request asks, who reviews it, what is agreed before work starts and what happens when the work changes. The individual forms are not listed |
| Public documentation of eight service desk products and four laboratory request and quality systems | 2026-12-07 | Read for how each records an approval, chooses approvers, handles a decline and a later change, and how much an administrator sets. Not named here, since this page describes no other product; the maintainers' research notes list them. Several pages could not be opened and were not relied on |
| [OWASP API Security Top 10, 2023](https://api-security.owasp.org/editions/2023/en/0x11-t10), [RFC 6750](https://www.rfc-editor.org/rfc/rfc6750.html) and the Internet-Draft [draft-ietf-httpapi-idempotency-key-header-09](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) | 2026-12-01 | Recommendations and a draft that is not yet a standard. Read the draft again before building |
| For Lab eVal: [FDA, Computer Software Assurance for Production and Quality Management System Software](https://www.fda.gov/regulatory-information/search-fda-guidance-documents/computer-software-assurance-production-and-quality-management-system-software) (final, 2026-02-03, in place of the final guidance of 2025-09-24) | 2026-12-08 | Guidance, not binding, written for medical device production and quality system software; for other laboratories an example of a risk-based approach. It replaces section 6 of General Principles of Software Validation (2002) |
| For Lab eVal: ISO/IEC 17025:2017 §7.11 and §6.4.13, ISO 15189:2022 §7.6, ISO 13485:2016 §4.1.6, TNI 2016 Volume 1 Module 2, [42 CFR §493.1291](https://www.ecfr.gov/current/title-42/section-493.1291) and 21 CFR §11.10 | 2026-12-08 | The standards in secondary reproductions and handbooks, among them the [Eurolab Handbook](https://aphl.org/docs/default-source/food-safety/human-and-animal-food-testing/eurolab-handbook-iso-iec-17025-2017.pdf); the licensed texts were not read, so clause numbers can differ. TNI has a draft of Module 2 (2026-05-14) built on ISO/IEC 17025:2017, not adopted. The CAP checklist items on testing after changes, interfaces and autoverification were read in secondary sources from older editions, and their numbers and intervals are not relied on |
| For Lab eVal, outside the United States: [EU GMP Annex 11](https://health.ec.europa.eu/medicinal-products/eudralex/eudralex-volume-4_en) (2011), [PIC/S PI 041-1](https://picscheme.org/docview/4234) (2021), [OECD GLP Advisory Document No. 17](https://www.oecd.org/en/topics/sub-issues/testing-of-chemicals/good-laboratory-practice-and-compliance-monitoring.html) (2016) with its supplement on cloud computing (2023), and ISPE GAMP 5, Second Edition (2022) | 2026-12-08 | Annex 11 is the 2011 text, in force; section numbers are from that text and were not read again. A revised Annex 11 and a new Annex 22 on AI were consulted on in 2025 and were not found published: a proposal, not in force. GAMP 5 is an industry guide, read in summaries only |
| For Lab eVal, published accounts of software validation in practice: summaries of FDA warning letters and of ISO/IEC 17025 nonconformities, consultants' and suppliers' descriptions of validating releases of hosted software, the OMCL guideline on validation of computerised systems ([EDQM](https://www.edqm.eu/en/quality-management-qm-documents), 2018), and public documentation of digital validation products | 2026-12-08 | Secondary sources, read for what goes wrong and what laboratories record: unvalidated spreadsheets and instrument software, upgrades and supplier releases with no assessment, requirements with no test, no inventory and no periodic review. No ranked figures from accreditation bodies were found. The products are not named here, since this page describes no other product |
| For the Lab eVal extensions: validation plans, system assessments, requirement and control specifications, reports and a change procedure from six validation projects for laboratory systems, 2016 to 2026 | 2026-12-18 | Working documents, not public, read for what each project produced and tracked. Most predate 2020 and the requirement spreadsheets were sampled. Organizations and systems are not named. Annex 11 §1, §4.1, §4.2, §4.4, §10 and §11 and 21 CFR §11.1, §11.10, §11.50 and §11.300 were read again on 2026-12-18. ISO/IEC 17025:2017 §7.11.2 was checked in assessment material only |
| For the dashboards: ISO/IEC 17025:2017 §7.9, §8.3, §8.7, §8.8 and §8.9.2, and ISO 15189:2022 §7.7, §8.3, §8.7, §8.8 and §8.9 | 2026-12-09 | Read in the [PJLA working document](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) for ISO/IEC 17025:2017 and the [NATA worksheet](https://nata.com.au/files/2023/06/15189-Assessment-Worksheet-2022.pdf) for ISO 15189:2022. The licensed texts were not read, so clause numbers can differ |
| ISO 10002:2018, Guidelines for complaints handling in organizations, §8.2 | 2026-12-17 | The clause title, analysis and evaluation of complaints, read in the contents of the [public sample](https://cdn.standards.iteh.ai/samples/71580/6db527fdda0a42ac8f597ffd406e3509/ISO-10002-2018.pdf). The sample does not include the clause text. Guidance, not a requirement |
| For the dashboards: ISO 10002:2018, Guidelines for complaints handling in organizations, §7.3 and §8.4 and its annex on performance | 2026-12-09 | Read in the [public sample](https://cdn.standards.iteh.ai/samples/71580/6db527fdda0a42ac8f597ffd406e3509/ISO-10002-2018.pdf) and in secondary summaries; the licensed text was not read. Guidance, not a requirement |
| For the dashboards: HDI SupportWorld, [Why Most Service Desk Metrics Fail](https://www.thinkhdi.com/library/supportworld/2026/why-most-service-desk-metrics-fail) (2026) and [Metrics Matter for IT Support](https://www.thinkhdi.com/library/supportworld/2023/metrics-matter-for-it-support) (2023) | 2026-12-09 | Practitioners' definitions of backlog age, reopened tickets and first-contact resolution, read in excerpts. No targets are taken from them |
| For the dashboards: public documentation of service desk and quality management products | 2026-12-09 | Read for what each shows a person on signing in: their own work, unassigned and overdue work, tickets with no reply, the age of open work, and decisions and overdue actions in quality records. Not named here, since this page describes no other product |
| For the tickets workspace: [WCAG 2.2, Understanding success criterion 2.1.4, Character Key Shortcuts](https://www.w3.org/WAI/WCAG22/Understanding/character-key-shortcuts.html) (Level A) | 2026-12-10 | The criterion's text and intent. It is why single-key shortcuts are a setting that is off until chosen |
| For the tickets workspace and the nonconformance record: screens of service desk and issue-tracking products, seen in a library of interface screenshots | 2026-12-10 | Read for how the queues, the list, the open ticket and the reply box are arranged, and where a record's sections and properties sit. Not named here, since this page describes no other product |
| For the rules: public documentation of five service desk products on automation rules, assignment and approvals | 2026-12-11 | Read for their events, how conditions are grouped, the order rules run in, whether one rule starts another, loop limits, run logs, approval actions and how a large matrix is kept. Not named here, since this page describes no other product; the maintainers' research notes list them. The pages were read through summaries, and one product's pages and parts of another's could not be opened and were not relied on |
| For the rules: Aiken, Widom and Hellerstein, [Behavior of Database Production Rules: Termination, Confluence, and Observable Determinism](https://dl.acm.org/doi/10.1145/130283.130296), ACM SIGMOD 1992; Huang, Chaki, Bouguettaya and Lam, [A Survey on Conflict Detection in IoT-based Smart Homes](https://arxiv.org/abs/2310.04447) (2023) | 2026-12-11 | Research, not rules. The first gives conservative methods to check that a set of rules ends, reaches one final state and acts in one order; the second sorts the conflicts between trigger-action rules and how they are detected. Both read in their abstracts only |
| For the rules: hit policies of decision tables in the Object Management Group's [Decision Model and Notation](https://www.omg.org/spec/DMN) | 2026-12-11 | Read in two published summaries, not in the specification. Unique means at most one row matches and an overlap is an error; First takes the first row that matches, so the order of rows decides |
| For the rules: package index and repository pages of open-source rule and expression libraries for Python | 2026-12-11 | Read for licence, last release and whether each has nested condition groups and decision tables that refuse overlapping rows. None of those read had both, so the items plan an evaluator of the product's own. Not named here; the research notes list them |
| US [45 CFR §164.308(a)(5)(ii)(B)](https://www.law.cornell.edu/cfr/text/45/164.308), [ClamAV scanning](https://docs.clamav.net/manual/Usage/Scanning.html) and the [ClamD protocol](https://docs.clamav.net/manual/Usage/ClamdProtocol.html) | 2026-12-12 | Protection from malicious software is an addressable implementation specification. The deployment can stream stored files to its own scanner. The laboratory manages its scan limits, signature updates and response to quarantined files. |
| [Web Authentication Level 3](https://www.w3.org/TR/webauthn-3/), [django-allauth WebAuthn](https://docs.allauth.org/en/latest/mfa/webauthn.html) and [MFA settings](https://docs.allauth.org/en/latest/mfa/configuration.html) | 2026-12-12 | A person can choose a key for a second step or enroll a passkey for sign-in with user verification. The application keeps account creation with the laboratory. |
| [OpenID Connect Core 1.0](https://openid.net/specs/openid-connect-core-1_0.html), [Discovery](https://openid.net/specs/openid-connect-discovery-1_0.html), [RFC 9700](https://www.rfc-editor.org/rfc/rfc9700.html), [RFC 7636](https://www.rfc-editor.org/rfc/rfc7636.html) and the [PyJWT API](https://pyjwt.readthedocs.io/en/stable/api.html) | 2026-12-12 | Staff sign-in uses the authorization code flow with PKCE. The application verifies the ID token before looking up the linked issuer and subject. |
| The [Standard Webhooks specification](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md), [RFC 2104](https://www.rfc-editor.org/rfc/rfc2104.html) and the [OWASP guidance on approved destinations](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html) | 2026-12-12 | Each attempt signs a stable identifier, a fresh timestamp and the exact payload. The deployment supplies each HTTPS destination. Delivery follows no redirects. |
| [MCP tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tool annotations](https://modelcontextprotocol.io/specification/2026-07-28/schema), [OAuth scopes in RFC 6749 §3.3](https://www.rfc-editor.org/rfc/rfc6749.html#section-3.3) and the [IETF draft on idempotency keys](https://www.ietf.org/archive/id/draft-ietf-httpapi-idempotency-key-header-09.html) | 2026-12-12 | The server checks permissions independently of client confirmations and tool hints. The grant lists only approved scopes. The draft informs retry handling. An assistant passes the key as a tool argument. |
| For assistant access: the [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28), revision 2026-07-28, with its [changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its [security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices); [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html), [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) and the Internet-Drafts [draft-ietf-oauth-v2-1](https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/) and [draft-ietf-oauth-client-id-metadata-document](https://datatracker.ietf.org/doc/draft-ietf-oauth-client-id-metadata-document/) | 2026-12-09 | A specification that changes: the revision before it, 2025-11-25, opened with a handshake and kept sessions. The RFCs were read as the specification cites them, not in full. Read the current revision again before building |
| For assistant access: 45 CFR [§160.103](https://www.ecfr.gov/current/title-45/section-160.103), [§164.312](https://www.ecfr.gov/current/title-45/section-164.312), [§164.502](https://www.ecfr.gov/current/title-45/section-164.502), [§164.504](https://www.ecfr.gov/current/title-45/section-164.504) and [§164.514](https://www.ecfr.gov/current/title-45/section-164.514), plus [HHS business associate contract guidance](https://www.hhs.gov/hipaa/for-professionals/covered-entities/sample-business-associate-agreement-provisions/index.html) | 2026-12-11 | United States federal rules and guidance. The laboratory determines which rules apply and whether an agreement permits a particular disclosure |
| For regions and performing laboratories: an organization's account of its own request process, heard on 2026-12-11 | 2026-12-11 | One organization with laboratories in three regions described a copy of its request system for each region, the performing laboratory chosen by rule from the product line and the country with a manager's exception, laboratories that serve one region or all, and approvers that depend on the country, the product line and the kind of request. Not named here |
| For regions and performing laboratories: ISO/IEC 17025:2017 §4.2.1, §5.3, §5.4, §7.8.2.1, §7.11.3, §8.1.1 and §8.2.4 | 2026-12-11 | §7.1.1 is cited as read on 2026-12-07. Read in a [public copy of the text](https://law.resource.org/pub/us/cfr/ibr/inc/iec/iec.17025.2017.pdf), not ISO's own. The standard says nothing on which of a management system's activities are central and which belong to a site. ISO 15189:2022 was not read for this; UKAS's [LAB 61](https://www.ukas.com/wp-content/uploads/2025/06/LAB-61-Guidance-for-medical-laboratory-services-provided-as-part-of-a-network-or-multi-site-organisation.pdf) (May 2025), guidance on it for multi-site medical laboratories, was |
| For regions and performing laboratories: multi-site accreditation policies of three accreditation bodies, [UKAS GEN 1](https://www.ukas.com/wp-content/uploads/schedule_uploads/759164/GEN-1-General-Principles-for-the-Assessment-of-CABs-by-UKAS-1.pdf) Edition 4 (March 2025), Appendix C (United Kingdom), [IAS/ADM/100](https://www.iasonline.org/wp-content/uploads/2025/01/IAS_ADM_100-IAS-Integrated-Accreditation-20250109.pdf) (2025-01-09), §5 (United States), and NATA's [Accreditation of multi-site facilities](https://nata.com.au/files/2022/10/Accreditation-of-multi-site-facilities-effective-Jan-2023.pdf) (effective January 2023, Australia) | 2026-12-11 | Each body's own policy, binding only on the laboratories it accredits. A single management system; internal audits, management review, complaints and corrective action managed centrally; each site with its own scope; the allocation and transfer of work between locations documented. No policy of ILAC or EA for laboratories at several sites was found, nor a freely readable one from A2LA, ANAB or DAkkS |
| For regions and performing laboratories: [ISO 3166-1](https://www.iso.org/iso-3166-country-codes.html) and United Nations [M49](https://unstats.un.org/unsd/methodology/m49/) | 2026-12-11 | M49 groups countries for statistics. The organization defines its own service regions. The shipped country data comes from Unicode CLDR and is attributed in the [third-party notices](../THIRD_PARTY_NOTICES.md) |
| For regions and performing laboratories, on personal data read across borders: [Regulation (EU) 2016/679](https://eur-lex.europa.eu/eli/reg/2016/679/oj), Article 44, and [EDPB Guidelines 05/2021](https://www.edpb.europa.eu/system/files/documents/2023-02/edpb_guidelines_05-2021_interplay_between_the_application_of_art3-chapter_v_of_the_gdpr_v2_en_0.pdf), version 2.0 (2023-02-14), section 2.2 and examples 8 and 11 (European Union); China's Personal Information Protection Law, Articles 38 to 40, and the Cyberspace Administration's [provisions on cross-border data flows](http://www.cac.gov.cn/2024-03/22/c_1712776611775634.htm) (2024-03-22) | 2026-12-11 | Background for the distinction between regional application access and cross-border data processing. The study read Article 44 in an unofficial copy and the Chinese texts in translation. Examples 8 and 11 of the EDPB guidance discuss access by an employee and by a separate entity |
| For regions and performing laboratories: public documentation of five service desk products, five laboratory information systems and four quality management systems, and published accounts of joining regional copies of a system into one and of routing and approval tables | 2026-12-11 | Read for what each scopes by, whether the scope is a partition or a filter on what a role reads, how people who work across regions get access, how rules are ordered and tried, where time zones and holidays are set, and what passes the boundary: reports, exports, tokens, mentions and records with no scope. The service desk pages were mostly opened; several were read in search results only. The laboratory and quality systems were read mostly in brochures, and none said whether a sample carries both the site that sent it and the laboratory that tests it, nor how a document for the whole organization and one for a site are told apart. Not named here, since this page describes no other product |
| For regions and performing laboratories: PostgreSQL documentation, [Row Security Policies](https://www.postgresql.org/docs/current/ddl-rowsecurity.html), [CREATE POLICY](https://www.postgresql.org/docs/current/sql-createpolicy.html) and [CREATE VIEW](https://www.postgresql.org/docs/current/sql-createview.html) | 2026-12-11 | For the reporting views being explored. A table's owner, a superuser and a role with BYPASSRLS pass every policy, and a view applies its owner's policies unless created with `security_invoker` |
