# OpenBGA Lab Ops roadmap

This roadmap is the one list of planned work. It lists what is built, what comes Next and Later in
the order the project intends to take it, and what is only being explored. It carries no dates, and
the order can change as laboratories use the software. Reviewed 2026-12-01.

[Product scope](product.md) describes what the application does today and [workflows](workflows.md)
how staff and clients use it. This page holds only what is planned.

## What the planned work claims

Lab Ops records what people did and refuses steps taken out of order. It does not make a laboratory
compliant, accredited, certified or validated, and no planned item should be read, built or
described that way. Say what the software records or checks. The Lab eVal items record a
laboratory's own validation of the software it uses. Whether a system is fit for its intended use
is the laboratory's decision, signed by its people.

Several items add safeguards for patient information that a laboratory subject to HIPAA can use. The
laboratory's risk analysis, policies, workforce training, agreements, hosting, backups and physical
safeguards remain its own, and hosting and deployment are outside this roadmap. Intervals,
approvers, deadlines and retention periods are the laboratory's settings. The product ships no legal
deadline as a default. A proposal, or a rule that is not yet in force, is named as such.

Quality and privacy records are optional modules. A laboratory chooses which to switch on. A module
that is off shows no page, menu entry or link, and keeps the records it holds. The desk works with
every module off.

## How work is taken from this list

Each item says what it delivers, what it depends on and what it deliberately leaves out. Where a
rule, a standard or a published recommendation is the reason for an item, a Basis line names it, and
[Sources](#sources) gives the texts and the dates they were read. Read the cited text again before
building, because rules change.

An item is ready when everything under "Depends on" is built and it carries no "Skip until" line.
Take the first ready item in Next, then in Later, and never an Exploring item. A "Skip until" line
means the whole item waits for something only the maintainers or a real laboratory can supply: a
policy decision, real-world input, new spending or new access. Skip it and go on to the next ready
one. Where only a part of an item waits, that part is listed under "Leaves out" with what it waits
for, and the rest is built. Where an [open decision](#open-decisions) has a default, build to the
default.

An item is done when what it delivers works on the public demonstration with synthetic data, with
page help, tests and a changelog entry. Where an item says the demonstration lacks something it
needs, such as a scheduler or a mail route, the tests stand in for it. Things under "Leaves out" are
not part of it. A large item can ship as more than one change. Each change must be useful on its
own, and the item stays in place, with what remains stated, until the last one ships. When an item
ships, move it to Built in the same change.

## Built

| Area | What is in place |
| --- | --- |
| Client organizations | Organizations with sites and contacts, their identifiers in other systems, a per-client timeline, and import from CSV files with a preview; an import takes turns with new organizations, with changes of an organization's name or code or of the group it is placed in, and with changes of a site's code, instead of failing; an organization's account owner is checked as the person stands when the save or import is made |
| Client-services desk | Tickets logged from a call, email, fax or visit, or raised in the portal; teams and assignment; client-visible replies, internal notes and logged contacts, with files; statuses, priorities and assignment of several tickets at once, where an assignment or a client's reply and the assignee's deactivation or removal from the team at the same moment wait for each other instead of failing; each change holds the acting account until it commits, so ending a person's access (deactivation, a role, a capability, a team or a portal site) waits for what they are saving and refuses what they start afterwards; a ticket's page is read at one moment, so every form on it matches what it shows; saved views and Find; a ticket opened from the queue keeps the order the queue showed for Previous, Next and a view saved from it, while its way back, and the return after a change to several tickets, send only what the person chose, so the queue opens with their saved sort and page size as they stand; a saved view opens in its own order without changing the person's saved sort; restricted categories; complaints with a recorded decision and an independent supervisor's review |
| Ticket forms | Forms per category with client, shared and staff-only fields and an optional patient field behind a capability; corrections with a reason; a service menu in the portal and "Request again"; supply orders from the laboratory's catalog and one-time pickups |
| Links | Typed references to orders, samples, reports and other records in the laboratory's systems, and optional, masked person-level links; attaching, removing, showing or hiding a ticket's link is a change to the ticket, so a change sent from a page of the ticket opened before it, its link pages included, is refused (a correction of form details checks the fields it changes) |
| Service clocks | First-response and resolution targets by category and priority on the laboratory's calendars, paused while waiting on the client |
| Client portal | Each portal account raises, follows and replies to tickets for its organization or its sites; a reply refused because the laboratory closed the ticket meanwhile is shown again to copy into a follow-up; a ticket's page is read at one moment, so its reply form always matches the conversation it shows |
| Notifications | Email notices of replies, status changes and assignments that carry no ticket content; staff can turn off their own; email notices to the account holder, which cannot be turned off, when a superuser marks their password as compromised or removes their authenticator app or recovery codes, or when an authenticator app is added, new recovery codes are issued or the app is removed on their own two-factor pages, naming what changed, when and the laboratory's security contact, with no code, address or ticket content |
| Safeguards | Roles and explicit capabilities for patient information, for access and audit review and for emergency access, checked on the server; attributed, append-only change history; masked person-level keys and audited reveals; an access record each time a staff or client portal account opens a ticket, its audit history, its form details or its complaint forms, downloads a file, is shown a patient-marked answer or a person-level key, or is shown its entries on a client organization's timeline, with who, when, in which capacity, which record and the request identifier and never what was shown, append-only and kept apart from the change history, which supervisors read on the ticket's Who opened it page, and change events that keep the request identifier; an Audit review workspace where holders of the review capability filter the change history, the access records and every account's sign-in history by person, ticket, client organization, action, dates and activity outside a business calendar's hours and export them, without values, reasons or what was shown, and count by person over a period each account's sign-ins, failed or refused sign-ins, tickets opened, files downloaded, patient information shown, changes and how many fell outside business hours, each count opening the rows it counted, each page shown and each export recorded, append-only, and a signed review record of each period reviewed, with what was examined, the findings and follow-up, the reviewer's password entered again at signing and a checksum of what was signed, never changed and corrected by notes, with the next review due at the interval the laboratory sets; an access report of every account with who gave each role and capability, the list of accounts unused for a period the laboratory sets, and a signed access review of each grant, kept or to be removed; an optional last day on a capability given directly and on portal access, after which the grant gives nothing at every check; emergency access for staff the laboratory names, who after giving a reason reveal the patient information on one ticket, or open one restricted ticket outside their team to read it without changing it, for 60 minutes, with a banner, email notices to supervisors and reviewers, access records that name the use and a review of each use by someone else; a record of what an account held each time the application deactivates it, with who deactivated it, when and, from the Deactivate page, the reason, which the database refuses to change; authenticator sign-in with recovery codes, which an administrator can require of every staff account, chosen roles, holders of the patient-information capability, admin console accounts or portal accounts, an account the rule covers setting one up at its next sign-in before anything else; passwords of at least 15 characters, or 8 where a second factor is required, refused when common or expected (a common password or a name of the laboratory, the application or the account with only digits, symbols, spaces or letter case changed, a repeat or a run), with no composition rules and no periodic change, and each password form stating the rule for its account; a superuser marks a password someone else may know as compromised, with a reason, which ends the account's sessions, stops the password signing in on its own and holds a sign-in that also gave a second factor or an emailed code to choosing a new password, any new password lifting the mark and the marked one refused; limits on failed sign-ins, counted in the database so that every server process counts the same attempts; file inspection and checksums; HTTPS, a content security policy and logs that carry no ticket content; sign-out after a period without activity and after a longest session, set by an administrator for staff and for portal accounts, with a warning and Stay signed in; what a person was typing in a ticket's reply, note or logged contact, a new ticket logged by staff (with its category, organization and ticket form), a portal reply, a new portal ticket or a nonconformance form kept for 24 hours when a limit signs them out, and given back in that form when they sign in again in the same browser, a form typed in the form dialog on its own page; a nonconformance form keeps the revision it was typed against, so its save is refused, with the typing kept, when the record changed since; deactivation and a new password end sessions at once; a page where each person sees where they are signed in, with the browser and address each session reported, and signs out the others; each account's sign-ins, sign-outs and failed or refused sign-in attempts kept in the database, append-only, with a Sign-in history page where each person reads their own; an email notice to the person when their password is marked as compromised or an authenticator app or recovery codes are added, replaced or removed, and audit events for the changes they make on their own two-factor pages; a superuser ends a person's sessions from the account administration, with a reason; the password, and the second factor where the account has one, asked for again before a change to an account, a role, the session limits, the second-factor rule or the confirmation before revealing, unless given in the last 5 minutes, and, where an administrator turns it on, before the first reveal of patient information in each session; signed-in pages marked not to be stored by the browser; an account page that refuses a save when the account changed after the page was opened, and password changes that save only the password; a Security settings page that lists what protects sign-in, sessions and patient information and who sets it; the laboratory's security and privacy contacts on its profile; and a [safeguards reference](safeguards.md) of what the application does for each safeguard this page cites |
| Platform | Page help on every page, announcements, laboratory certificates and a retention statement, What's new, and a synthetic demonstration; each person's list layouts, page sizes, sidebar state and What's new visits are saved for their account and read for each page, so a change in one tab or on one workstation shows on the next page in the others, and the limit of 300 saved preferences holds when two are added at the same moment |
| Quality records | An optional nonconformance and corrective action module, switched on by an administrator: records with source, severity, area and owner, five statuses, containment, root cause, the decision on reported results and the client notice, actions with a person and a due date, an effectiveness check, closing signed by a supervisor who is not the owner (meaning Approved, the password entered again) and reopening with a reason that keeps every signed closing; opened from a complaint or linked to tickets; lists of open, mine and overdue work and monthly counts by source and area. An optional controlled documents module, also switched on by an administrator: procedures, policies, forms and external documents under the laboratory's own numbers, each version uploaded as a file with a change summary, sent for approval and approved with a signed sign-off by holders of the grant for its type, then given an effective date that retires the version before it; withdrawal and retirement with a reason, nothing deleted; every staff role reads the current list and downloads the version in effect, and the laboratory director named on the profile is shown beside approvals; an optional review period for each document, set by a supervisor with a reason; reviews of the version in effect signed by an approver of its type (meaning Reviewed, the password entered again), as no change needed or revision needed with a note; the next review worked out from the version's effective date and its last review that found no change needed; a Review due view on the document list; a master list exported as CSV by every staff role, of the documents the list's view shows, with each one's version in effect, effective date, approver and day of approval as signed, review period, last and next review, owner team and retirement day; and, on each new version, whether people need to read it, recorded once by the supervisor who uploads it, yes unless they say otherwise, shown to the approver and signed with the version; documents assigned for reading to teams, roles and people by a supervisor, and assignments removed with a reason; each version asked of everyone assigned from the day it takes effect, one needing no new reading only of those who did not acknowledge the version before, and someone assigned, joining an assigned team or given an assigned role later asked too; each person's To read list, a version acknowledged with a signed sign-off (meaning Acknowledged, the password entered again) over its file's checksum, and a request not acknowledged lapsing, kept on record, when its version is no longer in effect; and for each version who has acknowledged, who has not and since when, exported as CSV, reading never a condition for other work. An optional internal audits module, also switched on by an administrator: audits (`AUD-000123`) with their scope as text, criteria, dates, the team responsible and its manager, and a lead auditor and auditors chosen from supervisors and holders of Can conduct internal audits, never the manager; each auditor's statement that they do not audit their own work, with the reason of one who belongs to the team responsible; a checklist for each audit, each question answered conforming, finding, observation or not examined with a note; findings (`AUD-000123-F2`) with a class from the laboratory's own lists, the requirement, the evidence and a date for the response, withdrawn before the report with a reason; Planned, In progress, Reported and Closed; a report signed by the lead auditor (meaning Approved, the password entered again), after which the audit, its checklist and its findings no longer change, and acknowledged by the manager with a signed sign-off (meaning Acknowledged); a nonconformance raised or a CAPA started from a finding, or an existing one linked, listed on both records; each finding closed by an auditor or a supervisor who is not the manager, with what was carried out and how it was checked, a finding whose class needs corrective action only with a record linked; what each audit examined, listed by its auditors while it is in progress, each with a note and removed with a reason: tickets they may open, shown only to readers who may open them, nonconformances, CAPAs, controlled documents with the version in effect that day, and records in other systems, never a patient, participant or donor, each such record's own page listing the audits that examined it; files of what was examined, inspected and given a checksum, never changed or deleted, withdrawn by a supervisor with a reason at any time, each download recorded and listed for supervisors; the report signing what was examined and the files; lists of audits and of open, mine and overdue findings; an audit programme (`PRG-000123`) for a period of up to three years the laboratory sets, with its approach and its items, the areas, processes and requirements it covers, each with how many audits fall due in the period, what that frequency takes into account and the reason, removed with a reason and never deleted; the programme approved by a supervisor with a signed sign-off (meaning Approved, the password entered again), each approved revision kept with what it signed, and any later change marking it changed since approval; audits planned from approved items, the plan opened from an item with its scope filled in; and the programme's coverage, worked out on each reading: each item's parts of the period as audited, in progress, overdue, planned, due or not yet due, with the open findings of the audits planned from it; and an audit summary of the last twelve months for management review, read by every staff role: each programme's items by the state of their parts, audits started and reports signed by month, split by whether the audit was planned from the programme, the findings of those reports by class and by the area of the items their audit was planned from, closed or open, and open findings past their response date by class and by how long ago, counts only, with no target. Files on a nonconformance: added with a description by its owner or a supervisor while it is open, inspected and given a checksum, never changed or deleted, withdrawn by a supervisor with a reason, downloaded by every staff role (a withdrawn file by supervisors only), each download recorded and listed for supervisors on the record. Linked records on a nonconformance: the orders, samples, reports, lots and other records a nonconformance concerns or that were reviewed for it, linked as typed references to records in the laboratory's systems, shared with the tickets that carry them, each marked involved, reviewed and not affected, reviewed and affected, or corrected or replacement, added by its owner or a supervisor while it is open and removed with a reason; never a patient, participant or donor, which the application and the database refuse; the text on what was reviewed now says how the results were reviewed and the conclusion, and text written before stays as written. Links between nonconformances, as related or as a recurrence of an earlier one, listed and recorded on both records. The list's search finds a record by a linked record's identifier. CAPA records (`CAPA-000123`) in the nonconformance module: opened by a supervisor for a nonconformance, a complaint, an audit finding, a trend, a problem that has not happened yet or another reason, or started from an open nonconformance by its owner or a supervisor; linked to the nonconformances they answer, closed ones included, or to none; a CAPA for a complaint is linked to the nonconformance opened from that complaint, not to the ticket; the extent, the risk on the laboratory's own scale with the reasoning, and the root cause with the method used, from risk levels and methods that supervisors keep and the product does not ship; a plan of corrections, corrective actions and preventive actions, each with a person, a due date and what will show it is done, approved by a supervisor with a signed sign-off (meaning Approved, the password entered again) before its actions open, every change to an approved plan approved again and every approved revision kept with what it signed; Open, Investigating, Plan approval, Implementing, Effectiveness check and Closed; actions marked done with what was done and what shows it, then verified, or returned with a reason, by the CAPA's owner or a supervisor who is neither the action's person nor whoever marked it done; more time for an open action asked for with a reason and a new date and granted or refused by a supervisor who did not ask and is not the action's person, without a new approval of the plan, the first due date and every extension kept and counted; evidence on an action, open or waiting for verification, added by its person, the CAPA's owner or a supervisor: files, inspected and given a checksum, never changed or deleted, withdrawn by a supervisor with a reason, each download recorded and listed for supervisors, and records in the laboratory's systems linked as typed references and removed with a reason, never a patient, participant or donor; shown on the Mark done and Verify forms and signed with the closing; an effectiveness check planned with the plan, what will be checked and the first day it can be done, approved and signed with it, a plan sent and approved only with its check planned; the check recorded as effective or not effective once every action is verified or removed and not before that day, not effective returning the CAPA to Implementing for a new revision of its plan whose next check is planned on a later day, every check kept and never changed, a closing signing the planned check and the checks before the one it closes on; closing signed by a supervisor who is not the owner and reopening with a reason, every signed closing kept; lists of open, mine and overdue CAPAs and of open, mine, overdue and to-verify actions and requests for more time. A nonconformance records, before it closes, whether a CAPA is needed, with the CAPA linked or the reason none is. Trend rules on nonconformances, written by a supervisor: the sources counted, all together or by area, source or both, over a period of laboratory days that includes today, at or above a threshold; counted by a scheduled job and whenever a rule is saved, each record counted once per rule and one trend per rule and group waiting at a time; what a rule counts fixed once written, its name, period and threshold changed and the rule retired with a reason, never deleted; each trend reached (`TRD-000123`) keeping the rule as it stood and the records it counted, read by every staff role, its supervisors told by an email notice with no content, and its CAPA decision recorded once by a supervisor: a CAPA opened for the trend, a CAPA that is not closed linked, or no CAPA with the reason. A recurrence watch after each signed CAPA closing, for a period of 1 to 730 days a supervisor sets (none by default), over the areas and sources of the nonconformances linked to the CAPA, signed with the closing and ended by a reopening; a nonconformance raised during it with one of those areas and sources, or corrected to one, marked on both records as a possible recurrence, listed under Recurrences, its CAPA's owner told by an email notice with no content, and recorded once, with a note, as a recurrence or not by the CAPA's owner or a supervisor; watches and marks never deleted. A quality summary of the last twelve months for management review, read by every staff role: nonconformances raised by month and source and by area; CAPAs opened and signed closings by month, with the median and longest days from opening to each closing and the effectiveness checks recorded, effective or not, and by what they were opened for and by the area of their linked nonconformances; the actions of approved plans by the month they fall due, done on time, done late, overdue or not yet due, and how many were given more time; and requests for more time by the month asked, granted, refused, lapsed or waiting; counts only, with no target. Not built: trend rules that count complaints and tickets, which wait for a decision on who may see counts of restricted categories (under Next); files on other kinds of record, which come with the items that build those records; a preview of files in the page; checking that a linked record exists in the other system; the downloads of a quality record's files in the Audit review workspace, which lists the access records of tickets; an action's verification signed with the meaning Verified, which comes with signatures at the level of OpenBGA QM LIMS; refusing a supervisor who approves the plan of a CAPA they own, which comes with signatures at the level of OpenBGA QM LIMS ([open decision](#open-decisions) 11); a preset risk scale ([open decision](#open-decisions) 4); a default review period for documents, an editor inside the application, line-by-line comparison of versions, parallel review routing and control of printed copies; checklist libraries and scoring for internal audits, a default frequency for an audit programme's items, audits of suppliers, audits by clients and cancelling a planned audit; and recalls, field corrections, reports to authorities and requests for corrective action sent to suppliers, which stay in the laboratory's or manufacturer's own quality system. |
| Scheduled jobs | One management command, run by a scheduler every few minutes, that sends email notices from a durable outbox with retries, tells the people responsible, as they stand when it decides, when a service clock passes its due time and, when an administrator sets a period, closes resolved tickets; an administrators' page shows the jobs' last runs and notices that need attention. The jobs act as an account of their own, named with a random suffix nobody can know in advance, so a person's account registered at the same moment under its old name, in any letter case, neither delays its first use nor ends up differing from it only in case. The public demonstration has no scheduler and keeps email off |
| Release checks | On every pull request and weekly: static analysis of the application code and its workflows, an audit of the locked and vendored dependencies for known vulnerabilities, a scan of the history for committed secrets and a scan of the container image; a software bill of materials of the image for each run and each published release; the security policy says what is checked and what is not. Penetration testing, a bug bounty and scanning of anyone's deployment are left out |

## Why this order

The maintainers have chosen to take the quality records further ([open decision](#open-decisions)
1). Five pieces of work lead Next, in this order: full corrective and preventive action (CAPA);
internal audits whose findings feed it; document control completed with review periods, the
master list and read acknowledgement; signatures and record history brought to the level OpenBGA QM LIMS keeps; and an
inbound API through which the other OpenBGA products open and follow quality records and read
supply orders and pickups.

Each of the five is split into parts that are useful on their own. CAPA started with files and linked
records, because a plan's evidence, a verification and an audit finding all need them, and then the
CAPA record with its approved plan. CAPA is now built, its trends and the counts a management review
reads included, apart from trends in complaints and tickets, which wait for a decision on who may
see counts of restricted categories. Audits follow the CAPA record, so that a finding can open or join
one; audits, findings and their CAPA, what each audit examined, the audit programme and its summary for management review are built. Document review periods, signed reviews and the master list are built, and so is read acknowledgement,
which uses each new version's record of whether it must be read again to decide who is asked. Signatures and
record history come fourth: they change every signature and history built before them, CAPA closings,
audit reports and acknowledgements included, so building them after those means one pass over all of
them. The API comes last of the five because what it reports, a nonconformance's status and its
CAPAs, must exist first. Training records come after the five, since none of them needs training
records, and before the competency records that do.

The privacy records, staff access by team, encryption inside the application and tamper-evident
audit records complete the safeguards. They keep their order among themselves and now follow the
quality work: none of them needs it, and it needs none of them. The incident record reuses the
corrective actions and the CAPAs that are built; the audit seal needs the
scheduled job, which is built, and also covers the fuller history and the sign-offs the fourth item
writes. Email comes after the outbox it depends on, and
reminders and due lists gather the dates that every module above sets.

Sign-in, sessions, re-authentication, access records for sensitive reads, the audit review
workspace, the access report and signed access review, end dates on grants, the record of what a
deactivated account held and emergency access are built, which a laboratory that handles
patient-linked tickets needs before real use. Each answers a safeguard the HIPAA Security Rule
names.

Requests that wait for someone's decision were added on 2026-12-07, after a study of how
laboratories handle them: a referred (send-out) test, an add-on test, a new test for the menu or an
amended report in a clinical laboratory, and a request for analysis, rush work, a retest or
technical support in an industrial, contract or research laboratory. Five items in Next build them
on the desk, after document control, and before signatures, the API and the privacy records, because they are desk work
that needs nothing unbuilt. Approval steps come first and are useful alone. Conditions and ordered
steps, then time targets and reminders, refine them. Tasks need none of the three. The presets come
last of the five because their forms use all four. Approval by the client organization, signed
decisions and the counts are in Later, each after what it depends on.

Three choices shape those items, and the study is the reason for each. First, who approves, what
makes a request need approval, in what order and within what time are the laboratory's settings on
each ticket form, and the product ships none of them. In the published accounts read, the approver
of a referred test was a pathologist in training, a pathologist, the laboratory director, a genetic
counselor, a named specialist or a committee; the trigger was a list of tests, a cost, every
unlisted order or the expected date of the result; and an add-on test was decided by the staff who
work the specimen. Second, an approval is a record beside the ticket's status, with the outcomes
approved, approved with changes and declined, and not a new status or a workflow the laboratory
draws. A reviewer often has to ask the requester a question while the decision waits, so a ticket
can be waiting for a decision and waiting on the client at once. The laboratory request systems
whose public documentation was read ship one fixed sequence with a few settings, and the
documentation of the service desk products that let an administrator draw workflows describes
approvals that wait for ever, an approver who has left and is not replaced, and rules that must run
in a set order. A configurable workflow engine stays [not planned](#not-planned). Third, time
passing never decides. No laboratory in the accounts read treats silence as approval; where nobody
answers, the work stays stopped. A step past its time is shown, its approvers are reminded and a
supervisor is told.

Later starts with time worked on a ticket, which needs nothing unbuilt, then the desk features staff
use daily, then the remaining quality records in the order their dependencies allow. Outbound
webhooks, single sign-on and the fuller supply and pickup work matter once a laboratory uses the
desk every day, so they come last.

Lab eVal, the software validation module, was added on 2026-12-08, after a study of what rules,
standards and
guidance ask of a laboratory that brings software into use or changes it: a LIMS upgrade, instrument
software, a spreadsheet, an interface or a service a supplier hosts. Five items in Next, after
document control and ahead of the requests that wait for a decision
([open decision](#open-decisions) 18), follow the laboratory's own sequence: a register of its software with each system's
intended use, a plan with requirements and risks, testing with evidence, exceptions and the release
decision, and then the history, later changes and periodic review. The first needs nothing unbuilt,
and each of the others needs only the one before it.

Four choices shape them. First, the same record serves every industry. Every text read asks for the
same few things: the intended use stated, the laboratory's own requirements, a judgement of risk that
sets how much is tested, the supplier's evidence accepted for the unmodified product while the
laboratory checks its own configuration, calculations and interfaces, evidence of testing before
use, failures recorded with what was done, a release decision by a named person, and changes
assessed and tested again before use. The texts differ in vocabulary, in formality, in who signs,
in review intervals and in retention, so those are the laboratory's settings and the product ships
none. Second, the work is sized to the risk. A spreadsheet takes a page and a LIMS upgrade a full
plan, and testing can be scripted or unscripted, because the guidance read moves away from testing
everything to the same depth. Third, a validation does not end at release. The findings read most
often were about what came after: an upgrade or a release pushed by the supplier with no record of
what it affected, and systems never reviewed again. Each approved version is therefore kept, and
the next change starts from it. Fourth, these items say what the laboratory records and decides,
and leave the fields, pages and wording to whoever builds them. Read the sources again, look at how
laboratories of more than one industry do the work, and choose the design then.

Assistant access was added on 2026-12-09 ([open decision](#open-decisions) 19). People who use an AI
assistant for their work want it to look up a ticket, a client organization or a corrective action
without copying text by hand, and the Model Context Protocol is the common way an assistant connects
to an application. The server is part of the application, is off until the laboratory switches it
on, and acts as the signed-in person with that person's permissions. Three items in Next, after Lab
eVal and ahead of the requests that wait for a decision ([open decision](#open-decisions) 20), build
it in the order its risks allow: connections first, with nothing from a record leaving; then
look-ups of what the person may already open; then patient information, the only part a laboratory
must decide for each assistant. None needs anything unbuilt. Changes made through an assistant are
in Later, limited to desk actions that carry no decision.

Four choices shape them. First, the laboratory decides which assistants connect and what they
receive, because whoever runs an assistant holds what is sent to it. The list of allowed assistants
starts empty, and every kind of content beyond record facts starts off. Second, an assistant has no
rights of its own. Each call is checked as the person stands at that moment, by the rules of the
page that shows the same record, so a role removed or an account deactivated takes effect on the
next call. Third, text in a record is data. An assistant can be misled by what a client wrote in a
ticket, so look-ups are narrow, paged and limited, read only in Next, and nothing is signed, decided
or reviewed through an assistant. Fourth, assistant access adds no figure of its own. Counts and
indicators belong to the pages that define them.

## Next

### Trends in complaints and tickets

- **Delivers:** trend rules, like those on nonconformances, that count complaints and tickets of
  chosen categories, by category or client organization, over a period of laboratory days and at or
  above a threshold, each trend reached waiting for a supervisor's CAPA decision.
- **Basis:** ICH Q10 §3.2.2 (trends as a source of corrective and preventive action); FDA, Quality
  Systems Approach (2006) §IV.D.1 (trending as often as risk warrants); TNI 2016 Volume 1 Module 2
  §4.12 (trend and risk analysis as sources of preventive action).
- **Depends on:** nothing unbuilt.
- **Leaves out:** statistical process control, charts beyond counts, and trends in results or
  measurements, which stay in the laboratory's LIS or LIMS.
- **Skip until:** the maintainers decide who may see counts of tickets in restricted categories
  ([open decision](#open-decisions) 14).

### Lab eVal: software register and intended use

- **Delivers:** a register of the software the laboratory relies on, whatever its kind: a LIMS or
  LIS, instrument and data-system software, spreadsheets and calculations the laboratory wrote,
  interfaces between systems, and services a supplier hosts. Each entry has its owner, its intended
  use in the laboratory's words, the supplier, the version and configuration in use, the systems it
  is connected to, and a risk level with the reasoning, on a scale the laboratory keeps. The
  register shows which version of each system is approved for use, which is being validated and
  which is retired. The first part of Lab eVal, an optional software validation module, switched on
  by an administrator.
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
  states what differs from the version last approved. It holds the requirements the laboratory sets,
  each with its risk, and for each how it will be shown to be met: a test by the laboratory,
  evidence from the supplier or from an earlier validation, attached with the reason it is accepted,
  or no test, with the reason. How much is planned follows the risk, at a level of formality the
  laboratory chooses. The plan is approved with a signed sign-off by the people the laboratory names
  before testing starts, and every approved revision is kept.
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
  found. Each run records the actual result, whether it passed, who ran it and when, with evidence
  as files: screenshots, exports, logs and the output of automated tests, inspected and given a
  checksum like other files. A recorded result is never changed, and a correction adds a record with
  its reason. A coverage view, worked out on each reading, shows requirements with no test or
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

- **Delivers:** an exception for a failed test or anything unexpected: what happened, its effect,
  the correction and the retest, with the first result kept, or its acceptance with a reason and
  any limit on use. A readiness list the laboratory keeps, such as procedures updated, people
  trained, access set and data moved, each item answered with a note. A release decision signed by
  the system's owner and by the quality role the laboratory names, on a form that shows the open
  exceptions, the requirements not covered and the readiness list. The outcome is approved for use,
  approved with stated limits or not approved, and the register shows the version approved from
  that date.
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
  follow, printable and as an archive with its files: the intended use, the plan, the requirements
  with their coverage, the tests and results, the exceptions and the sign-offs, each export
  recorded. A change notice on a system, including a release the laboratory did not choose: what is
  changing, what it affects among the functions the laboratory uses, and the decision, either no
  validation needed, with the reason, or a validation started from the last approved one, whose
  requirements and tests are carried over for the laboratory to choose what to assess again. A
  periodic review at an interval the laboratory sets, which gathers the changes, exceptions and
  linked nonconformances since the last one and is signed with its conclusion. Retirement of a
  system, with the reason and where its records remain readable.
- **Basis:** ISO/IEC 17025:2017 §7.11.2 (changes authorized, documented and validated before
  implementation); ISO 13485:2016 §4.1.6 (validation before first use and after changes); EU GMP
  Annex 11 §10 and §11 (change control; periodic evaluation); OECD GLP Advisory Document No. 17;
  PIC/S PI 041-1; FDA, Computer Software Assurance (2026), on a supplier's change notices, the
  laboratory's assessment of their effect and testing by risk. Clinical accreditation checklists
  ask for testing after each change and set intervals for some checks.
- **Depends on:** Lab eVal: exceptions and release decision. Review dates join reminders and due
  lists, and a change notice can refer to a change record, where those are built.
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
  are never accepted at this address. In this part an assistant can ask one thing, whom it acts for:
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
  The other three classes are settings on the Assistant access page, each off at the start, and the
  page says that text people wrote can hold patient information the application does not know about.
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
- **Basis:** 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary: which people need which
  categories of information); §164.312(b) (audit controls); the Model Context Protocol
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
  off at the start and separate from every other setting ([open decision](#open-decisions) 21). An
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
- **Basis:** 45 CFR §160.103 (a person who creates, receives, maintains or transmits protected
  health information for a covered entity is its business associate); §164.502(e)(1) and (2)
  (disclosure to a business associate on satisfactory assurance, documented in a written contract);
  §164.502(b) (minimum necessary); §164.514(b)(2)(i) (the identifiers whose removal the safe harbor
  asks, among them dates, record numbers and any other unique code, so text and links that name a
  specimen or an order can be patient information without a name); §164.312(b). Whether an agreement
  is needed, and whether one is adequate, is the laboratory's judgement.
- **Depends on:** assistant access, part 2.
- **Leaves out:** judging an agreement or a provider; removing identifiers from text; patient
  information for portal accounts; tickets in restricted categories; and several values in one
  answer.

### Approval steps on ticket forms

- **Delivers:** an approval step on a ticket form, set by an administrator: its name, what the
  approver is asked to check, and its approvers, who are named staff, the members of a team or both,
  any one of whom decides. A ticket raised with the form, on the desk or in the portal, waits for
  the decision from that moment. The wait is shown beside the ticket's status and is not a status of
  its own, so a ticket can wait for a decision and wait on the client while the approver asks a
  question. Each approver has a To decide list and gets an email notice with no ticket content. The
  decision is approved, approved with changes or declined, with a reason for the last two and an
  optional reply to the client, and is kept with the form answers as they stood, never changed
  afterwards. A ticket is not resolved while a step waits. The assignee or a supervisor records that
  the request was withdrawn, with a reason, which ends the step. One of the step's approvers or a
  supervisor asks for a decided step to be decided again, with a reason, for an appeal or a change
  in what was asked, and every decision is kept. A correction of a form answer after the decision
  marks the decision as made before the change. The person who raised a ticket that has no client
  organization never decides it. In the portal the client sees waiting for a decision, approved or
  declined, and is told by the notice sent today. The ticket list filters by approval state. A step
  none of whose approvers is active is marked on the ticket and on the form's page, for supervisors
  and administrators to act on. A step added or changed applies to tickets raised afterwards. For a
  restricted category the approvers are chosen among the people who can open its tickets.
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
  gives, each asked only once the step before it is approved, and a decline ending the steps after
  it; a condition on a step, so that it applies only to some tickets: a choice answered with one of
  the listed values, a number at or above a value the laboratory enters, a confirmation ticked, a
  catalog item ordered, or the ticket's priority, with up to three such tests that must all hold; a
  step whose condition does not hold is recorded as not needed, with the answers that made it so;
  while a step waits or has not started, a correction of an answer its condition reads works the
  condition out again, and after its decision the correction marks it as for the first item; the
  form's page shows each step with its condition in words, and can be tried against sample answers.
- **Basis:** the same as approval steps on ticket forms. In the accounts read, review applied to
  some requests only: tests on a restricted list, a cost at or above an amount, a result not
  expected before discharge, rush work, hazardous samples, or work to be subcontracted; and where
  there was more than one level they followed one another, such as the laboratory, then the person
  who pays, then the department. ISO/IEC 17025:2017 §7.1.1 c) (the customer told of work an external
  provider will do, and approving it).
- **Depends on:** approval steps on ticket forms.
- **Leaves out:** conditions written as formulas or scripts, conditions over the client
  organization, its type or its site, steps that run side by side, a step that sends a ticket back
  to an earlier one, amounts or lists shipped as defaults ([open decision](#open-decisions) 4), and
  looking up a test's price or its place on a formulary in another system.

### Approval targets and reminders

- **Delivers:** an optional time for each approval step, in hours on one of the laboratory's
  business calendars or around the clock, counted from the moment the step is asked; the To decide
  list and the ticket show when each decision is due and which are past it; reminders to a step's
  approvers at an interval the laboratory sets, and one notice to supervisors when a step passes its
  time, through the outbox and with no ticket content; a setting on each service target for whether
  the resolution clock pauses while a decision waits, as it has for waiting on a third party, off by
  default. A step past its time stays waiting: nothing is approved, declined or closed by time.
- **Basis:** the times found were the laboratories' own and differed: review within one business
  day in one policy, two hours for a signature in another, a committee that meets monthly in a
  third. Reviews that take long can outlast a specimen's stability, which is why a waiting decision
  is shown and chased. ISO 15189:2022 §7.2.7.2 (time limits for requesting additional examinations).
- **Depends on:** approval steps on ticket forms; scheduled jobs and the notification outbox.
- **Leaves out:** a default time ([open decision](#open-decisions) 4); a decision made by time
  passing ([open decision](#open-decisions) 16); passing a step to another approver on a schedule;
  time limits by specimen stability, which the laboratory's LIS knows; and a time for the client's
  own approver.

### Tasks on a ticket

- **Delivers:** tasks on a ticket, for work that several people or teams do before it can be
  resolved: each with a title, a team, an optional person on that team, an optional due date and a
  note, added by the assignee, a member of the ticket's team or a supervisor; marked done with what
  was done, by its person, a member of its team or a supervisor, or cancelled with a reason, and
  never deleted; a task list on a ticket form, created with each ticket raised with it; My tasks
  and team task lists with overdue first, and an email notice of a task given to a person, with no
  content; a ticket is resolved only when each task is done or cancelled; tasks are for staff and
  never shown to clients; on a ticket in a restricted category a task goes only to people who can
  open it. Each change to a task is a change to the ticket, recorded in its timeline.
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
  presets already have or add. For every laboratory: an add-on to work already received, a rush or
  priority request, a retest or re-analysis, an amended or reissued report, and keeping, returning
  or releasing samples. For clinical laboratories: a referred (send-out) test that needs review, a
  new test for the menu, and acceptance of a specimen that cannot be collected again. For
  environmental, food and manufacturing laboratories: a request for analysis, with the samples and
  their count, the tests or the problem to solve, the date needed, hazards, and what to do with the
  samples afterwards, and work to be subcontracted. For internal requesters of any laboratory: a
  change to a test, a client or a report in the laboratory's systems, and technical support. Each
  form has its fields, its steps by name with their conditions left for the laboratory to fill, and
  its task list. A step with no approver asks nothing, so loading a preset changes no ticket until
  the laboratory names its approvers. A form's task list can be created when its last step is
  approved, not when the ticket is raised. Forms refer to orders, samples and reports by number, as
  links. A laboratory's own departments or project teams are client organizations, so their people
  ask through the portal.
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

- **Delivers:** one sign-off record for every signature, which audit reviews and access reviews also
  use from then on, while the reviews already signed stay as signed; at each signing the username
  and the password typed again, and a code from the authenticator app where the laboratory requires
  it for signing; a limit on failed signings for each account, kept apart from the sign-in limit,
  after which signing is refused for a period the laboratory sets; each refused signing recorded as
  a change event as well as in the sign-in history, so audit review lists it; on each sign-off, the
  factors given, how the session signed in and the revision of the record signed, signing refused
  when the record changed after the form opened, as for documents today; the meanings Approved,
  Reviewed, Acknowledged, Verified and Rejected, a CAPA action's verification signed with the
  meaning Verified, and a signed rejection where a step can be refused, such as a document version
  returned or a CAPA plan not approved; a laboratory setting for each kind of signature that
  refuses a signer who wrote or did the work signed, on by default for
  document approval, CAPA plan approval and closing, action verification and audit reports, and
  turned off only with a reason ([open decision](#open-decisions) 11); the signer's printed name,
  the meaning, and the date and time with the time zone on each signed record's page, its printable
  view and each export of it; a command, a line on Security settings and the scheduled job that take
  every sign-off's checksum again and report any that no longer matches.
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
  quality settings after the first save, chosen from a list the laboratory keeps or typed, and the
  change refused without one; each record's history shown field by field, with the value before and
  after, the person, the time and the reason, on nonconformances, CAPAs, audits, documents and
  ticket form details, and two revisions of a record compared side by side; a record's printable
  view and export that carry its history and its signatures, in a readable and a CSV form, each
  export recorded; on the form that signs an approval, a closing or a review, the record's history
  since its last signature; a test that fails when a service that changes a stored record writes no
  change event; and a check, by command and on Security settings, that the database triggers that
  keep history append-only are present and enabled.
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
  products first. An administrator registers each connected system, as an external system of kind
  OpenBGA product or other, and issues it tokens: each shown once and stored only as a digest, with
  its scopes and an expiry of at most 366 days, revoked with a reason, and two at a time so one can
  replace the other without a gap. A token's calls act as an account of the system's own, which
  holds no role and no staff capability. With the scope to open, a system opens a nonconformance
  with a title, what happened, a source, a proposed severity, an area, a reference to its own record
  (record type, identifier and address) and the name of the person who raised it there, as text; the
  record arrives Open for a supervisor to choose its owner, like one raised by staff, and shows
  which system and record it came from; the answer gives its number, status and the address of its
  page in Lab Ops. With the scope to read, the system reads back, for records it opened or that
  carry its reference, the number, status, whether reported results were affected, the CAPAs linked
  with their numbers and statuses, the closing date, the effectiveness result and the address of the
  record's page, which staff of the calling product follow after signing in to Lab Ops, and never
  the record's other text, its people, files or tickets. With the scope to link, it adds a reference
  to another of its records, such as an impact assessment, which the CAPAs linked to that
  nonconformance show. Each call that changes something carries an idempotency key: the same key
  with the same body returns the first answer, and the same key with another body is refused. Each
  such call writes a change event naming the system, the token by its identifier (never its secret),
  the key and the request identifier; each read writes an access record, append-only, with the
  token, the scope, the record and the result, never what was returned; both are listed in the audit
  review workspace. Calls are limited per token and in size. With the nonconformance module off, its
  calls answer as not found and keep nothing. Any valid token can read what it may do at that
  moment: its scopes, its expiry, and whether each module its scopes cover is switched on, so a
  caller tells a module switched off from a wrong address or a record not found; this read is
  recorded like the others. A field the API does not list, a person-level link and a patient-marked
  value are refused.
- **Basis:** 45 CFR §164.312(b) (audit controls), §164.312(d) (person or entity authentication),
  §164.502(b) and §164.514(d) (minimum necessary); OWASP API Security Top 10 (2023), API1 to API5
  (authorization checked for each object, each property and each function on every call;
  authentication; limits on resource use); RFC 6750 §5.3 (bearer tokens sent over TLS only, never in
  a page address, and limited in scope and audience; it advises lifetimes of an hour or less, which
  these tokens exceed, so each is scoped to one system, expires, and is revoked or replaced by the
  administrator); the Internet-Draft draft-ietf-httpapi-idempotency-key-header-09, not yet a
  standard (one key for one request body; a key reused with another body refused).
- **Depends on:** nothing unbuilt. Nothing in the other products: the API works with no system
  connected, and Lab Ops calls no other product in this part. The caller it is designed for is
  OpenBGA QM LIMS, which is expected to open a nonconformance from an out-of-specification
  investigation or an impact assessment with a token the laboratory's Lab Ops administrator issues,
  keep the number it gets back in that record's quality reference, and show the status it reads;
  where Lab Ops is not installed or does not answer, it keeps its reference as text and tries again
  with the same key. Which product keeps deviations and CAPA for work done in QM LIMS is [open
  decision](#open-decisions) 12.
- **Leaves out:** calls from Lab Ops to other products and notices of changes, which are outbound
  webhooks; opening or changing CAPAs through the API; single sign-on between products; and patient
  information in either direction ([open decision](#open-decisions) 5).

### Inbound API, part 2: ticket links

- **Delivers:** with a links scope, a system creates or updates typed links to its records on
  tickets one at a time and in bulk, finds the tickets that carry a link to one of its records, and
  sends optional snapshots of fields the administrator allows, which expire; so a laboratory system
  can push the links staff now enter by hand. Tickets in restricted categories are never found,
  returned or linked, and patient-marked values are refused. Person-level links are accepted only
  from a system the administrator allows to send them ([open decision](#open-decisions) 5), masked
  like those staff enter, and never returned. Each call is recorded as in part 1.
- **Depends on:** inbound API, part 1.
- **Leaves out:** reading from a laboratory system on demand, and HL7 or file parsing.

### Inbound API, part 3: supply orders and pickups

- **Delivers:** with an orders scope, a system reads the supply orders and pickups, meaning tickets
  in the categories the administrator lists for it, of the client organizations whose account codes
  it gives, by ticket number or by its own reference, and lists those changed since a given time:
  the ticket number and status, the organization's account code, the site, the items with their
  catalog codes and quantities, and the answers to the fields the administrator lists for it (in the
  presets, the deliver-by date the client asked for, shipped on and tracking number of a bottle kit
  order, and the ready time, container count, courier and picked up at of a pickup); never internal
  notes, other staff-only fields, patient-marked values, contacts' details or the conversation, and
  never a ticket in a restricted category. With a link scope it attaches a reference to its own
  record, such as a chain-of-custody form or a sample receipt, to the ticket as a typed link that
  staff see. An organization is matched only by the account code the laboratory gives it in both
  products, and a code that matches none is refused.
- **Basis:** 45 CFR §164.502(b) (minimum necessary); OWASP API Security Top 10 (2023), API3 (only
  the properties a caller needs returned).
- **Depends on:** inbound API, part 1. Nothing in the other products. The caller it is designed for
  is OpenBGA Environmental LIMS, which is expected to read a client's orders and pickups and link
  its chain-of-custody and sample receipt records to them; where Lab Ops is not installed or does
  not answer, its receipt works as it does today, with the order number typed by hand. Which product
  takes bottle kit orders is [open decision](#open-decisions) 13.
- **Leaves out:** opening or changing orders and pickups through the API, fulfilment status beyond
  the ticket's status, which comes with the fuller supply orders, and stock.

### Training records

- **Delivers:** training records with a topic or document version, date, method, trainer, attendees
  and an optional expiry or repeat interval the laboratory sets; optional record types that carry
  the fields their rules name, for bloodborne pathogens, hazardous-materials shipping, and privacy
  and security training; the reviewer of a training record is never the person trained; a person's
  acknowledgements and training on one list.
- **Basis:** 21 CFR §211.25(a); 29 CFR §1910.1030(g)(2), (h)(2); 49 CFR §172.704(c)(2), (d); 45 CFR
  §164.530(b) and §164.308(a)(5)(i); ISO/IEC 17025:2017 §6.2.5.
- **Depends on:** read acknowledgement of documents.
- **Leaves out:** courses, quizzes, certificates, and blocking any work on training.

### Staff access by team

- **Delivers:** a laboratory setting that limits each staff account to the tickets of its own teams,
  with supervisors reading across teams as they do now and an explicit grant for staff who work
  every team; off by default, so a small laboratory sees no change; every list, search, count,
  timeline and notice follows the same scope; where approval steps and tasks are built, a person
  asked to decide a ticket or holding a task on it opens that ticket, in a category that is not
  restricted, while the step or task is theirs.
- **Basis:** 45 CFR §164.502(b) and §164.514(d)(2) (minimum necessary: which classes of people need
  access, and to what).
- **Depends on:** nothing unbuilt.
- **Leaves out:** staff scope by client organization, and per-field rules beyond the
  patient-information capability.

### Privacy requests and identity verification

- **Delivers:** a restricted Privacy requests group of categories, available to every laboratory
  type, with forms for a request for access to records, an amendment, a restriction or confidential
  communication, an accounting of disclosures and a privacy complaint; the date received, a due date
  from a period the laboratory sets, one recorded extension with its reason, the decision, who made
  it and when the person was told; on any logged contact or ticket, a record of how the requester's
  identity and authority were checked, from options the laboratory lists. Part of an optional
  privacy records module.
- **Basis:** 45 CFR §164.524, §164.526, §164.522, §164.528, §164.530(d) and §164.514(h). The period
  for access is 30 days today. A final rule filed for publication on 2026-11-19 (FR Doc. 2026-23429)
  shortens it to 15 calendar days, with compliance due 240 days after publication. The product ships
  neither period.
- **Depends on:** nothing unbuilt.
- **Leaves out:** deciding what belongs to a designated record set, producing the records, and
  letters of denial. Also preset periods, until the maintainers decide whether a preset may carry a
  rule's period when it names its source ([open decision](#open-decisions) 4).

### Disclosure log

- **Delivers:** a disclosure record on a ticket or a person-level link with the date, who received
  the information and their address if known, a short description of what was disclosed, and its
  purpose or a reference to the request; visible only with the patient-information capability; an
  accounting for one person over a chosen period, exported for the laboratory to send. Part of the
  privacy records module.
- **Basis:** 45 CFR §164.528(a)(1), (b)(2), (d) (what an accounting holds, for the six years before
  the request). Which disclosures must be accounted for is the laboratory's decision, and the rule
  excludes many.
- **Depends on:** privacy requests and identity verification.
- **Leaves out:** deciding whether a disclosure is accountable, and disclosures made from other
  systems.

### Security incident and breach assessment records

- **Delivers:** a restricted incident record (`INC-000123`) with what happened, when and how it was
  discovered, the records and systems involved as links, containment and mitigation with dates, and
  the outcome; an assessment section with the four factors the rule lists, the conclusion, who
  reached it and when; the dates of notice to individuals, the Secretary of Health and Human
  Services and the media where given; corrective actions through a linked nonconformance or a CAPA;
  a yearly list of incidents for the laboratory's own reporting. The product
  records the assessment and decides nothing. Part of the privacy records module.
- **Basis:** 45 CFR §164.308(a)(6)(ii) (document security incidents and their outcomes, required);
  §164.402 (the risk assessment and its four factors); §164.404, §164.406, §164.408 and §164.410
  (notice without unreasonable delay and within 60 calendar days of discovery; a log of breaches
  that affect fewer than 500 people); §164.414(b); §164.530(j).
- **Depends on:** nonconformance and corrective action.
- **Leaves out:** drafting notices, counting a deadline by default, and detecting incidents.

### Encryption of sign-in secrets and patient information

- **Delivers:** authenticator secrets, recovery codes, person-level link keys and patient-marked
  answers stored encrypted with a key the deployment supplies outside the database, so that a
  database dump holds ciphertext; exact-key search keeps working through a keyed digest; a key
  identifier on each value and a command to rotate the key and re-encrypt; the security settings
  page reports whether a key is set. Existing values are converted by a new migration that respects
  the triggers protecting history.
- **Basis:** 45 CFR §164.312(a)(2)(iv) (encryption and decryption, addressable). Proposed and not in
  force: encryption of all patient information at rest and in transit (90 FR 898, proposed
  §164.312(b)(2)).
- **Depends on:** security settings and safeguards reference.
- **Leaves out:** encryption of file contents and free text, which rest on storage encryption by the
  host, and integration with a key management service.

### Tamper-evident audit records

- **Delivers:** change events, access records, sign-in history and sign-offs sealed in batches by
  the scheduled job, each seal carrying a hash of its records and of the seal before it; a command,
  and a line on the security settings page, that verify the chain and report any gap or alteration;
  a signed copy of the latest seal that an operator can keep outside the database.
- **Basis:** 45 CFR §164.312(c)(1), (c)(2) (integrity, and a mechanism to corroborate that
  information has not been altered, addressable). Today whoever controls the database can disable
  the triggers that protect history.
- **Depends on:** scheduled jobs and the notification outbox; access records for sensitive reads;
  sign-in history and re-authentication.
- **Leaves out:** an external timestamping or notary service.

### Email channel: replies out, inbound by webhook

- **Delivers:** staff replies reach a ticket's contact by email as well as the portal, by default as
  the notice sent today with no ticket content, and with the reply text only where the laboratory
  allows it for a category, never for a restricted category or a patient-marked value; inbound email
  through a provider webhook with a verified signature, threaded by message headers and then a
  signed reply address, with loop and sender checks; mail from an unverified sender is held for
  review, and a new message from a known contact can open a ticket; files that arrive are inspected
  like uploads.
- **Basis:** 45 CFR §164.312(e) (transmission security; encryption addressable). What an email may
  carry is the laboratory's decision.
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** mailbox polling, which is a Later item, rich-text composing, and email to people
  who are not a recorded contact. Also a mail route on the public demonstration, which waits for the
  maintainers to connect a provider and a domain: build and test against synthetic payloads in the
  provider's documented format.

### Reminders and due lists

- **Delivers:** a Due page for each person and team that gathers dated work from every module
  switched on: approval decisions and tasks on tickets, nonconformance and CAPA actions,
  extensions waiting for a decision, effectiveness
  checks, planned audits and responses to findings, document reviews, acknowledgements, training
  that expires, access reviews, privacy requests and laboratory certificates nearing their end date;
  reminders through the outbox at intervals the laboratory sets, and one notice to a supervisor when
  something passes its date. Each later item with a due date joins the same page.
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** escalation chains, calendar feeds and text messages.

## Later

### Time worked on a ticket

- **Delivers:** staff record the time they worked on a ticket: the person, the date, the minutes and
  an optional note of what was done, entered on its own or together with a reply, a note or a logged
  contact; the ticket shows the total time worked, the time by person, and the elapsed time from
  opening to resolution; a laboratory setting can ask for time before a ticket is resolved, for all
  categories or for chosen ones, off by default; a time entry is corrected with a reason and never
  edited; time is for staff and is never shown to clients; the ticket list gains a column and a
  filter for time worked.
- **Depends on:** nothing unbuilt.
- **Leaves out:** a running timer, billing from time, payroll timesheets, and time on records other
  than tickets.

### Approval by the client organization

- **Delivers:** an approval step that the client decides: a staff member who manages portal access
  marks portal accounts as approvers for their organization or for some of its sites, and a step on
  a ticket form can be set to ask them; the step is asked when a ticket is raised in the portal or
  logged by staff for that organization, any one approver decides it in the portal, approved or
  declined with a reason, and never the account that raised the ticket unless the laboratory allows
  it for that organization; a number field the form names as the amount approved, and, where the
  laboratory sets a margin, the step asked again when a correction takes the amount beyond it; an
  organization with no approver is shown to staff on the ticket, who record the approval they
  received another way, with how and from whom; and a step staff start on an open ticket to ask the
  client's approver to agree to a change, such as work to be subcontracted or a departure from what
  was asked.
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

- **Delivers:** a setting on an approval step that makes its decision a signature: the approver
  signs as signatures at the level of OpenBGA QM LIMS ask, with the meaning Approved, or Rejected
  for a decline, over the form
  answers and the step as shown; the sign-off is listed on the ticket and in its export, and its
  checksum is taken again with the others. Off by default.
- **Basis:** where a laboratory's own rules ask for a signed approval, such as the quality unit's
  approval of a retest under drug CGMP or a director's approval of a change to a test. Where Part
  11 applies, 21 CFR §11.50 and §11.70, as for signatures at the level of OpenBGA QM LIMS.
- **Depends on:** approval steps on ticket forms; signatures at the level of OpenBGA QM LIMS.
- **Leaves out:** signatures by portal accounts, and what that item leaves out.

### Competency and task authorization

- **Delivers:** a competency assessment per person and area with the elements the laboratory lists,
  each with a date and method, the assessor and their role, the outcome, and the next due date from
  an interval the laboratory sets; task authorizations (person, test or area, authorized by, date,
  withdrawn on). Information only, never a gate on other work.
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
  requisition help) shown in the portal from its approved effective version only, and linked from
  ticket forms.
- **Basis:** 42 CFR §493.1242(a), (d); ISO 15189:2022 §7.2.
- **Depends on:** controlled documents.
- **Leaves out:** search ranking, article feedback and templates.

### Reply templates

- **Delivers:** reply and note templates the laboratory writes, for one team or for all staff, with
  placeholders for the ticket number, the client's name and the laboratory's name; chosen in the
  composer and edited before sending; a retired template stays on record.
- **Depends on:** nothing unbuilt.
- **Leaves out:** automatic replies, and templates that pull data from other systems.

### Ticket tags, followers and mentions

- **Delivers:** tags from a list the laboratory keeps, usable in filters and saved views; staff can
  follow a ticket to receive its notices; naming a colleague in an internal note notifies them,
  within what they are allowed to read.
- **Depends on:** nothing unbuilt.
- **Leaves out:** tags that clients can see or set, and following by portal accounts beyond today's
  notices.

### Desk reports and list export

- **Delivers:** monthly counts of tickets by team, category, client organization and channel;
  first-response and resolution targets met and missed; time to first response and to resolution;
  time worked on tickets by person, team, category and client organization; complaints opened and
  closed; each report and the ticket list exported as CSV within the reader's scope, without
  patient-marked values or person-level keys, and with each export recorded.
- **Basis:** 42 CFR §493.1239 (ongoing quality assessment, documented); ISO 15189:2022 §5.5 d)
  (indicators such as turnaround achieved).
- **Depends on:** access records for sensitive reads, which record the exports; time worked on a
  ticket.
- **Leaves out:** charts beyond simple trends, delivery on a schedule, and a report builder.

### Request and approval counts

- **Delivers:** for each ticket form with an approval step, by month: tickets raised, each step's
  decisions as approved, approved with changes, declined, withdrawn or not needed, the median and
  longest time from asked to decided, and how many passed their time; decisions by client
  organization; open tasks and tasks done late by team; and, where the form names one number field
  for it, the total of that field by outcome, so a laboratory can see what the requests it declined
  or changed would have amounted to; counts only, with no target, exported as CSV with each export
  recorded, and tickets in restricted categories left out.
- **Basis:** 42 CFR §493.1239 (ongoing quality assessment, documented); ISO 15189:2022 §5.5 d). The
  published accounts of referred test review report these same counts: requests reviewed, the share
  cancelled or changed, and the cost they stood for.
- **Depends on:** desk reports and list export; approval targets and reminders; tasks on a ticket.
- **Leaves out:** counts by approver, prices taken from another system, and tickets in restricted
  categories, which wait for [open decision](#open-decisions) 14.

### Sample and requisition problem reasons

- **Delivers:** a reason list the laboratory keeps (labelling, volume, container, transport,
  requisition and others) on tickets in the sample problem and requisition categories; counts per
  client organization, site and reason by month, in desk reports and on the client's record, so that
  repeated problems from one site are visible.
- **Basis:** 42 CFR §493.1249(a)-(c) (preanalytic problems monitored, the effect of corrective
  actions reviewed, and the activity documented); §493.1242(a) (policies for specimen acceptability
  and rejection).
- **Depends on:** desk reports and list export.
- **Leaves out:** specimen-level data and the decision to reject, which stay in the laboratory's
  systems.

### Accessibility conformance

- **Delivers:** an automated accessibility check of every staff and portal page at phone and desktop
  widths in both themes, run with the browser journeys; a review of the main journeys with a
  keyboard and a screen reader, with what fails fixed; an accessibility statement in `docs/` that
  lists what was checked, against which criteria, and the known gaps.
- **Basis:** 45 CFR §84.84(b) (web content of recipients of HHS funding meets WCAG 2.1 Level A and
  AA from 2027-05-11 for recipients with fifteen or more employees and from 2028-05-10 for smaller
  ones). Whether a laboratory is a recipient is its own question.
- **Depends on:** nothing unbuilt.
- **Leaves out:** a third-party audit or certification.

### Client notices with acknowledgement

- **Delivers:** a notice to chosen client organizations, sites or organization types, with a title,
  text, effective dates and whether an acknowledgement is asked for; shown in the portal and
  announced through the outbox with no content in the email; a list of who has acknowledged and who
  has not, from which staff can open follow-up tickets; a nonconformance can link a notice as the
  record that clients were told.
- **Basis:** 42 CFR §493.1291(k) (prompt notice of reporting errors) and §493.1234 (communication
  problems identified and documented); ISO 15189:2022 §6.7.1 (users told of changes that affect
  them).
- **Depends on:** scheduled jobs and the notification outbox.
- **Leaves out:** results, corrected reports and patient information in a notice, and text messages.

### External assessments, licences and certificates

- **Delivers:** the certificates already kept in the laboratory profile extended to licences and
  accreditations, each with its issuing body, number, scope, dates, an owner and a file, and an end
  date that appears in the due lists; an assessment record for an inspection or accreditation visit
  with its date, the body and its findings, recorded like the findings of an internal audit, each
  with its reference, due date, owner and plan of correction, opening a nonconformance or a CAPA for
  the corrective action.
- **Basis:** 42 CFR §493.1816(a)-(b) (a plan of correction acceptable in content and time frames;
  deficiencies corrected within 12 months) and §493.1773 (records available to inspectors).
- **Depends on:** internal audits, part 1; controlled documents.
- **Leaves out:** accreditors' portals, tables of accredited scope, and checking a certificate with
  its issuer.

### Proficiency testing

- **Delivers:** a proficiency testing event with its program, due date, analyst, attestation
  sign-offs by the analyst and the director, score, acceptable or not, and evaluation; an
  unacceptable result opens a nonconformance.
- **Basis:** 42 CFR §493.801(b), §493.803 and §493.1236.
- **Depends on:** nonconformance and corrective action; controlled documents.
- **Leaves out:** programs' scoring rules and charts.

### Quality indicators

- **Delivers:** indicators the laboratory defines, each with a name, what it counts, a target, an
  owner and a review interval; values calculated monthly from tickets, service clocks, complaints,
  sample problem reasons and nonconformances, or entered by hand with a note for figures held
  elsewhere; a review record per period with the action decided.
- **Basis:** 42 CFR §493.1239, §493.1249, §493.1289 and §493.1299 (quality assessment of each phase,
  documented); ISO 15189:2022 §5.5 d) and §8.8.2.
- **Depends on:** desk reports and list export; nonconformance and corrective action.
- **Leaves out:** statistical process control and figures pulled from other systems.

### Management review and service report

- **Delivers:** a review record with minutes, decisions and action items, and a summary of counts
  from the other modules; a service report of tickets, targets met and complaints by client
  organization and month.
- **Basis:** ISO/IEC 17025:2017 §8.9; ISO 15189:2022 §8.9.
- **Depends on:** full CAPA, part 4; internal audits, part 2; proficiency testing; quality
  indicators.
- **Leaves out:** dashboards beyond counts.

### Personnel credentials and position descriptions

- **Delivers:** the part of a personnel record a laboratory holds itself, on one page per staff
  member: credentials (licence, certification, degree or other) with the issuer, number, dates and a
  file, a position description linked to a controlled document, and the training, competency and
  authorization records already kept; end dates join the due lists. Visible to the person, their
  supervisor and administrators.
- **Basis:** 42 CFR Part 493 Subpart M (personnel qualifications); ISO 15189:2022 §6.2.5; 21 CFR
  §58.29(b).
- **Depends on:** training records; competency and task authorization.
- **Leaves out:** leave, appraisal, pay, health and disciplinary records, which belong in a
  personnel system, and checking a credential with its issuer.

### Change control and planned deviations

- **Delivers:** a change record with its description, reason, assessment of effect, approver,
  effective date, and the documents and training it touches, closed when those are done; a planned
  deviation as the same record marked as a departure, with its justification, its limit in time or
  scope, and its approver.
- **Basis:** 21 CFR §58.81(a) and §211.100(b) (changes authorized; deviations recorded and
  justified); ISO 15189:2022 §5.5 c).
- **Depends on:** controlled documents; CAPA records, whose actions can open a change record.
- **Leaves out:** multi-stage routing, and validation plans, which are Lab eVal, under Next.

### Declarations of impartiality and confidentiality

- **Delivers:** a declaration the laboratory words (confidentiality, impartiality, interests to
  disclose, data integrity), assigned to staff at a repeat interval it sets and signed with a
  sign-off; a disclosed interest is reviewed by a supervisor.
- **Basis:** ISO 15189:2022 §4.1 and §4.2.3; ISO/IEC 17025:2017 §4.1 and §4.2.
- **Depends on:** read acknowledgement of documents.
- **Leaves out:** monitoring of relationships.

### Recurring checklists

- **Delivers:** checklist templates with items, an interval and an assignee or team; dated runs
  created by the scheduled job; each item marked done, failed or not applicable with a comment, and
  the run signed; overdue runs in the due lists; a failed item can open a ticket or a
  nonconformance. For daily, weekly and monthly maintenance, storage checks, safety rounds and
  opening or closing duties.
- **Basis:** 42 CFR §493.1254(a) (maintenance and function checks performed and documented) and
  §493.1252(b) (storage conditions monitored and documented).
- **Depends on:** scheduled jobs and the notification outbox; controlled documents.
- **Leaves out:** readings from sensors, charts, and limits that judge a reading.

### Client onboarding checklists

- **Delivers:** a checklist run against a client organization when an account is set up or changes,
  with the steps the laboratory lists (requisitions, supplies, courier schedule, portal accounts,
  agreement review), each with an assignee and a date, shown on the client's record.
- **Depends on:** recurring checklists.
- **Leaves out:** steps performed in other systems.

### Equipment register

- **Delivers:** an asset register with calibration and maintenance events and a next-due date the
  laboratory enters, in the due lists and linkable from a nonconformance.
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
  outcome and a file, and a history of reviews; review dates in the due lists.
- **Basis:** ISO 15189:2022 §6.7.1; ISO/IEC 17025:2017 §7.1.
- **Depends on:** controlled documents.
- **Leaves out:** quotes, prices and contract templates.

### Service disruption log

- **Delivers:** a disruption record for an outage or limited service with its start, end, what was
  affected and what was done, linked to the client notice that announced it; a record of each
  exercise of the laboratory's continuity plan with its date, scenario and lessons.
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
  organization; the duplicate closes with a link, its entries and files stay where they are and can
  be read from the ticket that continues, and whoever raised it is told which ticket continues.
  Nothing is moved or deleted.
- **Depends on:** nothing unbuilt.
- **Leaves out:** merging across organizations.

### Ticket record export

- **Delivers:** one ticket with its conversation, form answers, file list and history as a printable
  document, and with its files as an archive, for a records request or an inspection; patient-marked
  values and person-level keys appear only for staff with the capability and only when asked for;
  the output names who produced it and when, and each export is recorded.
- **Basis:** 42 CFR §493.1773 (records retrievable for inspection); 45 CFR §164.524 (copies for an
  access request, where the laboratory decides the ticket is in scope).
- **Depends on:** access records for sensitive reads.
- **Leaves out:** export of all tickets at once, and redaction tools.

### Assistant access (MCP): desk actions

- **Delivers:** changes an assistant makes as the person ([open decision](#open-decisions) 22), each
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
  laboratory registers, sent through the outbox with retries, carrying the ticket number and the
  event and no ticket content; and notices to a connected system when a nonconformance it opened, or
  a CAPA linked to it, changes status, so that OpenBGA QM LIMS need not ask again.
- **Depends on:** scheduled jobs and the notification outbox; inbound API, part 1.
- **Leaves out:** payloads with conversation text or patient information.

### Single sign-on for staff

- **Delivers:** staff sign-in with OpenID Connect, linked to existing accounts by issuer and
  subject, with local sign-in kept for the first administrator and for portal accounts; the
  laboratory chooses whether a sign-in through its identity provider satisfies its second-factor
  rule.
- **Depends on:** required two-factor sign-in and password rules.
- **Leaves out:** SAML, accounts or roles created from the identity provider, and single sign-on for
  portal accounts.

### Passkeys and security keys

- **Delivers:** a passkey or security key as a second factor and as a way to sign in, enrolled and
  removed by the person, with recovery codes as the fallback.
- **Depends on:** required two-factor sign-in and password rules.
- **Leaves out:** requiring a particular kind of key, and attestation of devices.

### Attachment scanning

- **Delivers:** a connection to a malware scanner the deployment runs; a file is held until scanned,
  a file that fails is quarantined with a reason, and the "not scanned" state stays visible where no
  scanner is set.
- **Basis:** 45 CFR §164.308(a)(5)(ii)(B) (protection from malicious software, addressable).
- **Depends on:** nothing unbuilt.
- **Leaves out:** removing content from files, and scanning by an outside service. Also a scanner on
  the public demonstration, which is new spending for the maintainers to approve: build and test
  against a scanner in the test environment.

### Retention schedule and review list

- **Delivers:** a retention period the laboratory sets for each class of record (tickets, files,
  quality records, privacy records, audit and access records); a hold that keeps named records
  regardless of period; a list of records past their period, for the laboratory to review. The
  application still deletes nothing.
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
- For Lab eVal: a record that data moved between systems arrived complete, results of
  automated tests sent by a test tool through the API, and qualification records of an instrument
  with its software, beside the equipment register.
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
| A configurable workflow engine | Each record type has the few statuses its rules need. Approval steps on ticket forms are one fixed mechanism: the laboratory sets who decides, for which tickets, in what order and within what time, and draws no statuses, transitions or scripts |
| Hosting, backups, network controls and physical safeguards | They belong to whoever deploys. See [operations](operations.md) |

## Open decisions

Each changes the order or a design. Until the maintainers decide, the default applies.

| # | Decision | Default applied |
| --- | --- | --- |
| 1 | How far the product goes into quality records for the whole laboratory, beyond those that touch clients | Decided 2026-12-01: further. Full CAPA, internal audits, document control with read acknowledgement, signatures and record history at the level of OpenBGA QM LIMS, and an inbound API for the other OpenBGA products lead Next. The other quality records keep the order on this page |
| 2 | Who approves controlled documents | An approver designation per document type and a laboratory director setting. The product never judges who qualifies |
| 3 | What a sign-off asks for, and what the product says about signatures | The password entered again at each signing today. Once signatures reach the level of OpenBGA QM LIMS: the username and the password typed at each signing, and an authenticator code where the laboratory requires one for signing. A signing PIN apart from the password, as OpenBGA QM LIMS uses, is not planned unless the maintainers choose it. The wording under that item, read by counsel before a stable release |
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
| 19 | Whether an AI assistant may connect to the application | Decided 2026-12-09: yes, through a Model Context Protocol server that is off until the laboratory switches it on and acts as the signed-in person. The application still calls no model itself |
| 20 | Where assistant access sits in the order | Three items in Next, after Lab eVal and ahead of the requests that wait for a decision, with desk actions in Later. The maintainers can move them |
| 21 | Patient information through an assistant | Off. Turned on for one assistant at a time after the laboratory records that an agreement covers it, for holders of the capability only, one value to a call. The inbound API keeps its own rule ([open decision](#open-decisions) 5). The maintainers can drop part 3 |
| 22 | Whether an assistant may change anything | Nothing in Next. In Later: internal notes, taking a ticket, logging a ticket, and a portal account's own tickets and replies, each off until switched on. Never a signature, a decision, a reply from staff to a client or a change of status |

## Sources

Regulatory texts are United States federal sources unless a row names another. They explain why an item exists and say nothing
about what a particular laboratory must do. Each laboratory identifies the rules, accreditation and
contracts that apply to it.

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
| For assistant access: the [Model Context Protocol specification](https://modelcontextprotocol.io/specification/2026-07-28), revision 2026-07-28, with its [changes](https://modelcontextprotocol.io/specification/2026-07-28/changelog), [transport](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), [authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and [tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) pages and its [security guidance](https://modelcontextprotocol.io/docs/2026-07-28/tutorials/security/security_best_practices); [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728.html), [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414.html), [RFC 8707](https://www.rfc-editor.org/rfc/rfc8707.html), [RFC 9207](https://www.rfc-editor.org/rfc/rfc9207.html) and the Internet-Drafts [draft-ietf-oauth-v2-1](https://datatracker.ietf.org/doc/draft-ietf-oauth-v2-1/) and [draft-ietf-oauth-client-id-metadata-document](https://datatracker.ietf.org/doc/draft-ietf-oauth-client-id-metadata-document/) | 2026-12-09 | A specification that changes: the revision before it, 2025-11-25, opened with a handshake and kept sessions. The RFCs were read as the specification cites them, not in full. Read the current revision again before building |
| For assistant access: 45 CFR [§160.103](https://www.law.cornell.edu/cfr/text/45/160.103), [§164.502](https://www.law.cornell.edu/cfr/text/45/164.502), [§164.514](https://www.law.cornell.edu/cfr/text/45/164.514) and [§164.312](https://www.law.cornell.edu/cfr/text/45/164.312) | 2026-12-09, in Cornell LII's copy | The copy links amendments to §160.103, §164.502 and §164.514 published on 2026-11-19 (91 FR 74962 to 74964), whose text was not read. No guidance from the Office for Civil Rights on AI assistants was found |
