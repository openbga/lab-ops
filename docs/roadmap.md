# OpenBGA Lab Ops roadmap

Built covers the current release. Next and Later give the planned order. Exploring covers ideas
still under consideration. Timing is open, and priorities can change as laboratories use Lab Ops.
Reviewed 2026-12-01.

See the [product scope](product.md) for current features and [workflows](workflows.md) for how
staff and clients use them.

## What the planned work claims

Lab Ops records actions and blocks steps taken out of order. Laboratory staff decide and sign
whether their software is fit for its intended use. Lab eVal records that work. Accreditation,
certification, compliance and validation are the laboratory's responsibility.

For laboratories subject to HIPAA, the roadmap includes safeguards for patient information.
Laboratories are responsible for risk analysis, policies, training, agreements, hosting, backups
and physical safeguards. Hosting and deployment fall outside this roadmap.

The laboratory sets intervals, approvers, deadlines and retention periods. Legal deadlines have
no default. Each proposal or rule still awaiting its effective date is identified.

The service desk works with all quality and privacy modules off. Switching a module off hides
its pages, menu entries and links and keeps its records.

## How work is taken from this list

Take the first ready item in Next, then Later. An item is ready when its dependencies are built
and it has no "Skip until" line. Those conditions need a maintainer or laboratory decision,
real-world input, new spending or access. If only part is waiting, "Leaves out" names that part and
its condition. Build the rest. Use the stated defaults in [open decisions](#open-decisions).

A Basis line names the rule, standard or guidance behind an item. Check the text again before
building. [Sources](#sources) gives references and the dates they were read.

Work is done when it runs in the public demo with synthetic data and has page help, tests and a
changelog entry. Use tests for unavailable demo dependencies such as a scheduler or mail route.
Large items can ship in useful parts. Keep the item in place with its remaining work until the
last part ships, then move it to Built in that same change.

## Built

| Area | What is in place |
| --- | --- |
| Client organizations | Organizations with sites and contacts, their identifiers in other systems, and a timeline for each client. Directories import from CSV files with a preview. An import takes its turn with other saves instead of failing: new organizations, changes to an organization's name, code or group, and changes to a site's code. An organization's account owner is checked as the person stands when the save or import is made |
| Client-services desk | Tickets are logged from a call, email, fax or visit, or raised in the portal. Teams, assignment, statuses and priorities, restricted categories, saved views and Find. Staff send client-visible replies, keep internal notes and log contacts, with files, and can assign several tickets at once. Complaints have a recorded decision and an independent supervisor's review. When an assignment, or a client's reply, happens at the same moment as the assignee's deactivation or removal from the team, the two wait for each other instead of failing. Each change holds the acting account until it commits, so ending a person's access (deactivation, a role, a capability, a team or a portal site) waits for what they are saving and refuses what they start afterwards. A ticket's page is read at one moment, so every form on it matches what it shows |
| Desk queue | A ticket opened from the queue keeps the order the queue showed for Previous, Next and a view saved from it. The way back to the queue, and the return after a change to several tickets, send only what the person chose, so the queue opens with their saved sort and page size as they stand. A saved view opens in its own order without changing the person's saved sort |
| Ticket forms | Forms per category with client, shared and staff-only fields, and an optional patient field behind a capability. Corrections take a reason. The portal has a service menu and "Request again". Supply orders come from the laboratory's catalog, and pickups are one-time |
| Links | Typed references to orders, samples, reports and other records in the laboratory's systems, and optional, masked person-level links. Attaching, removing, showing or hiding a ticket's link is a change to the ticket. A change sent from a page of the ticket opened before it, its link pages included, is refused (a correction of form details checks the fields it changes) |
| Service clocks | First-response and resolution targets by category and priority, on the laboratory's calendars. The clocks pause while the laboratory waits on the client |
| Client portal | Each portal account raises, follows and replies to tickets for its organization or its sites. A reply refused because the laboratory closed the ticket meanwhile is shown again to copy into a follow-up. A ticket's page is read at one moment, so its reply form always matches the conversation it shows |
| Notifications | Email notices of replies, status changes and assignments carry no ticket content, and staff can turn off their own. The account holder always gets a notice when a superuser marks their password as compromised or removes their authenticator app or recovery codes, and when an authenticator app is added, new recovery codes are issued or the app is removed on their own two-factor pages. Each names what changed, when and the laboratory's security contact, and carries no code, address or ticket content |
| Safeguards: access control and history | Roles and explicit capabilities for patient information, for access and audit review and for emergency access, checked on the server. Change history is attributed and append-only, and change events keep the request identifier. Person-level keys are masked, and each reveal is audited. Files are inspected and given checksums. The application uses HTTPS and a content security policy, and its logs carry no ticket content. Signed-in pages are marked not to be stored by the browser. A Security settings page lists what protects sign-in, sessions and patient information and who sets it. The laboratory's security and privacy contacts are on its profile. A [safeguards reference](safeguards.md) describes what the application does for each safeguard this page cites |
| Safeguards: access records and audit review | The application writes an access record each time a staff or client portal account opens a ticket, its audit history, its form details or its complaint forms, downloads a file, is shown a patient-marked answer or a person-level key, or is shown its entries on a client organization's timeline. The record has who, when, in which capacity, which record and the request identifier, and never what was shown. Access records are append-only and kept apart from the change history. Supervisors read them on the ticket's Who opened it page. An Audit review workspace is for holders of the review capability. They filter the change history, the access records and every account's sign-in history by person, ticket, client organization, action, dates and activity outside a business calendar's hours, and export them without values, reasons or what was shown. They also count, by person over a period, each account's sign-ins, failed or refused sign-ins, tickets opened, files downloaded, patient information shown, changes and how many fell outside business hours. Each count opens the rows it counted. Each page shown and each export is recorded, append-only. A signed review record covers each period reviewed: what was examined, the findings and follow-up, the reviewer's password entered again at signing, and a checksum of what was signed. It is never changed and is corrected by notes. The next review falls due at the interval the laboratory sets. An access report lists every account with who gave each role and capability, and the accounts unused for a period the laboratory sets. A signed access review records each grant as kept or to be removed. A capability given directly, and portal access, can have an optional last day, after which the grant gives nothing at every check. When the application deactivates an account, it records what the account held, who deactivated it, when and, from the Deactivate page, the reason. The database refuses to change that record |
| Safeguards: emergency access | Staff the laboratory names can, after giving a reason, reveal the patient information on one ticket, or open one restricted ticket outside their team to read it without changing it, for 60 minutes. A banner shows while it lasts. Supervisors and reviewers get email notices, the access records name the use, and someone else reviews each use |
| Safeguards: sign-in, passwords and sessions | Sign-in uses an authenticator app with recovery codes. An administrator can require it of every staff account, of chosen roles, of holders of the patient-information capability, of admin console accounts or of portal accounts. An account the rule covers sets one up at its next sign-in, before anything else. Passwords have at least 15 characters, or 8 where a second factor is required. Common or expected passwords are refused: a common password, a name of the laboratory, the application or the account with only digits, symbols, spaces or letter case changed, a repeat or a run. There are no composition rules and no periodic change, and each password form states the rule for its account. A superuser can mark a password someone else may know as compromised, with a reason. That ends the account's sessions and stops the password signing in on its own. A sign-in that also gave a second factor or an emailed code is held to choosing a new password. Any new password lifts the mark, and the marked one is refused. Failed sign-ins are limited, counted in the database so that every server process counts the same attempts. An administrator sets sign-out after a period without activity and after a longest session, for staff and for portal accounts, with a warning and Stay signed in. Deactivation and a new password end sessions at once, and a superuser can end a person's sessions from the account administration, with a reason. Each person sees on one page where they are signed in, with the browser and address each session reported, and can sign out the others. Each account's sign-ins, sign-outs and failed or refused sign-in attempts are kept in the database, append-only, and each person reads their own on a Sign-in history page. The password, and the second factor where the account has one, is asked for again before a change to an account, a role, the session limits, the second-factor rule or the confirmation before revealing, unless given in the last 5 minutes. Where an administrator turns it on, it is also asked before the first reveal of patient information in each session. The changes a person makes on their own two-factor pages produce audit events |
| Safeguards: typed text and stale saves | When a limit signs a person out, what they were typing is kept for 24 hours and given back in the same form when they sign in again in the same browser. This covers a ticket's reply, note or logged contact, a new ticket logged by staff (with its category, organization and ticket form), a portal reply, a new portal ticket, and a nonconformance form, including a form typed in the form dialog on its own page. A nonconformance form keeps the revision it was typed against, so its save is refused, with the typing kept, when the record changed since. An account page refuses a save when the account changed after the page was opened, and password changes save only the password |
| Platform | Page help on every page, announcements, laboratory certificates and a retention statement, What's new, and a synthetic demonstration. Each person's list layouts, page sizes, sidebar state and What's new visits are saved for their account and read for each page, so a change in one tab or on one workstation shows on the next page in the others. The limit of 300 saved preferences holds when two are added at the same moment |
| Dashboards: framework | The Dashboard is a set of dashboards at one address, one for each kind of work. A person who has more than one sees them as tabs. Each is declared once in the code with who sees it, the modules it needs and its rows in order, work first and then what is at risk. Each row names the list it opens and the filters it opens it with. A row is counted with one query over what that list shows, read through the same scope helpers, so the count on the dashboard and on the list agree at the moment of reading. One test checks this for every declared row, and another fixes the most database queries the dashboard may run. A row at zero is still shown, with no warning tone. A row that fails says it could not be counted while the rest of the page shows. The page is counted on each visit in one reading, never cached, and drawn on the server in one response. It shows the time of the count in the laboratory's time zone, and every figure is counted as at that moment. A module that is off has no row, and a person who may not open a list has no row for it. Rows count tickets and quality records and never show form answers, person-level keys or patient-marked values. Not built: the other dashboards (under Next); a chart, which no row of My work needs; dated work from the due lists, approval decisions and tasks, which join My work with those items; a dashboard builder, tiles each person arranges, figures pushed to the page as they change, export to business-intelligence tools, comparison between laboratories, forecasts, and first-contact resolution, which the desk does not record |
| Dashboards: My work | My work is the first dashboard, for every staff account. Its work rows are: my open tickets, with the overdue and due soon parts, the oldest measured from the latest assignment; waiting for our answer, where the client spoke last in a portal reply or a logged contact and the laboratory has neither replied nor reached the client since; unassigned in my teams; and my complaints with no decision recorded. Supervisors also see complaints awaiting their review, until Desk oversight takes it. Client services and account managers also see active organizations without an active contact. For each quality module that is on, a person sees their nonconformance actions and CAPA actions with the overdue part, documents to read, and findings of audits they are named on whose response is overdue. Each is its own row, so a person with every module on sees more than seven rows. At risk, tickets waiting on the client for more than the laboratory's number of days are listed (7 until an administrator changes it, from 1 to 90, with a reason, each change audited). The ticket list gained the filters Waiting for our answer, Waiting on client since before a date and complaints with no decision recorded. The findings list gained Mine, response overdue. Recently added organizations left the dashboard, and the client list keeps them. On the demonstration, each row that client services, technical and account manager accounts see has something to count for at least one of those accounts, and the supervisor account has complaints awaiting review |
| Quality records: nonconformances | An optional nonconformance and corrective action module, switched on by an administrator. A record has a source, severity, area and owner, five statuses, containment, root cause, the decision on reported results and the client notice, actions with a person and a due date, and an effectiveness check. A supervisor who is not the owner signs the closing (meaning Approved, with the password entered again). Reopening takes a reason and keeps every signed closing. A record can be opened from a complaint or linked to tickets. Lists show open, mine and overdue work, with monthly counts by source and area. Files: the owner or a supervisor adds a file with a description while the record is open. Files are inspected and given a checksum, never changed or deleted, and withdrawn by a supervisor with a reason. Every staff role downloads files (a withdrawn file, supervisors only). Each download is recorded and listed for supervisors on the record. Linked records: a nonconformance links the orders, samples, reports, lots and other records it concerns or that were reviewed for it, as typed references to records in the laboratory's systems, shared with the tickets that carry them. Each is marked involved, reviewed and not affected, reviewed and affected, or corrected or replacement. The owner or a supervisor adds them while the record is open and removes them with a reason. A patient, participant or donor is never linked, and the application and the database refuse it. The text on what was reviewed now says how the results were reviewed and the conclusion, and text written before stays as written. Nonconformances can be linked as related or as a recurrence of an earlier one, and the link is listed and recorded on both records. The list's search finds a record by a linked record's identifier. Not built: files on other kinds of record, which come with the items that build those records; a preview of files in the page; checking that a linked record exists in the other system; and the downloads of a quality record's files in the Audit review workspace, which lists the access records of tickets. Recalls, field corrections, reports to authorities and requests for corrective action sent to suppliers stay in the laboratory's or manufacturer's own quality system |
| Quality records: controlled documents | An optional controlled documents module, also switched on by an administrator. Procedures, policies, forms and external documents sit under the laboratory's own numbers. Each version is uploaded as a file with a change summary, sent for approval and approved with a signed sign-off by holders of the grant for its type. The approved version is given an effective date, which retires the version before it. Withdrawal and retirement take a reason, and nothing is deleted. Every staff role reads the current list and downloads the version in effect, and the laboratory director named on the profile is shown beside approvals. Review periods: a supervisor sets an optional review period for each document, with a reason. An approver of the document's type signs a review of the version in effect (meaning Reviewed, with the password entered again) as no change needed or revision needed, with a note. The next review is worked out from the version's effective date and its last review that found no change needed. A Review due view is on the document list. Every staff role can export a master list as CSV, of the documents the list's view shows, with each one's version in effect, effective date, approver and day of approval as signed, review period, last and next review, owner team and retirement day. Reading: for each new version, the supervisor who uploads it records once whether people need to read it (yes unless they say otherwise). The approver sees the answer and signs it with the version. A supervisor assigns documents for reading to teams, roles and people, and removes assignments with a reason. Each version is asked of everyone assigned from the day it takes effect. A version that needs no new reading is asked only of those who did not acknowledge the version before. Someone assigned later, joining an assigned team or given an assigned role later is asked too. Each person has a To read list. A version is acknowledged with a signed sign-off (meaning Acknowledged, with the password entered again) over its file's checksum. A request not acknowledged lapses, and is kept on record, when its version is no longer in effect. For each version, who has acknowledged, who has not and since when can be exported as CSV. Reading is never a condition for other work. Not built: a default review period for documents, an editor inside the application, line-by-line comparison of versions, parallel review routing and control of printed copies |
| Quality records: internal audits | An optional internal audits module, also switched on by an administrator. Audits (`AUD-000123`) have a scope as text, criteria, dates, the team responsible and its manager, and a lead auditor and auditors chosen from supervisors and holders of Can conduct internal audits, never the manager. Each auditor states that they do not audit their own work, with the reason where they belong to the team responsible. Each audit has a checklist. Each question is answered conforming, finding, observation or not examined, with a note. The statuses are Planned, In progress, Reported and Closed. Findings (`AUD-000123-F2`) have a class from the laboratory's own lists, the requirement, the evidence and a date for the response. A finding can be withdrawn before the report, with a reason. A nonconformance can be raised or a CAPA started from a finding, or an existing one linked, and it is listed on both records. An auditor or a supervisor who is not the manager closes each finding, recording what was carried out and how it was checked. A finding whose class needs corrective action closes only with a record linked. What was examined: while an audit is in progress, its auditors list what it examined, each with a note, and remove entries with a reason. The list covers tickets they may open (shown only to readers who may open them), nonconformances, CAPAs, controlled documents with the version in effect that day, and records in other systems, never a patient, participant or donor. Each such record's own page lists the audits that examined it. Files of what was examined are inspected and given a checksum, never changed or deleted. A supervisor can withdraw one with a reason at any time. Each download is recorded and listed for supervisors. Report: the lead auditor signs a report (meaning Approved, with the password entered again) that covers what was examined and the files. After that, the audit, its checklist and its findings no longer change. The manager acknowledges the report with a signed sign-off (meaning Acknowledged). Lists show audits and open, mine and overdue findings. Not built: checklist libraries and scoring for internal audits, audits of suppliers, audits by clients and cancelling a planned audit |
| Quality records: audit programme | An audit programme (`PRG-000123`) covers a period of up to three years that the laboratory sets, with its approach and its items. Items are the areas, processes and requirements it covers, each with how many audits fall due in the period, what that frequency takes into account and the reason. An item is removed with a reason and never deleted. A supervisor approves the programme with a signed sign-off (meaning Approved, the password entered again). Each approved revision is kept with what it signed, and any later change marks the programme as changed since approval. Audits are planned from approved items, and the plan opens from an item with its scope filled in. Coverage is worked out on each reading: each item's parts of the period as audited, in progress, overdue, planned, due or not yet due, with the open findings of the audits planned from it. An audit summary of the last twelve months for management review is read by every staff role. It shows each programme's items by the state of their parts; audits started and reports signed by month, split by whether the audit was planned from the programme; the findings of those reports by class and by the area of the items their audit was planned from, closed or open; and open findings past their response date by class and by how long ago. Counts only, with no target. Not built: a default frequency for an audit programme's items |
| Quality records: CAPA plans | CAPA records (`CAPA-000123`) are part of the nonconformance module. A supervisor opens one for a nonconformance, a complaint, an audit finding, a trend, a problem that has not happened yet or another reason. The owner or a supervisor can also start one from an open nonconformance. A CAPA is linked to the nonconformances it answers, closed ones included, or to none. A CAPA for a complaint is linked to the nonconformance opened from that complaint, not to the ticket. A nonconformance records, before it closes, whether a CAPA is needed, with the CAPA linked or the reason none is. A CAPA holds the extent, the risk on the laboratory's own scale with the reasoning, and the root cause with the method used. Supervisors keep the risk levels and methods, and the product ships neither. The plan lists corrections, corrective actions and preventive actions, each with a person, a due date and what will show it is done. A supervisor approves the plan with a signed sign-off (meaning Approved, the password entered again) before its actions open. Every change to an approved plan is approved again, and every approved revision is kept with what it signed. The statuses are Open, Investigating, Plan approval, Implementing, Effectiveness check and Closed. Not built: refusing a supervisor who approves the plan of a CAPA they own, which comes with signatures at the level of OpenBGA QM LIMS ([open decision](#open-decisions) 11); and a preset risk scale ([open decision](#open-decisions) 4) |
| Quality records: CAPA actions, evidence and closing | An action is marked done with what was done and what shows it. The CAPA's owner, or a supervisor who is neither the action's person nor whoever marked it done, then verifies it or returns it with a reason. More time for an open action is asked for with a reason and a new date, without a new approval of the plan. A supervisor who did not ask and is not the action's person grants or refuses it. The first due date and every extension are kept and counted. Evidence on an action, open or waiting for verification, is added by its person, the CAPA's owner or a supervisor. It can be files, inspected and given a checksum, never changed or deleted, and withdrawn by a supervisor with a reason, with each download recorded and listed for supervisors. It can also be records in the laboratory's systems, linked as typed references and removed with a reason, never a patient, participant or donor. Evidence shows on the Mark done and Verify forms and is signed with the closing. Effectiveness check: the check is planned with the plan, with what will be checked and the first day it can be done, and approved and signed with it. A plan is sent and approved only with its check planned. The check is recorded as effective or not effective once every action is verified or removed, and not before that day. Not effective returns the CAPA to Implementing for a new revision of its plan, whose next check is planned on a later day. Every check is kept and never changed. A closing signs the planned check and the checks before the one it closes on. A supervisor who is not the owner signs the closing. Reopening takes a reason, and every signed closing is kept. Lists show open, mine and overdue CAPAs, and open, mine, overdue and to-verify actions and requests for more time. Not built: an action's verification signed with the meaning Verified, which comes with signatures at the level of OpenBGA QM LIMS |
| Quality records: trends, recurrence and the quality summary | Trend rules on nonconformances are written by a supervisor. A rule names the sources counted, all together or by area, source or both, over a period of laboratory days that includes today, at or above a threshold. A scheduled job counts them, and a rule is counted again whenever it is saved. Each record is counted once per rule, and one trend per rule and group waits at a time. What a rule counts is fixed once written. Its name, period and threshold can change, and the rule is retired with a reason, never deleted. Each trend reached (`TRD-000123`) keeps the rule as it stood and the records it counted. Every staff role reads it, and its supervisors are told by an email notice with no content. A supervisor records its CAPA decision once: a CAPA opened for the trend, a CAPA that is not closed linked, or no CAPA with the reason. A recurrence watch follows each signed CAPA closing, for a period of 1 to 730 days that a supervisor sets (none by default), over the areas and sources of the nonconformances linked to the CAPA. It is signed with the closing and ended by a reopening. A nonconformance raised during the watch with one of those areas and sources, or corrected to one, is marked on both records as a possible recurrence and listed under Recurrences. Its CAPA's owner is told by an email notice with no content. The CAPA's owner or a supervisor records once, with a note, whether it is a recurrence. Watches and marks are never deleted. A quality summary of the last twelve months for management review is read by every staff role. It shows nonconformances raised by month and source and by area; CAPAs opened and signed closings by month, with the median and longest days from opening to each closing and the effectiveness checks recorded, effective or not, and by what they were opened for and by the area of their linked nonconformances; the actions of approved plans by the month they fall due, done on time, done late, overdue or not yet due, and how many were given more time; and requests for more time by the month asked, granted, refused, lapsed or waiting. Counts only, with no target. Not built: trend rules that count complaints and tickets, which wait for a decision on who may see counts of restricted categories (under Next) |
| Scheduled jobs | One management command, run by a scheduler every few minutes, sends email notices from a durable outbox with retries. It tells the people responsible, as they stand when it decides, when a service clock passes its due time, and when an administrator sets a period, it closes resolved tickets. An administrators' page shows the jobs' last runs and the notices that need attention. The jobs act as an account of their own, named with a random suffix nobody can know in advance, so a person's account registered at the same moment under its old name, in any letter case, neither delays its first use nor ends up differing from it only in case. The public demonstration has no scheduler and keeps email off |
| Release checks | On every pull request and weekly: static analysis of the application code and its workflows, an audit of the locked and vendored dependencies for known vulnerabilities, a scan of the history for committed secrets and a scan of the container image. A software bill of materials of the image is made for each run and each published release. The security policy says what is checked and what is not. Penetration testing, a bug bounty and scanning of anyone's deployment are left out |

## Why this order

The maintainers prioritized quality records ([open decision](#open-decisions) 1):

1. Corrective and preventive action (CAPA) is built, including trends and management review counts.
   Trends for complaints and tickets await a decision on who may see counts for restricted categories.
2. Internal audits are built, including the work examined, the audit programme and its management
   review summary. Findings can open or join a CAPA.
3. Document control is built, including review periods, the master list and read acknowledgement.
   Each version records whether people need to read it again.
4. Bring signatures and record history to the level OpenBGA QM LIMS keeps.
5. Add an inbound API for other OpenBGA products to open and follow quality records and read
   supply orders and pickups.

CAPA began with files and linked records for evidence, verification and audit findings. Building
signatures fourth brings CAPA closings, audit reports and acknowledgements up to date in one pass.
The API needs nonconformance status and its CAPAs. The five areas have useful parts that can
ship independently. Training follows them and supplies the records needed for competency.

The privacy work and quality work are independent. Staff access by team, privacy records,
application encryption and tamper-evident audit records follow the quality work in their listed
order. Incident records reuse existing corrective actions and CAPAs. Audit sealing uses the
scheduled job and covers the fuller history and sign-offs from item 4. Email uses the outbox,
and reminders and due lists draw on dates set by each module.

The safeguards under Built came first for laboratories handling patient-linked tickets. Sign-in,
sessions, re-authentication, sensitive-read records, the audit review workspace, access reports and
signed reviews, grant end dates, deactivation records and emergency access address safeguards
named in the HIPAA Security Rule.

The 2026-12-07 request study added five items in Next after document control and before signatures,
the API and privacy records. Approval steps work on their own. Conditions and ordered steps come
next, then time targets and reminders. Tasks are independent. Presets use all four. Approval by
a client organization, signed decisions and counts come in Later after their dependencies. Example
requests include clinical send-outs, add-ons, new tests and amended reports, and industrial, contract
or research requests for analysis, rush work, retests and technical support.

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
reviewers needed their own work there. Quality modules added no rows. Six small dashboard
items fit after document control and before Lab eVal ([open decision](#open-decisions) 19).
They need nothing unbuilt outside the dashboard work. Later items add work to them.

My work is built, with declarations, shared count and list scope, and tests. Next, in order, are
Desk oversight for ticket assignment and complaint review, the client portal home, client
accounts, quality work, then laboratory setup and records review. Each page links to the list
behind its counts. Monthly reports, service reports and management review stay in Later. Approval
steps, tasks and due lists name the dashboard rows they add.

The 2026-12-10 queue study compared five layouts with demo data and picked one. Staff now open
a ticket, go back and open the next. Views are in a menu without counts. Next are the staff shell,
the tickets workspace and the nonconformance progress strip, after role dashboards and before
Lab eVal ([open decision](#open-decisions) 23). The shell gives queues and record sections a
column. The workspace follows it, and the progress strip needs only the shell. Queue counts
reuse the dashboard's scope and open the same ticket page with the same access and change
checks. The default stays the current desk ([open decision](#open-decisions) 25).

Rules for routing were added on 2026-12-11, after a laboratory asked for tickets to reach the right
team by what they are about and who raised them. Today a new ticket goes to its category's default
team, or to the default team, and staff move it by hand. Three items in Next follow the tickets
workspace and come before Lab eVal ([open decision](#open-decisions) 26): routing rules for new
tickets, lookup tables for rules, and rules on ticket changes and elapsed time. The first is ready
to build, and the other two need only the first. A fourth, approvers by rule and table, follows
approval steps by condition and in order, which it extends.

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

Later starts with time worked on a ticket, which is ready to build, then daily desk features and
remaining quality records in dependency order. Outbound webhooks, single sign-on and fuller
supplies and pickups come last because they matter to laboratories using the desk every day.

Lab eVal came from a 2026-12-08 study of software validation in laboratories, covering LIMS
upgrades, instrument software, spreadsheets, interfaces and hosted services. Its five Next items
follow document control and come before request approvals ([open decision](#open-decisions) 18).
They cover a register and intended use, requirements and risk, tests and evidence, exceptions and
release, then history, changes and periodic review. The first is ready, and each later item needs
only the one before it.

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
- The items specify the records and decisions. Choose fields, pages and wording after rereading
  the sources and examining how multiple industries do the work.

Assistant access was proposed on 2026-12-09 ([open decision](#open-decisions) 30). It uses
the Model Context Protocol to let an assistant act as the person who connects it. The
laboratory decides whether to turn it on and which assistants may connect. Three items in
Next follow Lab eVal and come before request approvals ([open decision](#open-decisions)
31). Later adds a small set of desk actions.

- Connections come first. They identify the signed-in person and return no ticket or
  quality records. Look-ups then apply the same permissions as the record's page, and
  access to patient-marked fields has its own approval.
- Each call checks the person's current permissions and the access they approved for the
  connection. Someone whose role is removed or whose account is deactivated loses the
  corresponding access on the next call.
- An assistant can misread text a client wrote as an instruction. Look-ups are limited
  and paged. Signatures, approvals and reviews stay in the application.
- Counts and indicators stay on the pages that define them.

## Next

### Trends in complaints and tickets

- **Delivers:** trend rules, like those on nonconformances, that count complaints and tickets of
  chosen categories, by category or client organization, over a period of laboratory days and at or
  above a threshold. Each trend reached waits for a supervisor's CAPA decision and is counted in the
  Quality work dashboard's row of trends waiting for a decision.
- **Basis:** ICH Q10 §3.2.2 (trends as a source of corrective and preventive action); FDA, Quality
  Systems Approach (2006) §IV.D.1 (trending as often as risk warrants); TNI 2016 Volume 1 Module 2
  §4.12 (trend and risk analysis as sources of preventive action).
- **Depends on:** nothing unbuilt.
- **Leaves out:** statistical process control, charts beyond counts, and trends in results or
  measurements, which stay in the laboratory's LIS or LIMS.
- **Skip until:** the maintainers decide who may see counts of tickets in restricted categories
  ([open decision](#open-decisions) 14).

### Dashboards: desk oversight for supervisors and team leads

- **Delivers:** a Desk oversight dashboard for supervisors, over every team, and for team leads,
  over the teams they lead. A supervisor lands on it, with My work as a tab beside it. Everyone else
  still lands on My work. It answers where work is piling up and who should take it, what will miss
  its time, and whether the desk keeps its targets. A team lead sees only the teams they lead, and
  the work rows count only what that person's lists show.
- **Work first:** complaints awaiting my review, which moves here from My work; complaints with no
  decision recorded more than a number of days after they were logged (5 until an administrator
  changes it, from 1 to 60); and a table of teams with, for each, open tickets, unassigned, overdue,
  due soon and waiting for our answer. Each cell opens the ticket list for that team and filter.
- **At risk:** open tickets by age since they were logged (0 to 1 day, 2 to 7 days, 8 to 30 days and
  over 30 days), by team, each cell opening the list with those creation dates; and the members of
  a chosen team with their open tickets and how many are overdue, each opening the list for that
  person.
- **How the desk is doing:** the last eight complete weeks, Monday to Sunday in the laboratory's
  time zone, with the share for each week as a line and as a table, and the last four weeks against
  the four before them as two figures.
- **First response on time:** of the tickets whose first-response due time fell in the week, those
  answered by that time.
- **Resolution on time:** of the tickets resolved in the week that had a resolution clock, those
  resolved by its due time, counted at their latest resolution.
- **Reopened:** the changes from Resolved back to Open or Waiting in the week, out of the changes to
  Resolved in the same week.
- **For all three measures:** they come from the stored clocks and status events and leave out
  tickets with no target and tickets in restricted categories. Each shows its numerator and
  denominator and opens the ticket list with the matching filter, which the list gains: first
  response met or missed, resolution met or missed, resolved between two dates and reopened between
  two dates. No target line is drawn; the targets are those set per category and priority. A week
  with no ticket shows no share rather than zero. The figures are counted on each visit and not
  stored.
- **Tests and demonstration:** the query test covers twelve teams and their members with a fixed
  number of queries, each figure counted for every team at once. The demonstration seed names a
  team lead and gives each row and each week something to show.
- **Basis:** ISO/IEC 17025:2017 §7.9.6 and ISO 15189:2022 §7.7.3 (the outcome made or reviewed by
  people not involved); ISO/IEC 17025:2017 §8.9.2 h) and j) and ISO 15189:2022 §8.9 (changes in the
  volume of work and complaints as inputs to management review); ISO 10002:2018 §8.4 (complaints
  handling measured against criteria set in advance, such as the time taken to respond); the service
  desk measures of backlog age and reopened tickets in HDI's published definitions
  ([Sources](#sources)).
- **Depends on:** nothing unbuilt. It is declared and counted as My work is.
- **Leaves out:** monthly counts by team, category and organization and their export, which are desk
  reports and list export; complaint counts in restricted categories, which wait for [open
  decision](#open-decisions) 14; a comparison between people beyond their open and overdue tickets;
  client satisfaction, which is being explored; and decisions past their time and tasks done late,
  which join this page with approval targets and reminders and tasks on a ticket.

### Dashboards: the client portal home

- **Delivers:** a portal home that shows a portal account what the laboratory needs from it, what
  the laboratory has told it and how to ask for something, in this order: waiting for you, new
  replies from the laboratory, the service menu, open tickets, resolved tickets and the
  organization's details. Waiting for you, the service menu and open tickets are as today. A notice
  tells the account, and only the account, when its own portal access ends within 30 days. The page
  shows no internal note, assignee, priority, service clock or complaint record, as the portal does
  today.
- **New replies:** tickets in the account's scope with a reply from the laboratory after the account
  last opened that ticket, as its access records show, or never opened since the reply. The five
  most recent are listed with their number, subject, the team that replied and when. They open the
  portal's ticket list with a New replies filter it gains.
- **Resolved tickets and the organization panel:** resolved tickets show the day each will close,
  where the laboratory closes them after a period, and a sentence that a reply reopens one. A panel
  at the end holds the organization's details, its contacts on file and the laboratory's contact
  details.
- **Scope:** every figure reads `portal_requests`, so a site-limited account counts only its sites
  and the tickets it raised, and a restricted ticket only if it raised it.
- **Tests and demonstration:** the query test covers an account with more tickets than one page, and
  the demonstration portal accounts see each part.
- **Basis:** ISO/IEC 17025:2017 §7.9.5 and ISO 15189:2022 §7.7.2 c) (progress reports and the
  outcome given to the complainant); ISO 10002:2018 §7.3 (the status available to the complainant on
  request and at set points).
- **Depends on:** nothing unbuilt. It is declared and counted as My work is.
- **Leaves out:** counts across the organization beyond the account's scope; results and reports,
  which stay in the laboratory's systems; notices of approval decisions, which come with approval by
  the client organization; and a rating of the service, which is being explored.

### Dashboards: client accounts

- **Delivers:** a Client accounts dashboard for each staff member named account owner of an active
  organization and for the account manager role. It answers which of my organizations needs
  something now, which is at risk, and how each has been served. An account manager who owns no
  organization sees that none is theirs and how an organization's account owner is chosen.
- **Work first:** open tickets of my organizations, with the overdue part and the
  waiting-for-our-answer part; and their open complaints, with those that have no decision yet.
- **At risk:** the five tickets of my organizations that have waited longest for the laboratory,
  open and not waiting on the client, measured from their latest client-visible entry; portal
  accounts of my organizations whose access ends within 30 days; and my active organizations without
  an active contact.
- **How each is served:** a table of my organizations, sorted by open tickets, ten at a time. For
  each it gives open tickets, tickets logged and complaints received in the last 90 days, how many
  of the tickets resolved in those 90 days were resolved after their resolution clock's due time,
  and the date of the latest client-visible entry or logged contact. The 90-day figures leave out
  tickets in restricted categories.
- **Filters:** every figure opens the ticket or client list with the filters it gains: account
  owner (me or a chosen person) on both lists, and portal access ending before a date on the client
  list.
- **Tests and demonstration:** the query test covers forty organizations. The demonstration seed
  makes the demonstration account manager the owner of several organizations with tickets.
- **Basis:** ISO 15189:2022 §6.7.1 (agreements with users reviewed, and users told of changes that
  affect them); ISO/IEC 17025:2017 §7.1 (requests reviewed with the customer) and §8.6 (feedback
  from customers used to improve).
- **Depends on:** nothing unbuilt. It is declared and counted as My work is.
- **Leaves out:** monthly counts by organization and the service report, which are desk reports and
  management review and service report; sales figures, volumes of testing and revenue, which stay in
  other systems; and counts by site, which come with sample and requisition problem reasons.

### Dashboards: quality work

- **Delivers:** a Quality work dashboard for supervisors and the holders of Can approve procedures,
  policies, forms or external documents and of Can conduct internal audits, shown while at least one
  quality module is on. It answers which decision is waiting for me, what is overdue in the quality
  records, and where the period counts are. Quality records never hold a patient, so no count can
  name one.
- **Decisions waiting:** each is a count with the oldest, shown only where the person may take the
  decision. These are nonconformances with no owner; CAPA plans waiting for approval; CAPA actions to
  verify and requests for more time, as those lists show them; trends waiting for a CAPA decision
  and possible recurrences to record; document versions in review of the types the person may
  approve, which the document list gains as a filter; and audits the person is named on that are not
  closed.
- **Overdue:** one group with a line for each module that is on, each with its count, the days past
  due of the oldest and a link to the list's overdue view. The lines are nonconformance actions,
  CAPA actions, finding responses and document reviews, with document reviews due within the period
  the documents module already uses shown beside them.
- **Period counts:** links to the built quality summary and audit summary. The page repeats none of
  their counts.
- **Tests and demonstration:** the query test switches all three modules on. The demonstration seed
  gives the demonstration supervisor, approver and auditor a decision of each kind.
- **Basis:** ISO/IEC 17025:2017 §8.7 and §8.8 and ISO 15189:2022 §8.7 and §8.8 (corrective actions
  and internal audits followed to completion); ISO/IEC 17025:2017 §8.3 and ISO 15189:2022 §8.3
  (documents reviewed and approved).
- **Depends on:** nothing unbuilt. It is declared and counted as My work is.
- **Leaves out:** targets for closing times; charts, which stay in the summaries; read
  acknowledgement figures by version, which the version's own page has; trends in complaints and
  tickets, whose decisions join the trends row when that item is built; and Lab eVal, whose register
  and reviews join this page with those items.

### Dashboards: laboratory setup and records review

- **Delivers:** two small dashboards. Each row opens the list or page it counts, which gains the
  filter it needs.
- **Laboratory setup:** for the administrator role. It answers whether every ticket can be routed
  and timed and whether anything the laboratory relies on is ending. Rows: when the
  scheduled jobs last ran and how many email notices need attention, opening the scheduled jobs
  page, which on the public demonstration says that no run is recorded; active teams with no active
  member, with how many open tickets they hold; active ticket categories that no service target
  applies to, by the order targets are chosen in; and laboratory certificates that end within 90
  days or have ended.
- **Records review:** for holders of Can review access and audit records. It answers which review is
  due. Rows: the next audit review's due date with its overdue part, or that no interval is
  set; uses of emergency access waiting for review, with the oldest; and accounts unused for the
  laboratory's period.
- **Tests and demonstration:** the query test covers both. The demonstration seed gives each row
  something to show.
- **Basis:** 45 CFR §164.308(a)(1)(ii)(D) (information system activity review),
  §164.308(a)(3)(ii)(C) (access ended when it is no longer needed) and §164.312(a)(2)(ii) (emergency
  access procedure), for the review rows.
- **Depends on:** nothing unbuilt. It is declared and counted as My work is.
- **Leaves out:** counts of sign-ins and changes by person, which the audit review workspace has; a
  due date for access reviews, which have no interval today; and the health of the hosting, which
  belongs to whoever deploys.

### Staff shell: a darker rail and a column for navigation within a page

- **Delivers:** two changes to the shell of every staff page, in colour and in layout.
- **Colours:** the sidebar, expanded or folded to its icon rail, becomes the darkest surface of the
  page, a deep plum in the light theme. The top bar and the background behind the panels become a
  neutral tint, so navigation and work are told apart at a glance. Panels, tables and dialogs keep
  their surfaces, the dark theme keeps the rail darkest, and print keeps its own palette. Text,
  controls, focus rings and the current item meet the contrast the interface standards set on every
  surface in both themes. The sidebar's folded state, its saved choice and its labels stay as they
  are.
- **Layout:** from 1200 px a page can have a context column between the sidebar and the content, for
  navigation inside the current sidebar item and nothing else, by the rules in section 14 of the
  [interface standards](ui-standards.md). Record pages with an "On this page" list are its first
  use: the anchors move into the column, stay in view while the record scrolls and mark the section
  being read. Below 1200 px they open from one button, in a sheet on a phone. A page with no such
  navigation has no column.
- **Tests and documentation:** the standards' sections on navigation and visual language change in
  the same change, the token, navigation and phone layout tests cover it, and the website's pictures
  are taken again.
- **Depends on:** nothing unbuilt.
- **Leaves out:** the client portal, the sign-in page and the admin console, which keep their
  colours until the maintainers decide; a choice of colour themes; and section tabs in the column,
  which stay under the page header.

### Tickets workspace: queues, the list and a ticket beside it

- **Delivers:** a ticket list that is a place to work a queue without leaving it, in four parts that
  each ship alone: queues, a ticket beside the list, rows for triage and keyboard shortcuts.
- **Queues:** the views a person may open, the system views and their own saved views, are listed in
  the context column with the number of tickets in each. Every count is read through the same scope
  and filters as the list its view opens, all of them in one query, so a count and its list agree at
  the moment of reading. The Views menu stays below 1200 px, where there is no column.
- **A ticket beside the list:** a person can choose, as a setting saved for their account, to open
  tickets beside the list instead of on a page of their own. The list narrows to rows of two lines,
  and a ticket's identifier link opens it in a pane. The pane is the ticket's own page, drawn by the
  same view with the same authorization, the same single reading and the same access record
  ([open decision](#open-decisions) 24). Every form in it carries the revision it shows, and a change
  refused because the ticket changed meanwhile is shown in the pane with what was typed kept. The
  open ticket is in the address, so reloading, going back and a copied link return to it. Previous
  and Next follow the queue's order as they do today. After a change the list shows the ticket as it
  then stands. Without script, below 1200 px and on a phone the link opens the ticket's page, as
  today. In the pane the entry form sits directly above the latest-first conversation and opens from
  one line, so a new entry appears beside where it was typed. What a person was typing is kept as on
  the ticket's page.
- **Rows for triage:** sorted by service clock, the list is grouped as overdue, due soon, on track,
  then paused, met or missed, each group named in words. The actions on several tickets appear when
  a ticket is selected.
- **Keyboard:** single keys move a highlight through the list, open the highlighted ticket, select
  it and start a reply, a note or a logged contact. They are a setting saved for the account, off
  until chosen, and never act while a field has focus. They are listed in the page help. Moving the
  highlight opens nothing and records nothing.
- **Tests and documentation:** tests cover the count query with more views than the product ships,
  one access record for each ticket opened in the pane and none for the highlight, a change refused
  after another person's change, focus on opening and closing the pane, and the journey at desktop
  and phone widths in both themes. The help of the ticket list and of the ticket say what changed,
  and the interface standards take the workspace as a page type in the change that ships the pane.
- **Basis:** WCAG 2.2 success criterion 2.1.4, Character Key Shortcuts (a shortcut of a single
  character can be turned off or remapped, or is active only while its control has focus), which
  is why the single keys are a setting and off until chosen.
- **Depends on:** staff shell: a darker rail and a column for navigation within a page.
- **Leaves out:** counts and service clocks that change while the page is open, which stay as read,
  with the time of reading shown; the conversation oldest first with the entry form fixed under it,
  and the split as what a new account starts with, which wait for the maintainers
  ([open decision](#open-decisions) 25); opening a ticket by clicking anywhere on its row; the same
  layout for other lists, which waits until laboratories have used this one; a pane on a phone; and
  assigning by dragging.

### Nonconformance record: progress and what stops the next step

- **Delivers:** a strip on a nonconformance's page, under the header. It shows its five statuses in
  order with the date each was reached, and names the current one in words. Under it is the one
  thing that stops the next step, in the words the page uses for it today, such as an action past
  its due date or that the record must move to Verification first. Nothing recorded changes and no
  action moves.
- **Summary panel:** a panel beside the details repeats what a reader checks first, each line a link
  to its section: the decision on reported results, actions done and overdue, the CAPA and the
  effectiveness result. A section with nothing in it takes one line.
- **List:** each status says which of the five steps it is, in text as well as in the drawing. The
  list gains the two filters the quality work dashboard opens it with, where that item has not added
  them: no owner yet, and an action past its due date.
- **Depends on:** staff shell: a darker rail and a column for navigation within a page, for the
  section list beside the record.
- **Leaves out:** the same strip on CAPA, audit and document records, which have their own statuses
  and wait until this one has been used; and changing a status from the strip.

### Routing rules for new tickets

- **Delivers:** rules, written by an administrator, that decide where a new ticket goes. A rule has
  a name, conditions and actions, and a place in one ordered list. When a ticket is raised, on the
  desk or in the portal, the rules in use are read once, in order, in the same save. A rule whose
  conditions hold sets the ticket's team, its priority or both. Where no rule holds, the category's
  default team and priority apply as today, and a team that staff chose while logging the ticket is
  kept.
- **Conditions:** groups of tests of which all must hold, or any one, with one group inside another
  at most. A test reads one of a fixed list: the category and its group, the channel, the priority
  asked for, the client organization, its type and its parent, the site and its kind, the state of
  the organization or the site, the ticket form, and a form answer that is a choice, a number, a
  yes or no, a confirmation or a catalog item. A test never reads a patient-marked answer or free
  text. Approval steps by condition and in order uses the same tests, and they are built once.
- **Order:** every rule reads the ticket as it was raised, not as an earlier rule left it. Each
  rule that holds applies, in order, and where two set the same value the later one decides. A rule
  can be marked to end the pass ([open decision](#open-decisions) 27). No rule causes another to
  run.
- **Records:** the ticket's timeline and audit history name the rule, and its revision, behind each
  value a rule set. Each rule has a run list for administrators and supervisors: when it was read,
  for which ticket, whether its conditions held and what it set, in identifiers and codes with no
  answer or ticket text. A row for a ticket is shown only to someone who can open that ticket.
- **Writing rules:** a rule is added, changed, moved and retired with a reason, every revision is
  kept and none is deleted. A change applies to tickets raised afterwards. The rules page says each
  rule in words and tries the list against sample values, showing which rules hold and the team and
  priority that result. A rule that names an inactive team is marked on the page, sets nothing and
  is recorded as such. Rules that can move a ticket of a restricted category are marked, because
  the team decides who reads those tickets.
- **Basis:** a laboratory's request on 2026-12-11. Public documentation of service desk products,
  read for their events, conditions, actions, order and loop limits, and published research on
  rules of this kind ([Sources](#sources)).
- **Depends on:** nothing unbuilt.
- **Leaves out:** assigning to a person, which needs a design that keeps the order in which a save
  locks a person's rows before the ticket; sharing tickets evenly, by workload or by skill; rules
  that set a status, a category or the complaint mark; conditions written as formulas or scripts,
  or that search text; a region or a country, which no record holds today, and routing to another
  laboratory ([open decision](#open-decisions) 28); and rules on records other than tickets.

### Lookup tables for rules

- **Delivers:** a table the laboratory keeps as a file, for a decision with too many combinations
  to write as rules, such as organization type, state and category giving a team. An administrator
  names its columns: the columns matched, each one of the things a condition reads, and the columns
  returned, a team and a priority. A rule's action can be "look up in table": the row that matches
  the ticket sets the values, and where no row matches the rule sets nothing and the run list says
  so.
- **Rows:** a cell matches one value, any value when empty, or a number within a range. Exactly one
  row may match a ticket. An import in which two rows could match the same ticket is refused, with
  both rows named, and so is a row that names a team or a value that does not exist.
- **Import:** a CSV file with a preview of what would change, as for client organizations. Each
  import is a version, kept with who imported it, when and why, and any version can be exported. A
  new version applies to tickets raised afterwards. The run list names the table's version and the
  row, and the try page shows the row found.
- **Size:** tested with 10,000 rows, each lookup one indexed query.
- **Basis:** the same request. One of the products read keeps such a matrix as rows of data that a rule
  looks up, and asks that its rows not overlap. The decision table standard calls this the unique hit
  policy ([Sources](#sources)).
- **Depends on:** routing rules for new tickets.
- **Leaves out:** tables where the first row that matches wins, or that return several rows;
  formulas in cells; changing single rows on a page; tables read from another system; and columns
  that return approvers, which come with approvers by rule and table.

### Rules on ticket changes and elapsed time

- **Delivers:** rules for what happens after a ticket is raised. Events: the ticket was assigned or
  moved to a team, its status changed, its priority or category changed, the client replied, a form
  answer was corrected, a service target was passed, and a time the laboratory sets has passed in a
  state, such as four business hours with nobody assigned. A rule for a change can also test what a
  value changed from and to.
- **Actions:** set the team or the priority, add an internal note with text the administrator
  wrote, and tell people. Telling sends the notice of today, with the ticket number and no content,
  to the assignee, the team's members or leads, the organization's account owner or named staff.
  Each recipient is checked again when it is sent, as for every notice. Once tasks on a ticket is
  built, a rule can add a task.
- **How they run:** a rule for a change runs in the save that made the change, once, after the
  change's own checks. Its changes name an account of their own, "Automation rules", like the one
  the scheduled jobs use, with the rule and its revision. They pass the checks of a person's
  change, so a closed ticket stays unchanged and a team must be active. A rule's change is not an
  event for any rule. Rules for elapsed time run in the scheduled job, once for each time a ticket
  enters the state.
- **Depends on:** routing rules for new tickets; scheduled jobs and the notification outbox.
- **Leaves out:** email that carries ticket content or goes to an address that is not an account
  ([open decision](#open-decisions) 29), which is the email channel's to settle; calls to other
  systems, which are outbound webhooks; rules that set a status, resolve or close; chains of
  escalation; and a scheduler on the public demonstration, where tests stand in for elapsed time.

### Lab eVal: software register and intended use

- **Delivers:** a register of the software the laboratory relies on, whatever its kind: a LIMS or
  LIS, instrument and data-system software, spreadsheets and calculations the laboratory wrote,
  interfaces between systems, and services a supplier hosts. It is the first part of Lab eVal, an
  optional software validation module that an administrator switches on.
- **What each entry holds:** its owner, its intended use in the laboratory's words, the supplier, the
  version and configuration in use, the systems it is connected to, and a risk level with the
  reasoning, on a scale the laboratory keeps. The register shows which version of each system is
  approved for use, which is being validated and which is retired.
- **Basis:** ISO/IEC 17025:2017 §7.11.2 (the laboratory information management system validated for
  functionality, interfaces included, before introduction) and §6.4.13 (software and firmware
  versions in equipment records); ISO 15189:2022 §7.6.3; and, where they apply, 21 CFR §11.10(a),
  ISO 13485:2016 §4.1.6, EU GMP Annex 11 §4.3 (an up-to-date listing of systems), PIC/S PI 041-1 and
  OECD GLP Advisory Document No. 17. Guidance on risk-based assurance starts from the intended use
  of each system or function (FDA, Computer Software Assurance, 2026).
- **Depends on:** nothing unbuilt.
- **Leaves out:** finding software on the network; licences and asset management; the equipment
  register, which is its own item and which an instrument's software can refer to once both exist;
  a risk scale or a classification of software shipped as a default
  ([open decision](#open-decisions) 4); and any statement by the product that a system is validated.

### Lab eVal: validation plans, requirements and risks

- **Delivers:** a validation record for a new system or for a change to one: an upgrade, a change of
  configuration, a release the supplier applies, a new connection or a new use. For a change it
  states what differs from the version last approved.
- **Requirements:** the record holds the requirements the laboratory sets, each with its risk. For
  each it says how the requirement will be shown to be met: a test by the laboratory; evidence from
  the supplier or from an earlier validation, attached with the reason it is accepted; or no test,
  with the reason. How much is planned follows the risk, at a level of formality the laboratory
  chooses.
- **Approval:** the people the laboratory names approve the plan with a signed sign-off before
  testing starts, and every approved revision is kept.
- **Basis:** ISO/IEC 17025:2017 §7.11.2, with its note that commercial software used within its
  designed range can be considered sufficiently validated, while the laboratory's configuration and
  modifications are validated; ISO 15189:2022 §7.6.3 (validated by the supplier and verified for
  functionality by the laboratory); FDA, Computer Software Assurance (2026), on effort that follows
  risk and on a supplier's records as evidence; EU GMP Annex 11 §1, §3 and §4; ISPE GAMP 5, Second
  Edition (2022), on critical thinking and on using what the supplier has already done. Guidance,
  except where a rule that applies to the laboratory says otherwise.
- **Depends on:** Lab eVal: software register and intended use.
- **Leaves out:** fixed phases or document names, since installation, operational and performance
  qualification, verification and assurance are words a laboratory may use for its own records;
  libraries of requirements or tests; audits of suppliers and the supplier register, which is its
  own item; deciding what must be tested; and drafting by AI, which is [not planned](#not-planned).

### Lab eVal: testing and evidence

- **Delivers:** tests under an approved plan, each linked to the requirements it addresses. A test
  is scripted, with steps and expected results, or unscripted, with what was examined and what was
  found.
- **Runs and evidence:** each run records the actual result, whether it passed, who ran it and when.
  Evidence is attached as files: screenshots, exports, logs and the output of automated tests,
  inspected and given a checksum like other files. A recorded result is never changed, and a
  correction adds a record with its reason.
- **Coverage:** a coverage view, worked out on each reading, shows requirements with no test or
  evidence, tests not yet run and failures still open.
- **Basis:** ISO/IEC 17025:2017 §7.11.2 and §7.11.6 (calculations and data transfers checked); 42
  CFR §493.1291(a) (results sent accurately from entry to final report, interfaced or entered by
  hand); FDA, Computer Software Assurance (2026), on scripted and unscripted testing, on the record
  of each and on records the system itself produces as evidence; EU GMP Annex 11 §4.
- **Depends on:** Lab eVal: validation plans, requirements and risks.
- **Leaves out:** running the tests, test automation and test environments, which stay with the
  laboratory and its tools; and real patient information in evidence, which the forms warn against
  ([open decision](#open-decisions) 5).

### Lab eVal: exceptions and release decision

- **Delivers:** an exception record for a failed test or anything unexpected: what happened, its
  effect, the correction and the retest, with the first result kept, or its acceptance with a reason
  and any limit on use.
- **Readiness list:** a list the laboratory keeps, such as procedures updated, people trained,
  access set and data moved, each item answered with a note.
- **Release decision:** signed by the system's owner and by the quality role the laboratory names,
  on a form that shows the open exceptions, the requirements not covered and the readiness list. The
  outcome is approved for use, approved with stated limits or not approved, and the register shows
  the version approved from that date.
- **Basis:** ISO/IEC 17025:2017 §7.11.2 and §7.11.3 (system failures and their corrective actions
  recorded); ISO 15189:2022 §7.6.3; EU GMP Annex 11 §4.2 (deviations seen during validation
  reported); FDA, Computer Software Assurance (2026), on the issues found, their disposition and a
  conclusion in the record. Who approves differs: a laboratory director or designee in clinical
  accreditation checklists, the process owner and the quality unit under drug GMP, and no named
  role in ISO/IEC 17025.
- **Depends on:** Lab eVal: testing and evidence.
- **Leaves out:** who must sign, which the laboratory sets as it does for controlled documents
  ([open decision](#open-decisions) 2); installing, switching on or blocking any software; and
  judging whether an exception is acceptable.

### Lab eVal: validation history, changes and periodic review

- **Delivers:** for each approved version, an evidence package a reader outside the application can
  follow, printable and as an archive with its files. It holds the intended use, the plan, the
  requirements with their coverage, the tests and results, the exceptions and the sign-offs. Each
  export is recorded.
- **Change notice:** a notice on a system, including a release the laboratory did not choose. It
  records what is changing, what it affects among the functions the laboratory uses, and the
  decision. The decision is either no validation needed, with the reason, or a validation started
  from the last approved one, whose requirements and tests are carried over for the laboratory to
  choose what to assess again.
- **Periodic review:** at an interval the laboratory sets. It gathers the changes, exceptions and
  linked nonconformances since the last one and is signed with its conclusion.
- **Retirement:** a system is retired with the reason and where its records remain readable.
- **Basis:** ISO/IEC 17025:2017 §7.11.2 (changes authorized, documented and validated before
  implementation); ISO 13485:2016 §4.1.6 (validation before first use and after changes); EU GMP
  Annex 11 §10 and §11 (change control; periodic evaluation); OECD GLP Advisory Document No. 17;
  PIC/S PI 041-1; FDA, Computer Software Assurance (2026), on a supplier's change notices, the
  laboratory's assessment of their effect and testing by risk. Clinical accreditation checklists
  ask for testing after each change and set intervals for some checks.
- **Depends on:** Lab eVal: exceptions and release decision. Review dates join reminders and due
  lists and the overdue group of the Quality work dashboard, and a change notice can refer to a
  change record, where those are built.
- **Leaves out:** a default review interval or retention period ([open decision](#open-decisions)
  4); reading a supplier's release notes or proposing what to test again; and what is being
  explored: checks of moved data, results sent by test tools, and instrument qualification.

### Assistant access (MCP), part 1: connections

- **Delivers:** a Model Context Protocol server inside the application, off until an administrator
  switches it on, through which a person connects an AI assistant that then acts as that person and
  as nobody else. An Assistant access page for administrators holds the switch; the staff roles that
  may connect and whether portal accounts may, none at the start; the assistants allowed, as hosts
  whose client metadata documents are accepted and as clients registered by hand with their redirect
  addresses, also none at the start, so nobody connects until the laboratory names a role and an
  assistant; the longest life of a connection, 1 to 90 days and 30 at the start; the days without
  use after which a connection ends, 1 to 30 and 7 at the start; and the calls a connection may make
  in a minute, 60 at the start. Each change asks again who is making it, takes a reason and is
  recorded. While the switch is off, the server's address and its discovery addresses answer as not
  found, and switching it off ends every connection. To connect, a person signs in as they always
  do, with the second factor their account needs, confirms it is them, and approves a page that
  names the assistant, the host they will be sent back to, with a warning when that is their own
  computer, and what the assistant will be able to read. The application is the authorization server
  for this one address: authorization code with PKCE (S256) only, redirect addresses matched
  exactly, the issuer returned with the code, tokens issued for this deployment's address and
  refused when issued for another, kept only as digests, an access token good for at most 15 minutes
  and a refresh token replaced at each use, where a replaced one presented again ends the
  connection. A client's metadata document is fetched over HTTPS, from public addresses only,
  without following redirects, within a size and a time limit. Each person sees their connections on
  their account pages, with the assistant, the day approved, the last use and the end, and ends any
  of them; administrators see every connection and end one with a reason. The server speaks the
  current revision of the protocol over HTTPS with one JSON answer to each request, no session and
  no stream, checks the request's headers against its body and its origin against the deployment's
  hosts, and also answers clients of the earlier revisions that open with a handshake. Each call is
  checked as the person stands at that moment: an account that is deactivated, no longer holds a
  role allowed to connect, has a password marked as compromised, lacks a second factor its rule
  requires, or whose portal access has ended gets no answer, and the application's session cookies
  are never accepted at this address. Each call is limited to the access the person approved for
  this connection. A newly enabled look-up or class needs that person's approval before an existing
  connection can use it. In this part an assistant can ask one thing, whom it acts for:
  the person's name and roles, the organization of a portal account, the laboratory's name and which
  kinds of look-up the connection may use. Nothing from a ticket or any other record leaves. Each
  approval, refusal, renewal, ended connection and call is recorded, append-only, with the account,
  the connection and its assistant, what was asked for by name, the outcome and the request
  identifier, never the content of a request or of an answer; the audit review workspace lists them
  with its filters and its export. The Security settings page states whether assistant access is on
  and who set it, and the safeguards reference says what the application does.
- **Basis:** the Model Context Protocol specification, revision 2026-07-28: one address that accepts
  POST and answers in JSON, no session, a discovery call every server answers, request headers that
  match the body, and authorization as an OAuth 2.1 resource server with protected resource metadata
  (RFC 9728), authorization server metadata (RFC 8414), resource indicators (RFC 8707), the issuer
  in the authorization response (RFC 9207) and client ID metadata documents (an Internet-Draft, not
  yet a standard); the same revision deprecates registration of clients by the clients themselves.
  45 CFR §164.312(a)(2)(i) (unique user identification), §164.312(b) (audit controls), §164.312(d)
  (person or entity authentication) and §164.312(e)(1) (transmission security).
- **Depends on:** nothing unbuilt. The public demonstration allows no assistant unless its operator
  names one in a deployment setting, so the tests stand in for a connection.
- **Leaves out:** look-ups of records, which are part 2; registration of clients by the clients
  themselves; tokens a person copies into a client by hand; the protocol's resources, prompts,
  subscriptions and streams; a connection for a system instead of a person, which is the inbound
  API; assistants approved through the laboratory's identity provider, which is being explored; and
  a model the application calls itself, which is [not planned](#not-planned).

### Assistant access (MCP), part 2: look-ups

- **Delivers:** look-ups an assistant makes as the person, each with fixed wording, a described
  input and a described answer. For staff: find tickets by number, status, category, team, assignee,
  client organization, priority, service clock state and dates, and open one ticket; find client
  organizations by name or account code and open one with its sites; and, where its module is on,
  find and open nonconformances, CAPAs and their actions, the controlled documents in effect with
  their versions and review dates, the person's own To read list, and internal audits with their
  findings. For portal accounts, where the laboratory lets them connect: find and open the tickets
  their portal lists, and read the service menu. The list of look-ups an assistant is given is the
  list that person may use at that moment. Every look-up applies the rules of the page that shows
  the same record: role, capability, team and category, organization and sites, and the module's
  switch. A record the person may not open, another organization's included, answers as not found. A
  ticket in a restricted category is never found or returned through an assistant, whoever asks.
  Answers come in pages of at most 50 rows in a stated order, and each record carries the address of
  its page in the application. Every field a look-up can return is declared in one class: record
  facts (numbers, statuses, categories, priorities, teams, organizations by name and account code,
  dates and service clock state); text people wrote (subjects, replies, internal notes for staff,
  resolutions, complaint and quality record text, and form answers); links to records in the
  laboratory's other systems; and contact details. Record facts are returned when a look-up is on.
  The other three classes start off. The Assistant access page explains that text, dates and
  external record links can contain patient information even when a field has no patient mark. The
  laboratory enables a look-up or class in this part only where the fields it returns carry no
  patient information. Field declarations cannot establish that a particular value is free of it.
  A field with no class is never returned, and a test fails the build when a look-up would return
  one. Patient-marked answers and person-level keys are in no class in this part: they are never
  returned, masked or not, and no look-up searches them. The administrator also switches each group
  of look-ups on or off (tickets, client organizations and each quality module), and the page lists,
  for every look-up, the fields it returns under the settings as they stand, from the declarations
  the server itself uses. The wording of a look-up and the server's instructions to an assistant are
  fixed text in the code and never contain anything from a record. Each look-up is recorded as in
  part 1, with the record opened or the number of rows returned and the classes included, never the
  search text or what was returned; opening a ticket also writes that ticket's access record, marked
  as read through an assistant, so Who opened it shows it.
- **Basis:** 45 CFR §164.502(b) and §164.514(d)(2) and (3) (minimum necessary uses and
  disclosures), and §164.312(b) (audit controls). The Model Context Protocol
  specification, revision 2026-07-28, on tools (inputs validated, access controlled and calls
  limited by the server; the list of tools may differ with the authorization presented; a described
  answer is checked against its description); OWASP API Security Top 10 (2023), API1 and API3
  (authorization for each object and each property).
- **Depends on:** assistant access, part 1. Where staff access by team is built, look-ups follow it,
  as every list does.
- **Leaves out:** files and their content; the audit history of a record, Who opened it and the
  audit review workspace; accounts, roles, grants and settings; counts and indicators, which belong
  to the pages that define them, so assistant access adds no figure of its own; search across all
  text; patient information, which is part 3; and changes, which are in Later.

### Assistant access (MCP), part 3: patient information

- **Delivers:** the choice to let an assistant receive patient-marked answers and person-level keys,
  off at the start and separate from every other setting ([open decision](#open-decisions) 32). An
  administrator turns it on for one allowed assistant at a time, after recording for that assistant,
  with a reason, that the laboratory has a written agreement covering patient information sent to
  the service behind it. The application records the statement, who made it and when, and judges
  nothing. A connection then carries patient information only while all of these hold at the moment
  of a call: the setting is on for that assistant; the person holds the patient-information
  capability, within its end date; the person approved patient information for this connection, on a
  consent page that says so, after confirming it is them; and the ticket is one they may open. A
  patient-marked answer or a person-level key is returned only when asked for by name on one ticket,
  one value to a call, never in a list or a search result, and each value returned writes the access
  record and the audit event a reveal on the page writes, marked with the assistant it was sent to.
  Search by an exact key is not offered. Emergency access never applies through an assistant.
  Removing the capability, the statement or the setting stops it at the next call. The audit review
  workspace counts, by person, patient information sent to assistants beside patient information
  shown.
- **Basis:** 45 CFR §160.103 defines business associates. For disclosures to a business associate
  where §164.502(e) applies, the required assurances are documented as set out in §164.504(e).
  See §164.502(b) for minimum necessary disclosures and §164.312(b) for audit controls. The
  safe harbor in §164.514(b)(2)(i) lists dates, record numbers and other unique codes among its
  identifiers. Text and links that name a specimen or an order can carry patient information
  without a name. The laboratory determines whether it needs an agreement and whether the
  agreement covers the disclosure.
- **Depends on:** assistant access, part 2.
- **Leaves out:** judging an agreement or a provider; removing identifiers from text; patient
  information for portal accounts; tickets in restricted categories; and several values in one
  answer.

### Approval steps on ticket forms

- **Delivers:** an approval step on a ticket form, set by an administrator. A step has a name, what
  the approver is asked to check, and its approvers: named staff, the members of a team or both, any
  one of whom decides. A ticket raised with the form, on the desk or in the portal, waits for the
  decision from that moment. A step added or changed applies to tickets raised afterwards. For a
  restricted category the approvers are chosen among the people who can open its tickets.
- **The wait:** it is shown beside the ticket's status and is not a status of its own, so a ticket
  can wait for a decision and wait on the client while the approver asks a question. A ticket is not
  resolved while a step waits. The ticket list filters by approval state.
- **Approvers:** each approver has a To decide list, which is a row of their My work dashboard, and
  gets an email notice with no ticket content. The person who raised a ticket that has no client
  organization never decides it. A step none of whose approvers is active is marked on the ticket and
  on the form's page, for supervisors and administrators to act on.
- **The decision:** approved, approved with changes or declined, with a reason for the last two and
  an optional reply to the client. It is kept with the form answers as they stood, never changed
  afterwards. A correction of a form answer after the decision marks the decision as made before the
  change.
- **Withdrawing and deciding again:** the assignee or a supervisor records that the request was
  withdrawn, with a reason, which ends the step. One of the step's approvers or a supervisor asks for
  a decided step to be decided again, with a reason, for an appeal or a change in what was asked.
  Every decision is kept.
- **In the portal:** the client sees waiting for a decision, approved or declined, and is told by the
  notice sent today.
- **Basis:** 42 CFR §493.1242(a) and (c) (written policies for specimen referral; referral only to a
  CLIA-certified laboratory or an equivalent); ISO 15189:2022 §6.8.2 (referral laboratories and
  consultants) and §7.2.3 (requests, oral requests confirmed within a given time); ISO/IEC
  17025:2017 §7.1.1, §7.1.4 and §7.1.8 (requests reviewed for defined requirements, capability and
  suitable methods; differences resolved before work begins; records of reviews kept), with its note
  that the review can be simpler for internal or routine customers; TNI 2016 Volume 1 Module 2 §4.4;
  WHO Technical Report Series 1052, Annex 4 (a test request reviewed before testing, and the review
  recorded). No rule read asks for an approval step, names who approves or sets a time. Published
  accounts of referred test review, add-on tests and requests for analysis are the evidence for the
  outcomes and for what the laboratory sets ([Sources](#sources)).
- **Depends on:** nothing unbuilt.
- **Leaves out:** more than one step on a form and steps that apply only to some tickets, which are
  the next item; time targets and reminders, which follow it; a decision that needs several people
  or a share of them, and steps that run side by side; a deputy for an absent approver, since a step
  names as many approvers as the laboratory wants; decisions by email or by a link that needs no
  sign-in; approvers outside the laboratory, which is approval by the client organization; the
  password entered again at a decision, which is signed approval decisions; approval steps on
  records other than tickets, which have their own; and placing or changing the order in the
  laboratory's LIS or LIMS, where the test itself is ordered, cancelled and reported.

### Approval steps by condition and in order

- **Delivers:** up to three approval steps on a ticket form, decided in the order the administrator
  gives. Each is asked only once the step before it is approved, and a decline ends the steps after
  it.
- **Conditions:** a condition on a step makes it apply only to some tickets. A condition can be a
  choice answered with one of the listed values, a number at or above a value the laboratory enters,
  a confirmation ticked, a catalog item ordered, or the ticket's priority. Up to three such tests
  can be set, and all must hold. A step whose condition does not hold is recorded as not needed,
  with the answers that made it so. While a step waits or has not started, a correction of an answer
  its condition reads works the condition out again. After the step's decision, the correction marks
  it as made before the change, as it does under approval steps on ticket forms.
- **The form's page:** it shows each step with its condition in words, and the form can be tried
  against sample answers.
- **Basis:** the same as approval steps on ticket forms. In the accounts read, review applied to
  some requests only: tests on a restricted list, every unlisted order, a cost at or above an amount, a result not
  expected before discharge, rush work, hazardous samples, or work to be subcontracted. Where there
  was more than one level they followed one another, such as the laboratory, then the person who
  pays, then the department. ISO/IEC 17025:2017 §7.1.1 c) (the customer told of work an external
  provider will do, and approving it).
- **Depends on:** approval steps on ticket forms.
- **Leaves out:** conditions written as formulas or scripts; conditions over the client
  organization, its type or its site, which come with approvers by rule and table; steps that run
  side by side, a step that sends a ticket back
  to an earlier one, amounts or lists shipped as defaults ([open decision](#open-decisions) 4), and
  looking up a test's price or its place on a formulary in another system.

### Approvers by rule and table

- **Delivers:** an approval step can take its condition and its approvers from the rules. Its
  condition can use the groups and the tests of routing rules, the client organization, its type
  and its site included. Its approvers can come from a lookup table: the row that matches the
  ticket names staff, a team or both, in place of the list on the step.
- **Skipping a step:** which steps a ticket needs is worked out before the first is asked. A step
  that no condition or table row asks for is recorded as not needed, with the rule or the row that
  made it so. While a step waits or has not started, a correction of an answer works it out again,
  as approval steps by condition and in order has it. A step already decided is never skipped.
- **Events:** a decision recorded on a step becomes an event for rules on ticket changes, so a rule
  can move an approved ticket to a team or tell people.
- **Checks:** a row whose approvers are all inactive marks the step as one with no active approver,
  as today. For a restricted category a row may name only people who can open its tickets, checked
  at import and again when the step is asked.
- **Basis:** the same as approval steps by condition and in order. In the accounts read, who
  approved depended on the test, its cost and who asked. No action that skips an approval was found in the products
  read: a request that needs none does not reach the step.
- **Depends on:** approval steps by condition and in order; lookup tables for rules.
- **Leaves out:** a rule that approves or declines ([open decision](#open-decisions) 16); skipping
  a step that waits; more than three steps; steps that run side by side; and approvers taken from a
  personnel directory.

### Approval targets and reminders

- **Delivers:** an optional time for each approval step, in hours on one of the laboratory's
  business calendars or around the clock, counted from the moment the step is asked. A step past its
  time stays waiting: nothing is approved, declined or closed by time.
- **Showing and counting:** the To decide list and the ticket show when each decision is due and
  which are past it. The Desk oversight dashboard counts the decisions past their time by team.
- **Reminders:** reminders go to a step's approvers at an interval the laboratory sets, and one
  notice goes to supervisors when a step passes its time. Both go through the outbox with no ticket
  content.
- **Service targets:** a setting on each service target says whether the resolution clock pauses
  while a decision waits, as it has for waiting on a third party. It is off by default.
- **Basis:** the laboratories' own times differed: one business day for review in one policy, two
  hours for a signature in another, a monthly committee in a third. Long reviews can outlast a
  specimen's stability, so a waiting decision is shown and chased. ISO 15189:2022 §7.2.7.2 (time limits for requesting additional examinations).
- **Depends on:** approval steps on ticket forms; scheduled jobs and the notification outbox.
- **Leaves out:** a default time ([open decision](#open-decisions) 4); a decision made by time
  passing ([open decision](#open-decisions) 16); passing a step to another approver on a schedule;
  time limits by specimen stability, which the laboratory's LIS knows; and a time for the client's
  own approver.

### Tasks on a ticket

- **Delivers:** tasks on a ticket, for work that several people or teams do before it can be
  resolved. A ticket is resolved only when each task is done or cancelled. Tasks are for staff and
  are never shown to clients. On a ticket in a restricted category a task goes only to people who
  can open it.
- **A task:** it has a title, a team, an optional person on that team, an optional due date and a
  note. The assignee, a member of the ticket's team or a supervisor adds it. Its person, a member of
  its team or a supervisor marks it done with what was done, or cancels it with a reason. A task is
  never deleted. Each change to a task is a change to the ticket, recorded in its timeline.
- **Lists and notices:** a ticket form can have a task list, created with each ticket raised with
  it. My tasks and team task lists show overdue first. My tasks is a row of My work, and overdue
  tasks by team appear on Desk oversight. A person given a task gets an email notice with no
  content.
- **Basis:** a request approved is often work for several teams: in the accounts read, a new test
  for the menu needed a contract, set-up in the laboratory's systems, billing codes and notice to
  users over weeks or months, and a published model practice for changing a test menu lists the
  people who each sign their part. ISO/IEC 17025:2017 §7.1.6 (a contract amended after work has
  begun is reviewed again and the change communicated to all affected personnel).
- **Depends on:** nothing unbuilt.
- **Leaves out:** tasks that wait for other tasks, tickets inside tickets, tasks for clients, time
  worked on a task, repeating tasks, which are recurring checklists, and tasks created when a step
  is approved, which come with the request presets.

### Request presets with approval steps

- **Delivers:** ticket forms that an administrator loads with the presets, in the categories the
  presets already have or add. Each form has its fields, its steps by name with their conditions
  left for the laboratory to fill, and its task list. A step with no approver asks nothing, so
  loading a preset changes no ticket until the laboratory names its approvers. A form's task list can
  be created when its last step is approved, not when the ticket is raised. Forms refer to orders,
  samples and reports by number, as links. A laboratory's own departments or project teams are
  client organizations, so their people ask through the portal.
- **For every laboratory:** an add-on to work already received, a rush or priority request, a retest
  or re-analysis, an amended or reissued report, and keeping, returning or releasing samples.
- **For clinical laboratories:** a referred (send-out) test that needs review, a new test for the
  menu, and acceptance of a specimen that cannot be collected again.
- **For environmental, food and manufacturing laboratories:** a request for analysis, with the
  samples and their count, the tests or the problem to solve, the date needed, hazards, and what to
  do with the samples afterwards; and work to be subcontracted.
- **For internal requesters of any laboratory:** a change to a test, a client or a report in the
  laboratory's systems, and technical support.
- **Basis:** the fields come from request forms and procedures that laboratories publish, and the
  rule each concerns is named in its help: 42 CFR §493.1241(b) (an oral request followed by a
  written or electronic authorization asked for within 30 days) for add-ons; §493.1242(c) and
  §493.1291(i) for referred tests; §493.1291(k) (the user told promptly of an error in a report, a
  corrected report issued, and the original kept) for amended reports; ISO/IEC 17025:2017 §7.8.8
  and ISO 15189:2022 §7.4.1.8 (the change identified, with the reason); ISO 15189:2022 §7.2.6.2 for
  a specimen accepted as an exception; FDA, Investigating Out-of-Specification Test Results (2022),
  on retesting under a procedure the quality unit approves, where drug CGMP applies.
- **Depends on:** approval steps by condition and in order; tasks on a ticket.
- **Leaves out:** approvers, amounts, test lists and times, which the laboratory enters
  ([open decision](#open-decisions) 4); issuing the corrected report, ordering or cancelling the
  test and recording the result, which stay in the laboratory's systems; quotes, prices and
  chargeback; and forms for instrument repair, which wait for the equipment register.

### Signatures at the level of OpenBGA QM LIMS

- **Delivers:** one sign-off record for every signature. Audit reviews and access reviews also use
  it from then on, while the reviews already signed stay as signed. A command, a line on Security
  settings and the scheduled job take every sign-off's checksum again and report any that no longer
  matches.
- **At each signing:** the username and the password typed again, and a code from the authenticator
  app where the laboratory requires it for signing. Failed signings are limited for each account,
  apart from the sign-in limit, and after the limit signing is refused for a period the laboratory
  sets. Each refused signing is recorded as a change event as well as in the sign-in history, so
  audit review lists it.
- **What a sign-off holds:** the factors given, how the session signed in and the revision of the
  record signed. Signing is refused when the record changed after the form opened, as for documents
  today.
- **Meanings:** Approved, Reviewed, Acknowledged, Verified and Rejected. A CAPA action's verification
  is signed with the meaning Verified. A rejection can be signed where a step can be refused, such as
  a document version returned or a CAPA plan not approved.
- **Signer who did the work:** a laboratory setting for each kind of signature refuses a signer who
  wrote or did the work signed. It is on by default for document approval, CAPA plan approval and
  closing, action verification and audit reports, and is turned off only with a reason
  ([open decision](#open-decisions) 11).
- **Display:** the signer's printed name, the meaning, and the date and time with the time zone
  appear on each signed record's page, its printable view and each export of it.
- **Basis:** where Part 11 applies, 21 CFR §11.10(g) (authority checks), §11.50 (the printed name,
  date and time and meaning in every human readable form of a signed record), §11.70 (signatures
  linked so they cannot be copied to falsify another record), §11.100(a) (a signature unique to one
  person and never reused or reassigned), §11.200(a)(1) (two distinct components, such as an
  identification code and a password, all of them at a signing outside one continuous period of
  controlled access) and §11.300(d) (attempts at unauthorized use detected and reported). The
  product records who signed what, when and with what meaning. It never says "Part 11 compliant",
  "validated" or "certified".
- **Depends on:** nothing unbuilt. It changes every signature built before it.
- **Leaves out:** a signing PIN apart from the password ([open decision](#open-decisions) 3),
  biometric signatures, signatures with certificates or through outside services, and the
  certification a laboratory sends to FDA under §11.100(c), which is its own.

### Record history at the level of OpenBGA QM LIMS

- **Delivers:** a reason for every change to a quality record, its actions and the laboratory's
  quality settings after the first save, chosen from a list the laboratory keeps or typed. A change
  without one is refused.
- **History view:** each record's history is shown field by field, with the value before and after,
  the person, the time and the reason, on nonconformances, CAPAs, audits, documents and ticket form
  details. Two revisions of a record can be compared side by side. On the form that signs an
  approval, a closing or a review, the record's history since its last signature is shown.
- **Export:** a record's printable view and export carry its history and its signatures, in a
  readable and a CSV form, and each export is recorded.
- **Checks:** a test fails when a service that changes a stored record writes no change event. A
  check, by command and on Security settings, confirms that the database triggers that keep history
  append-only are present and enabled.
- **Basis:** where Part 11 applies, 21 CFR §11.10(b) (accurate and complete copies in human readable
  and electronic form) and §11.10(e) (secure, computer-generated, time-stamped audit trails of the
  entries and actions that create, modify or delete records, where a change does not obscure what
  was recorded before); FDA, Part 11 Scope and Application (2003), on enforcement discretion for
  audit trails while the predicate rules still apply; FDA, Data Integrity and Compliance With Drug
  CGMP, Questions and Answers (December 2018), Q1 (an audit trail that lets the course of events be
  reconstructed) and Q7 (whoever reviews a record reviews its audit trail); FDA, Electronic Systems,
  Electronic Records, and Electronic Signatures in Clinical Investigations, Questions and Answers
  (October 2024), Q12 (the old and new value, who and when, and the reason for the change); ISO/IEC
  17025:2017 §7.5.2 and ISO 15189:2022 §8.4.2 (original and amended data kept, with the date, what
  changed and who changed it).
- **Depends on:** signatures at the level of OpenBGA QM LIMS.
- **Leaves out:** sealing the history against whoever controls the database, which is tamper-evident
  audit records, and validation records of the system, which are being explored.

### Inbound API, part 1: tokens and nonconformances

- **Delivers:** a versioned JSON API over HTTPS for systems the laboratory connects, the OpenBGA
  products first. Calls are limited per token and in size. With the nonconformance module off, its
  calls answer as not found and keep nothing.
- **Connected systems and tokens:** an administrator registers each connected system, as an external
  system of kind OpenBGA product or other, and issues it tokens. Each token is shown once and stored
  only as a digest, with its scopes and an expiry of at most 366 days. It is revoked with a reason.
  Two can be valid at a time, so one can replace the other without a gap. A token's calls act as an
  account of the system's own, which holds no role and no staff capability.
- **Scope to open:** a system opens a nonconformance with a title, what happened, a source, a
  proposed severity, an area, a reference to its own record (record type, identifier and address)
  and the name of the person who raised it there, as text. The record arrives Open for a supervisor
  to choose its owner, like one raised by staff, and shows which system and record it came from. The
  answer gives its number, status and the address of its page in Lab Ops.
- **Scope to read:** the system reads back, for records it opened or that carry its reference, the
  number, status, whether reported results were affected, the CAPAs linked with their numbers and
  statuses, the closing date, the effectiveness result and the address of the record's page. Staff
  of the calling product follow that address after signing in to Lab Ops. The API never returns the
  record's other text, its people, files or tickets.
- **Scope to link:** the system adds a reference to another of its records, such as an impact
  assessment, which the CAPAs linked to that nonconformance show.
- **Safe retries:** each call that changes something carries an idempotency key. The same key with
  the same body returns the first answer, and the same key with another body is refused.
- **Audit trail:** each call that changes something writes a change event naming the system, the
  token by its identifier (never its secret), the key and the request identifier. Each read writes an
  access record, append-only, with the token, the scope, the record and the result, never what was
  returned. Both are listed in the audit review workspace.
- **Checking what a token may do:** any valid token can read what it may do at that moment: its
  scopes, its expiry, and whether each module its scopes cover is switched on. A caller can then
  tell a module switched off from a wrong address or a record not found. This read is recorded like
  the others.
- **Refused:** a field the API does not list, a person-level link and a patient-marked value.
- **Basis:** 45 CFR §164.312(b) (audit controls), §164.312(d) (person or entity authentication),
  §164.502(b) and §164.514(d) (minimum necessary); OWASP API Security Top 10 (2023), API1 to API5
  (authorization checked for each object, each property and each function on every call;
  authentication; limits on resource use); RFC 6750 §5.3 (bearer tokens sent over TLS only, never in
  a page address, and limited in scope and audience; it advises lifetimes of an hour or less, which
  these tokens exceed, so each is scoped to one system, expires, and is revoked or replaced by the
  administrator); the Internet-Draft draft-ietf-httpapi-idempotency-key-header-09, not yet a
  standard (one key for one request body; a key reused with another body refused).
- **Depends on:** nothing unbuilt, and nothing in the other products. The API works with no system
  connected, and Lab Ops calls no other product in this part.
- **Expected caller:** OpenBGA QM LIMS, which is expected to open a nonconformance from an
  out-of-specification investigation or an impact assessment, with a token the laboratory's Lab Ops
  administrator issues. It keeps the number it gets back in that record's quality reference and
  shows the status it reads. Where Lab Ops is not installed or does not answer, it keeps its
  reference as text and tries again with the same key. Which product keeps deviations and CAPA for
  work done in QM LIMS is [open decision](#open-decisions) 12.
- **Leaves out:** calls from Lab Ops to other products and notices of changes, which are outbound
  webhooks; opening or changing CAPAs through the API; single sign-on between products; and patient
  information in either direction ([open decision](#open-decisions) 5).

### Inbound API, part 2: ticket links

- **Delivers:** with a links scope, a system creates or updates typed links to its records on
  tickets, one at a time and in bulk, and finds the tickets that carry a link to one of its records.
  It can also send optional snapshots of fields the administrator allows, which expire. A laboratory
  system can then push the links staff now enter by hand. Each call is recorded as in part 1.
- **What is refused:** tickets in restricted categories are never found, returned or linked, and
  patient-marked values are refused. Person-level links are accepted only from a system the
  administrator allows to send them ([open decision](#open-decisions) 5). They are masked like those
  staff enter, and never returned.
- **Depends on:** inbound API, part 1.
- **Leaves out:** reading from a laboratory system on demand, and HL7 or file parsing.

### Inbound API, part 3: supply orders and pickups

- **Delivers:** with an orders scope, a system reads the supply orders and pickups, meaning tickets
  in the categories the administrator lists for it, of the client organizations whose account codes
  it gives. It reads them by ticket number or by its own reference, and lists those changed since a
  given time. An organization is matched only by the account code the laboratory gives it in both
  products, and a code that matches none is refused.
- **What it reads:** the ticket number and status, the organization's account code, the site, the
  items with their catalog codes and quantities, and the answers to the fields the administrator
  lists for it. In the presets those fields are the deliver-by date the client asked for, shipped on
  and tracking number of a bottle kit order, and the ready time, container count, courier and picked
  up at of a pickup. It never reads internal notes, other staff-only fields, patient-marked values,
  contacts' details or the conversation, and never a ticket in a restricted category.
- **Links:** with a link scope, the system attaches a reference to its own record, such as a
  chain-of-custody form or a sample receipt, to the ticket as a typed link that staff see.
- **Basis:** 45 CFR §164.502(b) (minimum necessary); OWASP API Security Top 10 (2023), API3 (only
  the properties a caller needs returned).
- **Depends on:** inbound API, part 1, and nothing in the other products.
- **Expected caller:** OpenBGA Environmental LIMS, which is expected to read a client's orders and
  pickups and link its chain-of-custody and sample receipt records to them. Where Lab Ops is not
  installed or does not answer, its receipt works as it does today, with the order number typed by
  hand. Which product takes bottle kit orders is [open decision](#open-decisions) 13.
- **Leaves out:** opening or changing orders and pickups through the API, fulfilment status beyond
  the ticket's status, which comes with the fuller supply orders, and stock.

### Training records

- **Delivers:** training records with a topic or document version, date, method, trainer, attendees
  and an optional expiry or repeat interval the laboratory sets. Optional record types carry the
  fields their rules name, for bloodborne pathogens, hazardous-materials shipping, and privacy and
  security training. The reviewer of a training record is never the person trained. A person's
  acknowledgements and training appear on one list.
- **Basis:** 21 CFR §211.25(a); 29 CFR §1910.1030(g)(2), (h)(2); 49 CFR §172.704(c)(2), (d); 45 CFR
  §164.530(b) and §164.308(a)(5)(i); ISO/IEC 17025:2017 §6.2.5.
- **Depends on:** read acknowledgement of documents.
- **Leaves out:** courses, quizzes, certificates, and blocking any work on training.

### Staff access by team

- **Delivers:** a laboratory setting that limits each staff account to the tickets of its own teams.
  Supervisors read across teams as they do now, and an explicit grant covers staff who work every
  team. It is off by default, so a small laboratory sees no change. Every list, search, count,
  timeline and notice follows the same scope. Where approval steps and tasks are built, a person
  asked to decide a ticket, or holding a task on it, opens that ticket while the step or task is
  theirs, in a category that is not restricted.
- **Basis:** 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary: which classes of people need
  access, and to what).
- **Depends on:** nothing unbuilt.
- **Leaves out:** staff scope by client organization, and per-field rules beyond the
  patient-information capability.

### Privacy requests and identity verification

- **Delivers:** a restricted Privacy requests group of categories, available to every laboratory
  type. Its forms cover a request for access to records, an amendment, a restriction or confidential
  communication, an accounting of disclosures and a privacy complaint. Each request records the date
  received, a due date from a period the laboratory sets, one extension with its reason, the
  decision, who made it and when the person was told. On any logged contact or ticket, a record shows
  how the requester's identity and authority were checked, from options the laboratory lists. It is
  part of an optional privacy records module.
- **Basis:** 45 CFR §164.524, §164.526, §164.522, §164.528, §164.530(d) and §164.514(h). The period
  for access is 30 days today. A final rule filed for publication on 2026-11-19 (FR Doc. 2026-23429)
  shortens it to 15 calendar days, with compliance due 240 days after publication. The product ships
  neither period.
- **Depends on:** nothing unbuilt.
- **Leaves out:** deciding what belongs to a designated record set, producing the records, and
  letters of denial. Also preset periods, until the maintainers decide whether a preset may carry a
  rule's period when it names its source ([open decision](#open-decisions) 4).

### Disclosure log

- **Delivers:** a disclosure record on a ticket or a person-level link, with the date, who received
  the information and their address if known, a short description of what was disclosed, and its
  purpose or a reference to the request. It is visible only with the patient-information capability.
  An accounting for one person over a chosen period is exported for the laboratory to send. It is
  part of the privacy records module.
- **Basis:** 45 CFR §164.528(a)(1), (b)(2), (d) (what an accounting holds, for the six years before
  the request). Which disclosures must be accounted for is the laboratory's decision, and the rule
  excludes many.
- **Depends on:** privacy requests and identity verification.
- **Leaves out:** deciding whether a disclosure is accountable, and disclosures made from other
  systems.

### Security incident and breach assessment records

- **Delivers:** a restricted incident record (`INC-000123`). It holds what happened, when and how it
  was discovered, the records and systems involved as links, containment and mitigation with dates,
  and the outcome. An assessment section holds the four factors the rule lists, the conclusion, who
  reached it and when. The record also holds the dates of notice to individuals, the Secretary of
  Health and Human Services and the media where given, and corrective actions through a linked
  nonconformance or a CAPA. A yearly list of incidents serves the laboratory's own reporting. The
  product records the assessment and decides nothing. It is part of the privacy records module.
- **Basis:** 45 CFR §164.308(a)(6)(ii) (document security incidents and their outcomes, required);
  §164.402 (the risk assessment and its four factors); §164.404, §164.406, §164.408 and §164.410
  (notice without unreasonable delay and within 60 calendar days of discovery; a log of breaches
  that affect fewer than 500 people); §164.414(b); §164.530(j).
- **Depends on:** nonconformance and corrective action.
- **Leaves out:** drafting notices, counting a deadline by default, and detecting incidents.

### Encryption of sign-in secrets and patient information

- **Delivers:** authenticator secrets, recovery codes, person-level link keys and patient-marked
  answers stored encrypted with a key the deployment supplies outside the database, so that a
  database dump holds ciphertext. Exact-key search keeps working through a keyed digest. Each value
  carries a key identifier, and a command rotates the key and re-encrypts. The security settings
  page reports whether a key is set. A new migration converts existing values and respects the
  triggers protecting history.
- **Basis:** 45 CFR §164.312(a)(2)(iv) (encryption and decryption, addressable). Proposed and not in
  force: encryption of all patient information at rest and in transit (90 FR 898, proposed
  §164.312(b)(2)).
- **Depends on:** security settings and safeguards reference.
- **Leaves out:** encryption of file contents and free text, which rest on storage encryption by the
  host, and integration with a key management service.

### Tamper-evident audit records

- **Delivers:** change events, access records, sign-in history and sign-offs sealed in batches by
  the scheduled job. Each seal carries a hash of its records and of the seal before it. A command,
  and a line on the security settings page, verify the chain and report any gap or alteration. An
  operator can keep a signed copy of the latest seal outside the database.
- **Basis:** 45 CFR §164.312(c)(1), (c)(2) (integrity, and a mechanism to corroborate that
  information has not been altered, addressable). Today whoever controls the database can disable
  the triggers that protect history.
- **Depends on:** scheduled jobs and the notification outbox; access records for sensitive reads;
  sign-in history and re-authentication.
- **Leaves out:** an external timestamping or notary service.

### Email channel: replies out, inbound by webhook

- **Delivers:** staff replies reach a ticket's contact by email as well as the portal. By default
  the email is the notice sent today, with no ticket content. It carries the reply text only where
  the laboratory allows it for a category, and never for a restricted category or a patient-marked
  value.
- **Inbound email:** it arrives through a provider webhook with a verified signature, threaded by
  message headers and then a signed reply address, with loop and sender checks. Mail from an
  unverified sender is held for review, and a new message from a known contact can open a ticket.
  Files that arrive are inspected like uploads.
- **Basis:** 45 CFR §164.312(e) (transmission security; encryption addressable). What an email may
  carry is the laboratory's decision.
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** mailbox polling, which is a Later item, rich-text composing, and email to people
  who are not a recorded contact. Also a mail route on the public demonstration, which waits for the
  maintainers to connect a provider and a domain: build and test against synthetic payloads in the
  provider's documented format.

### Reminders and due lists

- **Delivers:** a Due page for each person and team that gathers dated work from every module
  switched on: approval decisions and tasks on tickets, nonconformance and CAPA actions, extensions
  waiting for a decision, effectiveness checks, planned audits and responses to findings, document
  reviews, acknowledgements, training that expires, access reviews, privacy requests and laboratory
  certificates nearing their end date. Reminders go through the outbox at intervals the laboratory
  sets, and one notice goes to a supervisor when something passes its date. Each later item with a
  due date joins the same page.
- **My work:** the My work dashboard's group of dated quality work becomes one row that opens the
  person's Due page, with its overdue part and the oldest.
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** escalation chains, calendar feeds and text messages.

## Later

### Time worked on a ticket

- **Delivers:** staff record the time they worked on a ticket: the person, the date, the minutes and
  an optional note of what was done. They can enter it on its own or together with a reply, a note
  or a logged contact. The ticket shows the total time worked, the time by person, and the elapsed
  time from opening to resolution. A laboratory setting can ask for time before a ticket is
  resolved, for all categories or for chosen ones. It is off by default. A time entry is corrected
  with a reason and never edited. Time is for staff and is never shown to clients. The ticket list
  gains a column and a filter for time worked.
- **Depends on:** nothing unbuilt.
- **Leaves out:** a running timer, billing from time, payroll timesheets, and time on records other
  than tickets.

### Approval by the client organization

- **Delivers:** an approval step that the client decides. A staff member who manages portal access
  marks portal accounts as approvers for their organization or for some of its sites, and a step on
  a ticket form can be set to ask them. The step is asked when a ticket is raised in the portal or
  logged by staff for that organization. Any one approver decides it in the portal, approved or
  declined with a reason, and never the account that raised the ticket unless the laboratory allows
  it for that organization.
- **Amounts:** a number field the form names as the amount approved. Where the laboratory sets a
  margin, the step is asked again when a correction takes the amount beyond it.
- **No approver:** an organization with no approver is shown to staff on the ticket. They record the
  approval they received another way, with how and from whom.
- **Changes:** staff can start a step on an open ticket to ask the client's approver to agree to a
  change, such as work to be subcontracted or a departure from what was asked.
- **Basis:** in the accounts read, a request for analysis in an institutional or research laboratory
  is often approved by whoever pays, a principal investigator, a manager or a budget holder, before
  the laboratory starts, sometimes only above an amount, and again when the cost grows past what
  was agreed. ISO/IEC 17025:2017 §7.1.1 c) (the customer approves work given to an external
  provider) and §7.1.5 (the customer told of a deviation from the contract); TNI 2016 Volume 1
  Module 2 §4.5.
- **Depends on:** approval steps by condition and in order.
- **Leaves out:** amounts shipped as defaults, quotes, prices, purchase orders and invoices,
  approvers taken from a personnel directory, approval by a person with no portal account, and
  approval by email.

### Signed approval decisions

- **Delivers:** a setting on an approval step that makes its decision a signature. The approver signs
  as signatures at the level of OpenBGA QM LIMS ask, with the meaning Approved, or Rejected for a
  decline, over the form answers and the step as shown. The sign-off is listed on the ticket and in
  its export, and its checksum is taken again with the others. The setting is off by default.
- **Basis:** where a laboratory's own rules ask for a signed approval, such as the quality unit's
  approval of a retest under drug CGMP or a director's approval of a change to a test. Where Part
  11 applies, 21 CFR §11.50 and §11.70, as for signatures at the level of OpenBGA QM LIMS.
- **Depends on:** approval steps on ticket forms; signatures at the level of OpenBGA QM LIMS.
- **Leaves out:** signatures by portal accounts, and what that item leaves out.

### Competency and task authorization

- **Delivers:** a competency assessment per person and area, with the elements the laboratory lists,
  each with a date and method, the assessor and their role, the outcome, and the next due date from
  an interval the laboratory sets. Task authorizations record the person, test or area, who
  authorized it, the date and when it was withdrawn. The records are information only, never a gate
  on other work.
- **Basis:** 42 CFR §493.1413(b)(8)-(9), §493.1451(b)(8)-(9) and §493.1407(e)(14); ISO 15189:2022
  §6.2; ISO/IEC 17025:2017 §6.2. Training and performance reviews are not competency assessments
  (CMS, May 2025).
- **Depends on:** training records.
- **Leaves out:** checking anyone's qualifications, and authorization granted automatically from a
  competency. Also a starter assessment with the six federal elements and their timing, until the
  maintainers decide whether the product may ship one that names its source ([open
  decision](#open-decisions) 4).

### Client instructions library

- **Delivers:** a document type "instruction for clients" (collection, packaging, shipping,
  requisition help). The portal shows it from its approved effective version only, and ticket forms
  link to it.
- **Basis:** 42 CFR §493.1242(a), (d); ISO 15189:2022 §7.2.
- **Depends on:** controlled documents.
- **Leaves out:** search ranking, article feedback and templates.

### Reply templates

- **Delivers:** reply and note templates the laboratory writes, for one team or for all staff, with
  placeholders for the ticket number, the client's name and the laboratory's name. Staff choose a
  template in the composer and edit it before sending. A retired template stays on record.
- **Depends on:** nothing unbuilt.
- **Leaves out:** automatic replies, and templates that pull data from other systems.

### Ticket tags, followers and mentions

- **Delivers:** tags from a list the laboratory keeps, usable in filters and saved views. Staff can
  follow a ticket to receive its notices. Naming a colleague in an internal note notifies them,
  within what they are allowed to read.
- **Depends on:** nothing unbuilt.
- **Leaves out:** tags that clients can see or set, and following by portal accounts beyond today's
  notices.

### Desk reports and list export

- **Delivers:** monthly counts of tickets by team, category, client organization and channel;
  first-response and resolution targets met and missed; time to first response and to resolution;
  time worked on tickets by person, team, category and client organization; and complaints opened
  and closed.
- **Export:** each report and the ticket list can be exported as CSV within the reader's scope,
  without patient-marked values or person-level keys. Each export is recorded.
- **Shared definitions:** the figures of the Desk oversight dashboard keep their definitions here, so
  a week there and a month here count the same way.
- **Basis:** 42 CFR §493.1239 (ongoing quality assessment, documented); ISO 15189:2022 §5.5 d)
  (indicators such as turnaround achieved).
- **Depends on:** access records for sensitive reads, which record the exports; time worked on a
  ticket.
- **Leaves out:** charts beyond simple trends, delivery on a schedule, and a report builder.

### Request and approval counts

- **Delivers:** for each ticket form with an approval step, by month: tickets raised; each step's
  decisions as approved, approved with changes, declined, withdrawn or not needed; the median and
  longest time from asked to decided; and how many passed their time.
- **Also counted:** decisions by client organization; open tasks and tasks done late by team; and,
  where the form names one number field for it, the total of that field by outcome, so a laboratory
  can see what the requests it declined or changed would have amounted to.
- **Rules:** counts only, with no target. They are exported as CSV with each export recorded, and
  tickets in restricted categories are left out.
- **Basis:** 42 CFR §493.1239 (ongoing quality assessment, documented); ISO 15189:2022 §5.5 d). The
  published accounts of referred test review report these same counts: requests reviewed, the share
  cancelled or changed, and the cost they stood for.
- **Depends on:** desk reports and list export; approval targets and reminders; tasks on a ticket.
- **Leaves out:** counts by approver, prices taken from another system, and tickets in restricted
  categories, which wait for [open decision](#open-decisions) 14.

### Sample and requisition problem reasons

- **Delivers:** a reason list the laboratory keeps (labelling, volume, container, transport,
  requisition and others) on tickets in the sample problem and requisition categories. Counts per
  client organization, site and reason by month appear in desk reports and on the client's record, so
  that repeated problems from one site are visible.
- **Basis:** 42 CFR §493.1249(a)-(c) (preanalytic problems monitored, the effect of corrective
  actions reviewed, and the activity documented); §493.1242(a) (policies for specimen acceptability
  and rejection).
- **Depends on:** desk reports and list export.
- **Leaves out:** specimen-level data and the decision to reject, which stay in the laboratory's
  systems.

### Accessibility conformance

- **Delivers:** an automated accessibility check of every staff and portal page at phone and desktop
  widths in both themes, run with the browser journeys. The main journeys are reviewed with a
  keyboard and a screen reader, and what fails is fixed. An accessibility statement in `docs/` lists
  what was checked, against which criteria, and the known gaps.
- **Basis:** 45 CFR §84.84(b) (web content of recipients of HHS funding meets WCAG 2.1 Level A and
  AA from 2027-05-11 for recipients with fifteen or more employees and from 2028-05-10 for smaller
  ones). Whether a laboratory is a recipient is its own question.
- **Depends on:** nothing unbuilt.
- **Leaves out:** a third-party audit or certification.

### Client notices with acknowledgement

- **Delivers:** a notice to chosen client organizations, sites or organization types, with a title,
  text, effective dates and whether an acknowledgement is asked for. The portal shows it, and the
  outbox announces it with no content in the email. A list shows who has acknowledged and who has
  not, and staff can open follow-up tickets from it. A nonconformance can link a notice as the
  record that clients were told.
- **Basis:** 42 CFR §493.1291(k) (prompt notice of reporting errors) and §493.1234 (communication
  problems identified and documented); ISO 15189:2022 §6.7.1 (users told of changes that affect
  them).
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** results, corrected reports and patient information in a notice, and text messages.

### External assessments, licences and certificates

- **Delivers:** the certificates already kept in the laboratory profile extended to licences and
  accreditations, each with its issuing body, number, scope, dates, an owner and a file. An end date
  appears in the due lists.
- **Assessments:** an assessment record for an inspection or accreditation visit holds its date, the
  body and its findings, recorded like the findings of an internal audit. Each finding has its
  reference, due date, owner and plan of correction, and can open a nonconformance or a CAPA for the
  corrective action.
- **Basis:** 42 CFR §493.1816(a)-(b) (a plan of correction acceptable in content and time frames;
  deficiencies corrected within 12 months) and §493.1773 (records available to inspectors).
- **Depends on:** internal audits, part 1; controlled documents.
- **Leaves out:** accreditors' portals, tables of accredited scope, and checking a certificate with
  its issuer.

### Proficiency testing

- **Delivers:** a proficiency testing event with its program, due date, analyst, attestation
  sign-offs by the analyst and the director, score, acceptable or not, and evaluation. An
  unacceptable result opens a nonconformance.
- **Basis:** 42 CFR §493.801(b), §493.803 and §493.1236.
- **Depends on:** nonconformance and corrective action; controlled documents.
- **Leaves out:** programs' scoring rules and charts.

### Quality indicators

- **Delivers:** indicators the laboratory defines, each with a name, what it counts, a target, an
  owner and a review interval. Values are calculated monthly from tickets, service clocks,
  complaints, sample problem reasons and nonconformances, or entered by hand with a note for figures
  held elsewhere. A review record for each period holds the action decided.
- **Basis:** 42 CFR §493.1239, §493.1249, §493.1289 and §493.1299 (quality assessment of each phase,
  documented); ISO 15189:2022 §5.5 d) and §8.8.2.
- **Depends on:** desk reports and list export; nonconformance and corrective action.
- **Leaves out:** statistical process control and figures pulled from other systems.

### Management review and service report

- **Delivers:** a review record with minutes, decisions and action items, and a summary of counts
  from the other modules. A service report shows tickets, targets met and complaints by client
  organization and month.
- **Basis:** ISO/IEC 17025:2017 §8.9; ISO 15189:2022 §8.9.
- **Depends on:** full CAPA, part 4; internal audits, part 2; proficiency testing; quality
  indicators.
- **Leaves out:** dashboards beyond counts.

### Personnel credentials and position descriptions

- **Delivers:** the part of a personnel record a laboratory holds itself, on one page per staff
  member. It has credentials (licence, certification, degree or other) with the issuer, number,
  dates and a file; a position description linked to a controlled document; and the training,
  competency and authorization records already kept. End dates join the due lists. The page is
  visible to the person, their supervisor and administrators.
- **Basis:** 42 CFR Part 493 Subpart M (personnel qualifications); ISO 15189:2022 §6.2.5; 21 CFR
  §58.29(b).
- **Depends on:** training records; competency and task authorization.
- **Leaves out:** leave, appraisal, pay, health and disciplinary records, which belong in a
  personnel system, and checking a credential with its issuer.

### Change control and planned deviations

- **Delivers:** a change record with its description, reason, assessment of effect, approver,
  effective date, and the documents and training it touches. It closes when those are done. A planned
  deviation is the same record marked as a departure, with its justification, its limit in time or
  scope, and its approver.
- **Basis:** 21 CFR §58.81(a) and §211.100(b) (changes authorized; deviations recorded and
  justified); ISO 15189:2022 §5.5 c).
- **Depends on:** controlled documents; CAPA records, whose actions can open a change record.
- **Leaves out:** multi-stage routing, and validation plans, which are Lab eVal, under Next.

### Declarations of impartiality and confidentiality

- **Delivers:** a declaration the laboratory words (confidentiality, impartiality, interests to
  disclose, data integrity), assigned to staff at a repeat interval it sets and signed with a
  sign-off. A supervisor reviews a disclosed interest.
- **Basis:** ISO 15189:2022 §4.1 and §4.2.3; ISO/IEC 17025:2017 §4.1 and §4.2.
- **Depends on:** read acknowledgement of documents.
- **Leaves out:** monitoring of relationships.

### Recurring checklists

- **Delivers:** checklist templates with items, an interval and an assignee or team, for daily,
  weekly and monthly maintenance, storage checks, safety rounds and opening or closing duties. The
  scheduled job creates dated runs. Each item is marked done, failed or not applicable with a
  comment, and the run is signed. Overdue runs appear in the due lists, and a failed item can open a
  ticket or a nonconformance.
- **Basis:** 42 CFR §493.1254(a) (maintenance and function checks performed and documented) and
  §493.1252(b) (storage conditions monitored and documented).
- **Depends on:** scheduled jobs and the notification outbox; controlled documents.
- **Leaves out:** readings from sensors, charts, and limits that judge a reading.

### Client onboarding checklists

- **Delivers:** a checklist run against a client organization when an account is set up or changes,
  with the steps the laboratory lists (requisitions, supplies, courier schedule, portal accounts,
  agreement review). Each step has an assignee and a date, and the run shows on the client's record.
- **Depends on:** recurring checklists.
- **Leaves out:** steps performed in other systems.

### Equipment register

- **Delivers:** an asset register with calibration and maintenance events and a next-due date the
  laboratory enters. Dates appear in the due lists, and a nonconformance can link to an item.
- **Basis:** 42 CFR §493.1254 and §493.1255; ISO/IEC 17025:2017 §6.4.13; ISO 15189:2022 §6.4.7.
- **Depends on:** nonconformance and corrective action.
- **Leaves out:** intervals proposed by the product.

### Supplier and referral laboratory register

- **Delivers:** suppliers, service providers and referral laboratories with their approval status,
  evaluation date, a certificate number the laboratory types, and their agreements (such as a
  service or business associate agreement) with dates and a file.
- **Basis:** ISO/IEC 17025:2017 §6.6; ISO 15189:2022 §6.8; 42 CFR §493.1242(c); 45 CFR §164.308(b)
  and §164.504(e) (written agreements with business associates).
- **Depends on:** controlled documents.
- **Leaves out:** checking a certificate, and judging whether an agreement is needed or adequate.

### Client agreements and their review

- **Delivers:** on a client organization, its agreements with a title, term, review date, reviewer,
  outcome and a file, and a history of reviews. Review dates appear in the due lists.
- **Basis:** ISO 15189:2022 §6.7.1; ISO/IEC 17025:2017 §7.1.
- **Depends on:** controlled documents.
- **Leaves out:** quotes, prices and contract templates.

### Service disruption log

- **Delivers:** a disruption record for an outage or limited service, with its start, end, what was
  affected and what was done, linked to the client notice that announced it. A second record covers
  each exercise of the laboratory's continuity plan, with its date, scenario and lessons.
- **Basis:** ISO 15189:2022 §7.8 and §7.6.4.
- **Depends on:** client notices with acknowledgement.
- **Leaves out:** monitoring of systems, and the continuity plan itself, which is a controlled
  document.

### Ticket forms offered by organization type

- **Delivers:** a ticket form can be offered to client organization types as well as to listed
  organizations, so a laboratory with many clients chooses "every clinic" and does not name each
  one.
- **Depends on:** nothing unbuilt.
- **Leaves out:** offering by site, by contact, or by rules over other fields.

### Merging duplicate tickets

- **Delivers:** a staff member marks a ticket as a duplicate of another in the same client
  organization. The duplicate closes with a link, its entries and files stay where they are and can
  be read from the ticket that continues, and whoever raised it is told which ticket continues.
  Nothing is moved or deleted.
- **Depends on:** nothing unbuilt.
- **Leaves out:** merging across organizations.

### Ticket record export

- **Delivers:** one ticket with its conversation, form answers, file list and history as a printable
  document, and with its files as an archive, for a records request or an inspection.
  Patient-marked values and person-level keys appear only for staff with the capability and only
  when asked for. The output names who produced it and when, and each export is recorded.
- **Basis:** 42 CFR §493.1773 (records retrievable for inspection); 45 CFR §164.524 (copies for an
  access request, where the laboratory decides the ticket is in scope).
- **Depends on:** access records for sensitive reads.
- **Leaves out:** export of all tickets at once, and redaction tools.

### Assistant access (MCP): desk actions

- **Delivers:** changes an assistant makes as the person ([open decision](#open-decisions) 33), each
  switched on separately by an administrator, all off at the start, and approved by the person as a
  permission of its own when connecting. For staff: add an internal note to a ticket, take a ticket,
  and log a ticket for a client organization. For portal accounts: raise a ticket on a form of the
  service menu and reply on a ticket of their own. Each runs the service the page runs, with its
  checks, holds the acting account, refuses a change sent against an older state of the ticket, and
  carries a key so that a request sent twice makes one change. The entry shows staff, and the client
  where the client sees the entry, that it was written through an assistant and which one, and the
  change event names the connection. A form field marked as patient information is refused.
- **Basis:** the Model Context Protocol specification, revision 2026-07-28, on tools (a person able
  to refuse a call is a recommendation to clients, so the server does not rely on it); the
  Internet-Draft draft-ietf-httpapi-idempotency-key-header, not yet a standard (one key for one
  request).
- **Depends on:** assistant access, part 2.
- **Leaves out:** a reply from staff to a client, a change of status, priority or category,
  assignment to someone else and closing; anything signed or decided, which is [not
  planned](#not-planned); changes to quality records, documents and audits; and several tickets in
  one call.

### Outbound webhooks

- **Delivers:** signed notices of ticket events (opened, status changed, closed) to addresses the
  laboratory registers. They are sent through the outbox with retries and carry the ticket number
  and the event, with no ticket content. A connected system also gets a notice when a nonconformance
  it opened, or a CAPA linked to it, changes status, so that OpenBGA QM LIMS need not ask again.
- **Depends on:** scheduled jobs and the notification outbox; inbound API, part 1.
- **Leaves out:** payloads with conversation text or patient information.

### Single sign-on for staff

- **Delivers:** staff sign-in with OpenID Connect, linked to existing accounts by issuer and
  subject. Local sign-in is kept for the first administrator and for portal accounts. The laboratory
  chooses whether a sign-in through its identity provider satisfies its second-factor rule.
- **Depends on:** required two-factor sign-in and password rules.
- **Leaves out:** SAML, accounts or roles created from the identity provider, and single sign-on for
  portal accounts.

### Passkeys and security keys

- **Delivers:** a passkey or security key as a second factor and as a way to sign in, enrolled and
  removed by the person, with recovery codes as the fallback.
- **Depends on:** required two-factor sign-in and password rules.
- **Leaves out:** requiring a particular kind of key, and attestation of devices.

### Attachment scanning

- **Delivers:** a connection to a malware scanner the deployment runs. A file is held until scanned,
  and a file that fails is quarantined with a reason. The "not scanned" state stays visible where no
  scanner is set.
- **Basis:** 45 CFR §164.308(a)(5)(ii)(B) (protection from malicious software, addressable).
- **Depends on:** nothing unbuilt.
- **Leaves out:** removing content from files, and scanning by an outside service. Also a scanner on
  the public demonstration, which is new spending for the maintainers to approve: build and test
  against a scanner in the test environment.

### Retention schedule and review list

- **Delivers:** a retention period the laboratory sets for each class of record (tickets, files,
  quality records, privacy records, audit and access records). A hold keeps named records regardless
  of period. A list shows records past their period, for the laboratory to review. The application
  still deletes nothing.
- **Basis:** 42 CFR §493.1105 (minimum periods by record type); 45 CFR §164.316(b)(2)(i) and
  §164.530(j)(2) (six years for the documentation those rules require). The periods are the
  laboratory's to set.
- **Depends on:** nothing unbuilt.
- **Leaves out:** disposal, anonymization and archives outside the database. Whether the application
  ever disposes of records is [open decision](#open-decisions) 6.

### Inbound email by mailbox polling

- **Delivers:** inbound email from a mailbox the laboratory keeps, polled by the scheduled job, for
  laboratories that do not route mail through a provider webhook.
- **Depends on:** email channel.
- **Leaves out:** shared-mailbox rules and folders.
- **Skip until:** an application registration with a mail provider for a test mailbox, which is new
  access.

### Supply orders, fuller

- **Delivers:** catalogs per client organization and fulfilment status on top of the item list that
  ticket forms already record. Approval of an order before it is filled is an approval step on its
  form.
- **Depends on:** nothing unbuilt.
- **Leaves out:** stock levels, purchasing and shipping integrations.

### Standing courier pickups

- **Delivers:** recurring pickups per site with service windows, a ticket for each occurrence, and
  escalation of a missed pickup.
- **Basis:** 42 CFR §493.1242(a) (policies for specimen transport).
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** route planning, courier tracking and custody of transport containers.

## Exploring

Not ready to build. Each waits for evidence that laboratories want it.

- A one-question rating after a ticket is resolved, and a periodic client survey.
- A risk register (owner, action, review date) and a staff suggestion list.
- Writing and redlining documents inside the application.
- Read-through look-ups in one laboratory system, built with a laboratory that runs it.
- A flag and a redisclosure notice for records under 42 CFR Part 2, for laboratories that handle
  them.
- A restricted record of safety events and sharps injuries (29 CFR §1910.1030(h)), without health
  details.
- Confidential reporting of data-integrity concerns, and client audit requests, as restricted
  categories.
- Stock levels for client supplies, and a calendar feed of due dates.
- A shift handover log.
- Disposal of records past their retention period.
- Validation records of the system and a map of requirements to the tests that check them, as
  OpenBGA QM LIMS keeps.
- Opening supply orders and pickups from another OpenBGA product through the API.
- For Lab eVal: a record that data moved between systems arrived complete, results of automated
  tests sent by a test tool through the API, and qualification records of an instrument with its
  software, beside the equipment register.
- Records particular to one laboratory type (biorepository, environmental, food, workplace drug
  testing) beyond the presets.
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
| Sales pipeline and quotes, invoicing and payments, payroll timesheets | A laboratory's work with its clients is service to existing accounts, and billing and payroll stay in their own systems. Time worked on a ticket is a Later item |
| Telephony and text messages | Calls are logged by hand. Automated texts raise consent rules that need their own design |
| AI features inside the application, where it would call a model to draft, summarize, sort or decide | Not asked for by evidence, and they add a data processor the laboratory did not choose. Assistant access is a different thing: the application calls no model, and the laboratory chooses which assistant, if any, may connect |
| Signing, deciding or reviewing through an assistant | A sign-off, an approval, a complaint review and a closing are a person's acts in the application, with the password typed there. No look-up or desk action reaches them |
| A workflow engine with drawn statuses, transitions or scripts | Each record type has the few statuses its rules need. Routing rules and approval steps are fixed mechanisms: the laboratory chooses among the events, tests and actions the product has, sets who decides, for which tickets, in what order and within what time, and draws no statuses, transitions or scripts. A rule's change starts no other rule |
| Hosting, backups, network controls and physical safeguards | They belong to whoever deploys. See [operations](operations.md) |

## Open decisions

Each changes the order or a design. Until the maintainers decide, the default applies.

| # | Decision | Default applied |
| --- | --- | --- |
| 1 | How far the product goes into quality records for the whole laboratory, beyond those that touch clients | Decided 2026-12-01: further. Full CAPA, internal audits, document control with read acknowledgement, signatures and record history at the level of OpenBGA QM LIMS, and an inbound API for the other OpenBGA products lead Next. The other quality records keep the order on this page |
| 2 | Who approves controlled documents | An approver designation per document type and a laboratory director setting. The product never judges who qualifies |
| 3 | What a sign-off asks for, and what the product says about signatures | The password entered again at each signing today. Once signatures reach the level of OpenBGA QM LIMS: the username and the password typed at each signing, and an authenticator code where the laboratory requires one for signing. A signing PIN apart from the password, as OpenBGA QM LIMS uses, is not planned unless the maintainers choose it. Counsel reads the wording under that item before a stable release |
| 4 | Whether a preset may carry a rule's elements or periods when it names its source (competency elements and timing, privacy request periods, training intervals) | No. The laboratory enters them |
| 5 | Patient information in quality and privacy records, and through the API | Reference an order or a ticket and warn on the form. Privacy and incident records are restricted. Quality records refuse person-level links. The API returns no patient-marked value or person-level key, and accepts person-level links on tickets only from a system the administrator allows |
| 6 | Whether the application ever disposes of records | Nothing is deleted. The retention item lists and holds only |
| 7 | Starting values for sign-out and passwords | 30 minutes without activity and 12 hours overall; 15 characters, or 8 with a required second factor |
| 8 | Which reads are recorded | Ticket, history and form detail opens, file downloads, patient-marked answers shown, and exports. Not each row of a list |
| 9 | Inbound email route first | Provider webhook first, mailbox polling second |
| 10 | Whether a CAPA is a record of its own or the nonconformance grows into one | A record of its own, linked to one or more nonconformances, so that one CAPA can answer several problems and a preventive action needs no nonconformance |
| 11 | Whether a signer may sign work they wrote or did | Refused by default for document approval, CAPA plan approval and closing, action verification and audit reports, and turned off for a kind of signature only with a reason. Until that item ships, a document's uploader may approve it, as today, and items built before it do not apply the rule |
| 12 | Which OpenBGA product keeps deviations and CAPA for work done in OpenBGA QM LIMS | Lab Ops keeps nonconformances and CAPA. QM LIMS keeps its out-of-specification investigations and impact assessments and opens or references Lab Ops records through the API. QM LIMS lists deviation and CAPA records of its own as later work, which would duplicate these; the maintainers of both products decide |
| 13 | Which OpenBGA product takes bottle kit orders from environmental clients | Lab Ops, as a ticket form on the laboratory's catalog, which OpenBGA Environmental LIMS reads and references through the API. Environmental LIMS lists a bottle catalog and kit orders as later work of its own; the maintainers of both products decide |
| 14 | Who may see counts of tickets in restricted categories, in trend rules and summaries | None yet: trends in complaints and tickets wait for it |
| 15 | Whether the person working a ticket may decide an approval step on it | Yes, when the step names them: the staff who work a specimen decide most add-on tests. Only the person who raised a ticket with no client organization is refused. A laboratory that wants the two apart names approvers who do not work the tickets |
| 16 | Whether an approval step may ever be decided by time passing | No. A step past its time stays waiting, its approvers are reminded and a supervisor is told |
| 17 | Where requests that wait for a decision sit in the order | In Next after document control and before signatures, with approval by the client organization, signed decisions and the counts in Later. The maintainers can move them |
| 18 | Where software validation records sit in the order, and what the module is called | Decided 2026-12-08: the module is Lab eVal, and its five items are in Next, after document control and ahead of the requests that wait for a decision. The maintainers can move them |
| 19 | Where the role dashboards sit in the order | In Next after document control, which is built, and before Lab eVal, which moves back by six items. The maintainers can move them after Lab eVal and before the requests that wait for a decision |
| 23 | Where the staff shell, the tickets workspace and the nonconformance record's progress strip sit in the order | In Next after the role dashboards and before Lab eVal, which moves back by three items. The maintainers can move them |
| 24 | Whether a ticket shown beside the list is recorded as opened | Yes. The pane is the ticket's page, read by the same view, and writes the same access record. Moving the highlight through the list records nothing, as decision 8 has it for the rows of a list |
| 25 | What the tickets workspace changes for a person who has chosen nothing | Nothing. Tickets open on their own page, the single-key shortcuts are off, the list keeps the person's saved sort and the conversation stays latest first. The ticket beside the list and the shortcuts are settings each person saves. The maintainers can make the split what a new account starts with, or show the conversation oldest first with the entry form under it, once laboratories have used the workspace |
| 26 | Where the rules sit in the order | Decided 2026-12-11: before Lab eVal. Routing rules for new tickets, lookup tables for rules, and rules on ticket changes and elapsed time are in Next after the tickets workspace and before Lab eVal, which moves back by three items, because a laboratory asked for them. Approvers by rule and table follows approval steps by condition and in order. |
| 27 | What happens when several routing rules hold for one ticket | Decided 2026-12-11: each applies in order and the later one decides a value two of them set; a rule can be marked to end the pass. A lookup table always allows one row |
| 28 | What routing to a region or to another laboratory means | One deployment serves one laboratory, so a rule routes to a team, and a laboratory with several locations keeps a team for each. Organizations and sites record a state and no region or country: a lookup table can group states, organizations or sites into the teams that serve them. A region or country field, and passing a ticket to another deployment, wait for a laboratory that needs them |
| 29 | Whether a rule's notice may carry ticket content or go to an address that is not an account | No. A rule sends the notice of today, with the ticket number and no content, to accounts that can open the ticket. The email channel decides what an email may carry, by category |
| 30 | Whether an AI assistant may connect to the application | Decided 2026-12-09: yes, through a Model Context Protocol server that is off until the laboratory switches it on and acts as the signed-in person. The application still calls no model itself |
| 31 | Where assistant access sits in the order | Three items in Next, after Lab eVal and ahead of the requests that wait for a decision, with desk actions in Later. The maintainers can move them |
| 32 | Patient information through an assistant | Off. Turned on for one assistant at a time after the laboratory records that an agreement covers it, for holders of the capability only, one value to a call. The inbound API keeps its own rule ([open decision](#open-decisions) 5). The maintainers can drop part 3 |
| 33 | Whether an assistant may change anything | Nothing in Next. In Later: internal notes, taking a ticket, logging a ticket, and a portal account's own tickets and replies, each off until switched on. Never a signature, a decision, a reply from staff to a client or a change of status |

## Sources

Regulatory texts are United States federal sources unless a row names another. They explain why an
item exists. They do not say what a particular laboratory must do. Each laboratory identifies the
rules, accreditation and contracts that apply to it.

| Source | Read | Note |
| --- | --- | --- |
| [45 CFR Part 164](https://www.ecfr.gov/current/title-45/part-164), HIPAA Security, Breach Notification and Privacy Rules | 2026-11-18 | eCFR text as of 2026-11-16. "Required" and "addressable" are the rule's own labels; an addressable specification is assessed, then implemented or the reason documented (§164.306(d)(3)) |
| [90 FR 898](https://www.federalregister.gov/d/2024-30983), proposed changes to the HIPAA Security Rule (2025-01-06, RIN 0945-AA22) | 2026-11-18 | A proposal, not in force. The [Unified Agenda](https://www.reginfo.gov/public/do/eAgendaViewRule?pubId=202510&RIN=0945-AA22) lists it as a long-term action with final action in July 2027 |
| [FR Doc. 2026-23429](https://www.federalregister.gov/d/2026-23429), HIPAA Privacy Rule final rule | 2026-11-18 | Read in the public inspection copy filed 2026-11-16 for publication on 2026-11-19. Effective 60 days and compliance 240 days after publication. Confirm the dates in the published rule |
| [OCR Cybersecurity Newsletter, January 2017](https://www.hhs.gov/sites/default/files/january-2017-cyber-newsletter.pdf), audit controls | 2026-11-18 | Guidance |
| [NIST SP 800-66 Rev. 2](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-66r2.pdf) (February 2024) and [NIST SP 800-63B-4](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-63B-4.pdf) (July 2025) | 2026-11-18; SP 800-63B-4 §2.2.3, §5.1, §5.2 and its usability guidance on timeouts again on 2026-11-21; §3.1.1.2 (password verifiers), §3.2.2 (rate limiting), §4.3 (compromised authenticators), §4.5 and §4.6 (invalidation and notifications) on 2026-11-23; §2.2.3, §4.1.2.1 (binding an additional authenticator) and §5.2 (reauthentication) on 2026-11-24 | Recommendations, not HIPAA requirements |
| [45 CFR §84.84](https://www.ecfr.gov/current/title-45/section-84.84), accessibility of web content under Section 504 | 2026-11-18 | Applies to recipients of HHS funding |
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
| For the dashboards: ISO/IEC 17025:2017 §7.9, §8.3, §8.7, §8.8 and §8.9.2, and ISO 15189:2022 §7.7, §8.3, §8.7, §8.8 and §8.9 | 2026-12-09 | Read in the [PJLA working document](https://www.pjlabs.com/downloads/LF-56-17025-2017.pdf) for ISO/IEC 17025:2017 and the [NATA worksheet](https://nata.com.au/files/2023/06/15189-Assessment-Worksheet-2022.pdf) for ISO 15189:2022. The licensed texts were not read, so clause numbers can differ |
| For the dashboards: ISO 10002:2018, Guidelines for complaints handling in organizations, §7.3 and §8.4 and its annex on performance | 2026-12-09 | Read in the [public sample](https://cdn.standards.iteh.ai/samples/71580/6db527fdda0a42ac8f597ffd406e3509/ISO-10002-2018.pdf) and in secondary summaries; the licensed text was not read. Guidance, not a requirement |
| For the dashboards: HDI SupportWorld, [Why Most Service Desk Metrics Fail](https://www.thinkhdi.com/library/supportworld/2026/why-most-service-desk-metrics-fail) (2026) and [Metrics Matter for IT Support](https://www.thinkhdi.com/library/supportworld/2023/metrics-matter-for-it-support) (2023) | 2026-12-09 | Practitioners' definitions of backlog age, reopened tickets and first-contact resolution, read in excerpts. No targets are taken from them |
| For the dashboards: public documentation of service desk and quality management products | 2026-12-09 | Read for what each shows a person on signing in: their own work, unassigned and overdue work, tickets with no reply, the age of open work, and decisions and overdue actions in quality records. Not named here, since this page describes no other product |
| For the tickets workspace: [WCAG 2.2, Understanding success criterion 2.1.4, Character Key Shortcuts](https://www.w3.org/WAI/WCAG22/Understanding/character-key-shortcuts.html) (Level A) | 2026-12-10 | The criterion's text and intent. It is why single-key shortcuts are a setting that is off until chosen |
| For the tickets workspace and the nonconformance record: screens of service desk and issue-tracking products, seen in a library of interface screenshots | 2026-12-10 | Read for how the queues, the list, the open ticket and the reply box are arranged, and where a record's sections and properties sit. Not named here, since this page describes no other product |
| For the rules: public documentation of five service desk products on automation rules, assignment and approvals | 2026-12-11 | Read for their events, how conditions are grouped, the order rules run in, whether one rule starts another, loop limits, run logs, approval actions and how a large matrix is kept. Not named here, since this page describes no other product; the maintainers' research notes list them. The pages were read through summaries, and one product's pages and parts of another's could not be opened and were not relied on |
| For the rules: Aiken, Widom and Hellerstein, [Behavior of Database Production Rules: Termination, Confluence, and Observable Determinism](https://dl.acm.org/doi/10.1145/130283.130296), ACM SIGMOD 1992; Huang, Chaki, Bouguettaya and Lam, [A Survey on Conflict Detection in IoT-based Smart Homes](https://arxiv.org/abs/2310.04447) (2023) | 2026-12-11 | Research, not rules. The first gives conservative methods to check that a set of rules ends, reaches one final state and acts in one order; the second sorts the conflicts between trigger-action rules and how they are detected. Both read in their abstracts only |
| For the rules: hit policies of decision tables in the Object Management Group's [Decision Model and Notation](https://www.omg.org/spec/DMN) | 2026-12-11 | Read in two published summaries, not in the specification. Unique means at most one row matches and an overlap is an error; First takes the first row that matches, so the order of rows decides |
| For the rules: package index and repository pages of open-source rule and expression libraries for Python | 2026-12-11 | Read for licence, last release and whether each has nested condition groups and decision tables that refuse overlapping rows. None of those read had both, so the items plan an evaluator of the product's own. Not named here; the research notes list them |
| For assistant access: the [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28), revision 2026-07-28, with its [changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its [security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices); [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html), [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) and the Internet-Drafts [draft-ietf-oauth-v2-1](https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/) and [draft-ietf-oauth-client-id-metadata-document](https://datatracker.ietf.org/doc/draft-ietf-oauth-client-id-metadata-document/) | 2026-12-09 | A specification that changes: the revision before it, 2025-11-25, opened with a handshake and kept sessions. The RFCs were read as the specification cites them, not in full. Read the current revision again before building |
| For assistant access: 45 CFR [§160.103](https://www.ecfr.gov/current/title-45/section-160.103), [§164.312](https://www.ecfr.gov/current/title-45/section-164.312), [§164.502](https://www.ecfr.gov/current/title-45/section-164.502), [§164.504](https://www.ecfr.gov/current/title-45/section-164.504) and [§164.514](https://www.ecfr.gov/current/title-45/section-164.514), plus [HHS business associate contract guidance](https://www.hhs.gov/hipaa/for-professionals/covered-entities/sample-business-associate-agreement-provisions/index.html) | 2026-12-11 | United States federal rules and guidance. The laboratory determines which rules apply and whether an agreement permits a particular disclosure |
