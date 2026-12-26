# OpenBGA Lab Ops workflows

This guide follows a ticket from the first call to closure. The Help drawer on each staff and
portal page lists its fields, actions, permissions and messages. A demonstration installation
uses synthetic accounts and records.

## Signing in and accounts

Sign in with the account the laboratory provides. A superuser creates accounts in **Accounts &
roles**. Staff and client portal accounts are distinct. Either can enroll an authenticator app
or a key. Where the laboratory requires a second factor, the account sets it up at sign-in before
continuing. Password resets and sign-in codes depend on the deployment's email settings.
[Sign-in configuration](operations.md#sign-in-limits-behind-a-proxy)

### Set up and use a key

1. From the account menu, open **Two-factor authentication** and select **Add a key**. If the
   laboratory requires setup, use **Add a key** on **Set up a second sign-in factor**.
2. Enter a name you recognize. Check **Passwordless** if you also want to sign in with just
   the key and your device supports that option. Select **Add a key** and follow your browser's
   prompts. A passwordless key must be able to verify you, for example with a PIN or biometrics.
3. Save any new recovery codes somewhere private. If you were sent to setup after signing in,
   select **Continue** to return to the page you were opening.

A key works as a second factor after the password, an emailed code or staff single sign-on when
the local second-factor check is required. Select **Use a passkey or security key** at the check.
If you enrolled it for passwordless sign-in, you can instead select **Use a passkey** from
**Sign in**. Use an enrolled app or a recovery code if you cannot use your key at the second
step. If you cannot sign in with any of your methods, contact the laboratory.

Use **Manage keys** on **Two-factor authentication** to rename or remove a key. Removing your
last factor also removes your recovery codes. A superuser following the laboratory's account
recovery procedure can remove a lost factor in **Authenticators**. Removing a key there leaves
the account's separate recovery-code record. [Deployment requirements](operations.md#passkeys-and-security-keys)

### Confirm a sensitive action

Changes to access and security settings and the start of emergency access can ask you to
**Confirm it is you**. Enter your password if shown. If your account has a second factor,
use an available code or select **Use a passkey or security key**. With a key, complete the
prompt in the new tab, then return to the form within five minutes and leave any code field
blank. A recent confirmation in this session can count. Signing in does not count.

### Staff single sign-on

When a provider is configured, a staff member with a linked account can select **Staff single
sign-on** on **Sign in** and follow the provider's instructions. By default, OpenBGA Lab Ops
still asks for the account's local second factor when one is enrolled, or asks the person to
set up an authenticator app or key if their account requires one. If the deployment trusts
the provider's second factor, the provider sign-in satisfies that session's second-factor
requirement. Local confirmations for changing access, revealing information and signing still
follow their own rules. The same page offers local sign-in for staff and client portal users.

To link a person, a superuser opens the person's existing account in **Accounts & roles**, then
selects **Staff single sign-on**. Check the account name and issuer against the provider's record
for that person and this deployment. Enter the provider's exact **Subject**, give a **Reason**
without including the subject, and select **Link account**. Confirm it is you if asked. The
target must be an active staff account with a laboratory role. The provider supplies the subject
for the registered client, which may differ from the person's username and email address. Check
both systems before saving. Use another superuser for changes to your own link.

If a person leaves or the mapping needs to change, open the same page, give a reason and select
**Remove link**. This ends the person's OpenBGA Lab Ops sessions started through the provider
and blocks sign-in through the removed link. Their local sessions and account access continue
under the usual rules. Remove a link even if the provider is off or the target no longer has a
role. If the person needs a replacement link, review and add it separately. Review link changes
in account audit history and session outcomes in **Sign-in history** or **Audit review**.
[Deployment settings](operations.md#staff-single-sign-on)

## Roles and capabilities

Staff can work tickets within their scope. **Team access** limits ordinary staff visibility to
their teams. Administrators and supervisors can work across teams. Staff with **Can access
tickets across teams** can also open unrestricted tickets across teams. With **Region access**
on, all staff need the ticket’s region or membership at its performing laboratory. Supervisors can
work across restricted teams within that scope and review eligible complaints. A ticket
without a region requires access through its laboratory or an **Every region** grant. Client portal accounts belong to one organization. The separate
**Can view patient information** grant controls staff access to person-level links and marked
form answers. The **Can use emergency access** grant lets staff, in an emergency and for 60
minutes, reveal the marked answers and person-level key of one ticket when they lack that grant, or
read one restricted ticket within their team and location scope (journey 14). The
**Can review access and audit records** grant opens **Audit review**, under
Oversight in the sidebar: choose **Changes**, **Access records**, **Sign-ins** or **Workspace use**,
narrow it by person, organization, action, ticket number, days or **Outside the hours of** a
business calendar, and select **Export CSV** to keep what was reviewed. **People** counts each
account's sign-ins, failed sign-ins, tickets opened, files downloaded, patient information shown
and changes over a period, with how much fell outside business hours; select a count to open the
rows behind it. Ticket and organization activity follows the reviewer's current scope. **Reviews** keeps the signed record of each review (journey 13). Each page opened
there and each export is itself recorded. The same grant opens **Access review**: **Accounts** lists every
account with its roles and capabilities and who gave them, **Unused accounts** lists active
accounts with no sign-in for the laboratory's period, **Reviews** keeps the signed access
reviews (journey 13), and **Emergency access** lists each use of emergency access for its review
(journey 14). Where the controlled documents module is on, the grants **Can approve procedures**,
**Can approve policies**, **Can approve forms**, **Can approve external documents** and
**Can approve client instructions** name who approves versions of each type (journey 15). Where the internal audits module is on,
the grant **Can conduct internal audits** lets staff who are not supervisors write the audit
programme, plan audits and be named as auditors (journey 19); only supervisors approve the
programme.
[Full access table](product.md#roles-and-capabilities)

## Connect an assistant for ticket work

An administrator opens **Setup → Assistant access** and selects **Edit assistant access**.
Enable **Tickets** under **Look-up groups** and choose any actions the laboratory permits
under **Ticket actions**. Each starts off. Review **Look-ups and actions** after saving.

Start a new connection in the assistant and sign in. Review the assistant and its return
address. Under **Ticket actions (optional)**, select each requested action you want to
authorize and choose **Approve connection**. Leave the boxes clear for a read-only connection.
Check what you approved later under **Assistant connections**, or select **End connection**
to stop use of that approval.

Staff can allow the assistant to log a ticket for a client organization, add an internal note or
take a ticket as themselves. To log a ticket, check the organization, site and available category
in the assistant. The ticket follows the laboratory's routing rules and starts with a staff-only
note. Portal users with current access can allow a reply on a ticket they raised or use a service
form to raise a ticket. Check **Conversation** for the entry and the assistant's name. Reviewers
can check the outcome in **Audit review → Assistants**. See the [assistant guide](assistant-access.md)
for action requirements and how a client retries a call.

## Staff journeys

On the Dashboard, choose **My work** to see what needs your attention. If you supervise
the desk, start on **Desk oversight**. Select a team to see its members and a number to open
the tickets behind it. Use **Client accounts** to check the organizations you own. **Quality
work** groups decisions and deadlines. **Laboratory setup** and **Records review** show setup
and review work. Your role, assignments and grants determine the tabs you see.

In **My work**, select **Due** under **Dated work**, or open **Due** from the staff menu. Select
the overdue count to open just the overdue items. In **Due**, narrow the list with **Work type**
or select **Overdue only** under **Timing**, then open a record identifier to do the work.
Use **Views** to choose a team you lead or, if you supervise, **Oversight** or an active team.
Work still follows the permissions of its original module.

### 1. Log a ticket from a phone call

In **Tickets**, choose **New ticket**. To start with an organization filled in, use **New ticket
for this organization** from its record. Choose a category to see its guidance, proposed team and
priority. Choose a ticket form if one fits the call. Choosing **Organization**, or choosing
a **Site** or **Contact** when the organization is blank, refreshes **Ticket form**. Forms
that use a catalog offered to named organizations appear once you choose an organization
that qualifies for both the form and its catalogs. An eligible form that stays selected keeps
your answers. If the form becomes unavailable, choose another. A ticket without an organization
can use a form and catalogs offered to everyone. With locations configured, the team and
performing laboratory are assigned when you save.

Enter a subject and what the caller asked. Choose the caller's organization, site or contact if
known. The selected site's country comes first, then the organization's. If neither supplies
a country and the country field is shown, choose the country if known. Put an order or
sample number in **Reference given**. Staff intake defaults to an internal
note. Choose a reply if the client should see it. If a form asks for a required detail the caller
cannot give, select **Some required details are not known yet**. Choose **Log ticket** and give the
caller the ticket number. It will look like `REQ-000123`.

### 2. Find a ticket

Open **Tickets** and select a queue such as **My open**, **Unassigned in my teams** or **Waiting on
client**. Apply filters for status, assignee, organization, dates or service clock. Use
**Time worked** to find tickets with time or without it. Add the **Time worked (min)** column
to see or sort by the total. In **More filters**, choose **Tag** to keep tickets with that tag,
including tickets that still carry a retired tag. On a phone **Filter and sort** opens the list
controls. Where locations are configured, filter or group by region or performing laboratory. Use **Find** to
search by ticket number, organization, contact, subject or a linked record identifier. For an
exact patient, participant or donor key, use the separate patient-information search. The application audits that search.

On a wide screen the queues and counts appear beside the list. On a smaller screen choose
**Views**. Sort by **Service clock** to work through the overdue tickets first. Select a
ticket to show actions on several tickets.

To work through a queue without leaving the list, choose **Display** and turn on **Split
view**. Open a ticket number. **Previous** and **Next** follow the queue order. Close the
ticket or press Escape to return to its number. After a save the list refreshes and a
ticket that no longer meets the filters may leave the queue.

**Keyboard shortcuts** is another choice in **Display**. With focus outside the controls,
J and K move the highlight, O opens the ticket and X selects it. R, N and L start a reply,
note or contact log. Read the entry and use its usual button to save it.

### 3. Read and answer a ticket

Open the ticket number to see its details and conversation. Use **Reply** for a message the
client should read, **Note** for an internal entry, or **Log contact** for an exchange outside
the application. Select the matching outcome when logging a call. A reply is visible to clients
who can read the ticket. A notice on the composer tells you if it will reach nobody.

Attach files to a reply or note before posting. To correct a posted message, add a new entry.
A supervisor can withdraw a reply or attachment from client view with a reason. To update an
answer on a ticket form, use **Edit form details**. Give a reason when replacing or clearing a
value. A protected answer requires the patient-information grant. Use **More > Correct country**
to change the country and update the ticket's recorded region. Enter a reason. A country
correction leaves the work at its current team and laboratory. Check **Review placement**
on the ticket after a routing input changes.

Opening a ticket or its form details, downloading a file and revealing a protected answer are
each recorded with the person and the time, never what they saw; so is a client portal account
opening its own ticket. A supervisor reads these records, newest first, under **More**, **Who
opened it**, and the changes under **Audit history**.

#### Review a message from the ticket mailbox

When ticket email is active, supervisors with **Can view patient information** and access
to every region can open **Service desk → Held email**. Incoming messages from mailbox
polling that are eligible for a ticket or reply always arrive here first.

1. Select the message identifier and read **Reason held**. Opening the message records
   your access.
2. For a message held for sender verification, confirm the sender and message through a
   trusted contact method already in the client directory. Check the status of each retained
   file. A pending scan can finish later, and a quarantined file blocks release.
3. Open **Release held email**, select **I independently verified the sender and message**,
   give a **Reason** explaining how you verified it and submit **Release held email**. If
   release is unavailable or you cannot verify the message, select **Dismiss held email**
   and give a reason for that decision.

A release opens a ticket or adds the reply to its matched ticket if the original destination
is still eligible. Either decision removes the message from the queue and records who decided
and when. [Ticket email setup and recovery](operations.md#ticket-email).

#### Check an uploaded file

Read the status beside the file. An available file shows its usual download link if you have
access. **Awaiting scan** means the file is held until a scheduled check finishes.
**Scanned (clean)** means the scanner completed the check without a detection.
**Quarantined** shows why the file stays held. Ask the sender to follow your laboratory's
approved replacement procedure if you still need the document. **Not scanned** means scanning
is off and the file has no scan request. An authorized supervisor can withdraw a file even
while its contents are held.

#### Export one ticket

On a ticket you can open through ordinary staff access, select **More > Export ticket**.
Check the number and subject. Choose **Printable record** to read or print the record in
your browser, or **Download ZIP** for the record and permitted files. Extract the ZIP and
open `record.html`. Use the file list to match each included attachment to its generated
filename. The list also shows which originals are excluded because they are awaiting scan or
quarantined. A supervisor can export available withdrawn file contents and receives the scoped
audit history in either format.

If current patient-marked answers or the full key of an active person-level link are in
scope and you have **Can view patient information**, select **Include patient information**
before choosing the format. If the laboratory asks you to **Confirm it is you**, complete
the confirmation, then select the option and choose the format again.

The record includes internal notes. The conversation, filenames, files and other free text
can contain personal information even when you leave the option unchecked. Review the
scope of the request and check the record and files before sharing. The application does
not send the record to anyone else.

If a change made the export page stale, return to the ticket, review it and start the
export again.

#### Close a duplicate ticket

Open the ticket that should close. In **More**, select **Mark as duplicate**. Enter the full
**Ticket number to continue**, for example REQ-000123, and select **Review tickets**. Check
the numbers and subjects under **Closes** and **Continues**. Enter the **Reason** and select
**Close as duplicate**. If either ticket changed, copy your reason, cancel, reload the ticket
and review again.

You need ordinary staff permission to change both tickets. They must belong to the same
client organization and both be open for work. A ticket that already has duplicates cannot
itself be marked as a duplicate. Normal closure requirements still apply.

On the closed ticket, follow the number after **Work continues on** when you can read both
tickets. On the continuing ticket, **Duplicates** under **Ticket details** links to the
closed duplicates you can read. Open a linked ticket for the conversation and files stored
there.

#### Follow a ticket or alert a colleague

Select **Follow ticket** to receive email about client-visible replies, status changes and
assignment changes made by other people. Select **Unfollow ticket** to stop those updates.
You can follow or unfollow a closed ticket.

To alert a colleague about an internal note, choose **Note**, write the **Message**, and
select them in **Mention colleagues**. The picker shows staff who already have ordinary access
to the ticket. Select **Send**, or **Add note** on a closed ticket. The email directs the
colleague to sign in and open the ticket. It carries the ticket number and a short mention
notice, with the note itself available in the ticket.

#### Start a reply or note from a template

Choose **Reply** or **Note**, open **Insert template** above **Message**, and select a template
by name. The text is added after anything you have already written. Review and edit the
message and select **Send**, or **Add note** for a closed ticket. If you switch an internal
draft with text or files to **Reply**, cancel the prompt to keep the draft internal.

#### Sign a staff approval decision

Open the ticket from **To decide**. Under **Approval steps**, select **Sign approval decision**,
read the step instructions, and review **Form answers**. Patient-marked answers are withheld.
Choose the **Decision** and give a **Reason** if the decision is **Approved with changes** or
**Declined**. Use **Reply to client** if offered and you want to send a separate message.

Under **Your signature**, enter **Your username**, **Your password**, and **Authenticator code**
when shown. Select **Sign approval decision**. If the ticket changed, return to the ticket and
review the current request before trying again. If a pause is in effect, wait until it ends and
enter fresh credentials. After **Decision signed.**, expand **Step history** for the verified
signature. Staff with ordinary ticket access can also open **Record history** under **Form details**
and use **Printable history** or **Download CSV**.

#### Ask the client to approve a change

On a ticket that is open or waiting and has a client organization, open **More** and choose
**Request client approval**. Give the request an **Approval title** and use **What to approve**
to explain the change, for example sending work to another laboratory. The client can see
both fields when the step is ready. The request waits behind any earlier steps.

Check **Approval steps** for the current request. If the ticket shows **No eligible client
approver**, check the organization's portal access. If you received the client's decision
another way, choose **Record client decision** and enter their **Decision**, **Reason**,
**Received from** and **Received via**. The approval history keeps the outcome and evidence.
If **Amount unavailable** appears, correct the form answer or ask an administrator to check
which amount the client can see.

#### Record or correct time worked

On the ticket, select **Record time** in **Time worked**. Enter your minutes in **Duration**
and choose when the work was done in **Worked on**. Add a **Work note** if useful. You can
also open **Time worked (optional, staff only)** while writing a reply, note or logged contact,
then save both together. The time, including the work note, stays with staff. With either
method, use the performing laboratory's date.

To fix an entry, open **Time entries** and choose **Correct time**. Staff can correct their
own entries, and supervisors can correct anyone's on a ticket they can access. Change the
date, duration or note and give a reason. Enter 0 minutes to cancel an entry. Open
**Earlier versions** to see the original and any previous corrections. Each version stays with
the original worker. The latest version is the one that counts in the total.

### 4. Assign, take or move a ticket

Choose **Take it** to assign a ticket to yourself if you belong to its team. **Assign** lists
teams and their active members. Select the team alone to leave the ticket in its unassigned
queue, or select a person under that team who will be able to read the ticket. A supervisor or
current team lead can transfer work to another laboratory or override the original placement.
Choose the destination team and give a reason. The history keeps the old and new laboratory
when the work moves and the original rule revision when there is a placement exception.
The move can take the ticket out of your scope. The ticket list also supports assignment of
several selected tickets.

### 5. Change status, resolve, close or reopen

Use **Status** when responsibility for the next action changes. Waiting on client pauses the
resolution clock. Waiting on third party pauses it if the target is configured that way.
Resolve with an internal summary. If **Time required** appears on the ticket, record at least
one minute before resolving. Closing is final and is available only after resolution. You can
still record or correct time on a resolved or closed ticket.
Reopen a resolved ticket with a reason. A client reply also reopens one that was resolved or
waiting on the client. A closed ticket can have a new linked follow-up. If an administrator has
set a period on the Scheduled jobs page, resolved tickets close by themselves that many days
after they were resolved; complaints wait for their review.

### 6. Handle a complaint

A complaint category marks the ticket at intake. Staff can also mark a ticket as a complaint
with a reason. The assignee or a supervisor records the investigation decision and rationale,
findings, actions, corrective-action reference and communication of the outcome. Resolve the
immediate issue when appropriate. Before closure, a supervisor who never held the assignment or
recorded or revised the investigation decision must review the complaint. The **Complaints
awaiting review** queue helps supervisors find this work. With the nonconformance module on, open the corrective action
as a nonconformance from the complaint's record instead of typing a reference.

### 7. Record a nonconformance

Check the current step and the dates under the heading. The line below tells you the first
thing still needed to close the record. Use **Summary** to go straight to that section.

When the laboratory uses the nonconformance module, open **Nonconformances** and choose **New
nonconformance**, or choose **Open nonconformance** in a complaint's record. Describe what happened
and refer to orders, samples or reports by their numbers, never by patient. A supervisor chooses
the owner. The owner records containment, root cause and similar cases, the decision on results
already reported and whether the client was told. If you can manage notices, you can also enter a
**Client notice number** in **Record impact** with **Client told**. Verify who was told before
saving. The notice must have been posted and started by **Told on**. Add actions with a person
and a due date and move the record through its statuses. In Verification, record the effectiveness
check. Before it closes, record under CAPA whether it needs a corrective and preventive action: **Record CAPA
decision** with the reason none is needed or the number of a CAPA to link, or **Start a CAPA**
(journey 16). Another supervisor then selects **Close nonconformance**, reads **What you sign**,
writes the **Closing note**, enters **Your password** and selects **Sign and close**. The signed
closing stays on the record if a supervisor later reopens it with **Reopen nonconformance** and a
reason. **Corrective actions** lists open and overdue actions.

To keep evidence with the record, such as a photo, a printout or a temperature log, the owner or a
supervisor selects **Add files** under Files, chooses the files, says what they show in
**Description** and selects **Add files**. Cover any patient name or identifier on a file first:
every staff member can download it. A file cannot be changed or deleted. When one was added by
mistake, a supervisor selects **Withdraw** beside it and gives a reason; it stays listed as
withdrawn, and only supervisors can still download it. Each download is recorded: a supervisor
selects **Who downloaded its files** under Files to see who downloaded which file and when.

When deciding on results already reported, describe in **What was reviewed and the conclusion**
how they were reviewed and what you concluded. Then link each order, sample or report reviewed:
under Linked records select **Link a record**, choose the system and record type, type the
identifier as that system writes it, mark it **Reviewed, not affected** or **Reviewed, affected**
and select **Link record**. Link the record where the problem happened as **Involved**, and a
corrected or replacement report as **Corrected or replacement**. Never link a patient, participant
or donor: those types are not offered. When the same problem happened before, open the record
with the higher number, select **Link a nonconformance** under Related nonconformances, type the
other record's number and choose **This nonconformance is a recurrence of it**; choose **Related** for records
that are connected in another way. Both records list the link. A link added by mistake is removed
with **Remove** and a reason; the history keeps it.

With **Equipment** on, use **Link equipment** under **Linked equipment** to associate an item
from the register. The owner or a supervisor can add or remove a link while the nonconformance
is open. [Equipment register](#equipment-register)

### 8. Link an external record

From a ticket or organization, add a link, choose its source system and type, then enter the
source identifier. If clients should see a non-person link, select **Show to client** where
offered. Web addresses must use HTTPS on the configured system host. For a patient, participant
or donor link, staff with the explicit grant can enter the source key and a masked label.
Revealing it records an audit event and an access record. Open the source system separately to look up that person.
A nonconformance links records from its own page (Record a nonconformance, above). A link's page
lists the tickets you can read, the organizations and, while that module is on, the
nonconformances that carry it.

### 9. Look up a client or contact

Find the organization by name or account code. Its page brings together open tickets, contact
details, sites, portal access and links to other systems. Use **Timeline** to review recent
activity across the organization. Staff see only tickets within their scope. With region access
on, you can open the organization if its own address or an active site is in a region you hold,
or if you can read one of its tickets.

### 10. Maintain organizations, sites and portal access

Account managers and client services staff can create or update these records within their
scope. Record the country on organization and site addresses when known. From an organization
add a site or contact, or use **Set access** beside a portal account to choose its linked contact
and its organization-wide or site-specific scope. For access needed only for a while, set
**Last day of this access (optional)** to today or a later day; after that day ends, in the
laboratory's time zone, the account is treated as one without a grant until you set a later day
or clear it. The organization's **Sees** column shows the last day, or that the access ended.
Without an access grant, the account can read only tickets it raised in its current organization.

To let the account decide client approvals, use **Approve tickets for the whole organization**
with organization-wide access, or choose **Approval sites** within the sites the account can
read. Check **Approves for** on the organization's **Portal accounts** table. Approval ends
with the access grant. An approver usually needs someone else to decide a ticket they raised.
The organization setting **Allow portal approvers to decide tickets they raised** allows an
otherwise eligible approver to decide their own ticket.

For a bulk update, open **Spreadsheet import**. Download the corresponding CSV template. Load
organizations before their sites, contacts or external identifiers. Check the preview for creates,
updates, unchanged rows and errors. Confirm the file only when the changes match your intent.

#### Schedule and follow standing pickups

1. In **Client organizations**, open the client and find the site under **Sites**. Select
   **Standing pickups**. Staff can read schedules and history for sites in their scope.
   Administrators, account managers and client services staff can also manage schedules there.
2. Select **New standing pickup**. Choose the **Ticket category** and **Weekdays**. Enter the
   **First date** and, if the schedule ends on a known date, **Last date**. Set **Window start**
   and **Window end** in the chosen **Time zone**.
3. Enter a **Reason** and select **Create standing pickup**. For example, set up a Tuesday
   pickup of office correspondence from 2:00 to 3:00 pm in the site's time zone. Check that
   the schedule appears under **Schedules**.
4. After the job runs on a service date, open the ticket from **Pickup tickets** if it is
   within your ticket access. Check **Pickup window** and **Pickup outcome**. Select
   **Record pickup**, choose **Collected** or **Cancelled**, enter the reason and save.
   Use the same action to correct a decision. Choose **Pending** to leave the pickup unresolved
   while retaining earlier decisions.
5. To change or end the schedule, select **Stop standing pickup** and give a reason. For a
   change, create a replacement with the new details. Use the individual tickets to record
   outcomes for pickups that already have tickets.

A window shows **Missed** if it ends without a current collection or cancellation recorded
in time. **Pickup notices** shows the number of staff recipients the job recorded.
A recorded late outcome and the missed window can appear together. The pickup outcome and
the ticket's open or closed status are independent.

### 11. Save a view

Set the filters and sort on **Tickets**, then select **Save view**. Give it a name.
A supervisor can share a view with a team or all staff. Each reader sees only tickets their
account may open.

### Review monthly figures and export the ticket list

Open **Desk reports** under **Service desk** or from **Desk oversight**. Choose a **Month** and
select **Apply**. The page starts with the current month through today. Use **Download CSV**
on a report to download all its rows for that month. Supervisors and administrators see figures
within their ordinary ticket access and team leads see the teams they currently lead. Every
report excludes restricted tickets.

For service feedback, compare **Responses** with **Eligible resolutions** in
**Service ratings**. A rating counts in the month of resolution. A skipped question
counts only toward eligible resolutions. An administrator with unrestricted region access
can open **Service rating settings**, select **Ask for service ratings**, enter a reason
and select **Save settings**. This enables questions on future eligible resolutions.

To review sample problem and requisition information tickets, open **Problem reasons** in
**Desk reports**. Read the counts by client organization, site, category and reason.
On a staff client organization page, use its **Problem reasons** section and choose a
month for that organization. Both tables count tickets by when they opened and use the
details currently on the ticket. Tickets with no saved reason appear as **No reason recorded**.

To download ticket rows, open **Tickets**, choose the queue or saved view, and apply the
filters and order you need. Select **Export CSV**. The download covers every matching page
within your current ordinary ticket access. The application records each export.

### 12. Set up the desk

Administrators set up teams and ticket categories first. Category presets provide starting
points for different kinds of laboratories. Adjust routing, client labels and restrictions, then
load standard forms for the categories in use. Configure catalogs, form fields and which clients
may use each form. Set business calendars and service targets where a clock is needed. Register
external systems before using their identifiers in links or imports.

An administrator with unrestricted region access can open **Time worked settings** under **Setup**.
Choose **Off**, **All categories** or **Selected categories**, and give a reason. The
requirement starts off and applies at the next resolution of a matching ticket.

#### Choose which organizations can use a ticket form

Open **Ticket forms** under **Setup** and create a form or select **Edit form** on an existing
one. Under **Offered to**, select **Organization types** to include clients of any chosen type.
Use **Named organizations** to include specific clients. For example, select **Physician practice
or clinic** and name one referring laboratory to offer the form to all clinic clients and that
laboratory. Leave both lists empty to offer it to everyone. A staff ticket can use it without
an organization when its active catalogs are also offered to everyone.

To offer the form in the portal, tick **Clients may raise tickets with it in the portal**. The
category must allow clients to raise tickets. To feature it for eligible organizations on the
portal home, tick **Show it on the portal home's service menu**. When editing, enter a **Reason
for change** and select **Save changes**.

#### Offer different catalogs in one category

In **Ticket forms**, open **Catalogs** and choose **New catalog** or **Edit catalog**. Use
**Named organizations** to choose which organizations can order from the catalog. Leave the
list empty to offer it to everyone. To change a restricted list, you need access to every
organization already named. Add items with **Add item** on the catalog's page.

For example, make an Envelopes catalog for Cedar Office and a Labels catalog for Elm Office.
Create two forms in the same Office supplies category. On each form, choose **Add field**,
use **Items with quantities from a catalog** and select its catalog. The form's own
**Offered to** settings and all its active catalogs must allow the same organization.
Enable the forms in the portal if clients will raise orders there.

#### Record fulfilment of an order

Check **Order quantities** and **Approval steps** on the ticket. Under **Intake**, select
**Update fulfilment**. To record a delivery, choose **Supply items** and enter only the
amounts supplied this time. Leave other items blank. Give a **Reason** and select
**Update fulfilment**. To mark work **In progress** or **Cancelled**, leave all quantities
blank and choose the status.

For example, a clinic orders ten boxes and four rolls of labels. Enter six boxes and
four rolls. The order shows **Partly filled** and the clinic sees four boxes remaining.
You cannot supply another five. Supply four to bring the order to **Filled**.

To fix a recording mistake, choose **Correct supplied totals**. Enter the correct total
supplied to date on each affected line. Give a reason for the correction. For an older
order with only a status, check and enter every total, including zeros.

If **Review fulfilment** appears, compare the earlier supplies with the corrected order.
The same item on the same list keeps its total if its unit has not changed. Check any
removed items and any reduction below the amount supplied. Correct the order if the
request is wrong. Correct a supplied total only if it was recorded incorrectly.
If you supplied six boxes before the request dropped to five, leave the boxes blank.
The order keeps six supplied and shows zero remaining. Confirm your review and record
any other supplies. Use **Confirm supplied totals** if the totals are accurate and
you have no new supplies to enter.

Each applicable approval must cover the current item answers. An eligible approver or
supervisor can use **Ask again** on an earlier decision when the step allows it.
Supervisors can check prior quantities and reasons in the ticket's audit history.

#### Use and maintain ticket tags

Open a ticket and choose **Edit tags**. Select the **Tags** that apply, clear any that no longer
apply and enter a **Reason**. Select **Save changes**. Tickets can carry several tags.
To work from a tagged queue, filter by **Tag** and select **Save view**.

An administrator with unrestricted region access opens **Ticket tags** under **Setup**.
Choose **New ticket tag**, enter a **Name**, such as “Pickup coordination,” and select
**Create tag**. To rename a tag or retire it, open it from the list and give a **Reason**.
Retired tags stay in history and on tickets where they already apply. Staff can keep or
remove them there, and removing a retired tag prevents adding it back.

#### Record and maintain problem reasons

On a sample problem or requisition information ticket, find **Problem reason** in **Intake**
and select **Change problem reason**. Choose an active reason for that category or select
**No problem reason**. To replace or clear a saved choice, enter a **Correction reason**.
Select **Save changes**. If the ticket has a saved reason and you correct the category under
**Edit category and priority**, explain the correction. Saving the new category clears the
saved problem reason.

An administrator with unrestricted region access opens **Problem reasons** under **Setup**.
Select **New problem reason**, choose a **Ticket category**, and enter a **Name**, such as
“Account code missing” for a requisition information ticket. Select **Create problem reason**.
To rename or retire a reason, open it from the list and explain the change. Renames keep the
reason's identity in monthly counts. Retired reasons stay on tickets where staff recorded
them and are no longer offered as choices.

#### Set up reply templates

An administrator with unrestricted region access opens **Reply templates** under **Setup**.
Select **New reply template**, enter a **Name**, set **Use for** to **Reply** or **Internal note**,
and choose **All staff** or an active **Team**. In **Template text**, enter the wording staff
can start from, such as “We received your request {ticket_number} and will follow up here.”
Use **Preview template** to see the wording with example values before creating it.

Use `{client_name}` for the client organization's name and `{laboratory_name}` for the performing
laboratory's name. A template with a placeholder appears only when that value is available
on the ticket. A team template appears only for current members of that active team.

Open a template to review its wording and **History**. To change or retire it, give a
**Reason**. A retired template stays in the list and its history remains available.

#### Set up regions, laboratories and placement

In **Regions and laboratories**, add named regions and assign their countries. Add performing
laboratories, set their time zones and coverage, and put each team in one laboratory. Select a
laboratory's name to open its profile, then use **Edit laboratory** to change location or
routing settings.

Open **Placement rules** to choose a destination team for new tickets. Set the country or
region, the category or group, and a choice answer when those conditions apply. **Any**
covers the remaining values. Use **Try placement** to test an invented ticket. The first
matching rule with an active destination wins. A country rule is tried ahead of a region rule;
within the same place precedence, an exact category comes before a category group, then an
answer condition comes before a rule without one. Use **Import placement rules** to preview many rules
at once. Retire unused rules with a reason. Earlier tickets keep their placement history.

To limit ticket access by team, open **Teams** and add staff to the teams whose tickets they
handle. For staff who need unrestricted tickets across all teams, a superuser can give
**Can access tickets across teams** and set a last day on a direct grant. Under **Setup**,
open **Team access**, select **Edit team access**, choose **On**, and give a reason.
Confirm your identity if asked and select **Save changes**. Review memberships and grants
before enabling the setting, especially for staff who have no team.

To limit staff access by location, use **Region access** to give each person a named region or
**Every region**, or ensure they belong to a team where they work. A grant can have a last day. Check the list
of staff who still need access before switching on the policy with a reason. Review grants in
**Access review**. Create local business calendars and choose the intended laboratory and
region when setting service targets.

#### Require signatures on a staff approval step

On the ticket form, select **Add approval step** or open an existing step. Choose the staff
approvers and set **Require signature**. Save the step and use **Try approvals** with invented
answers to see when **Signature required** appears. The change applies to future tickets.

To change what signing asks for, open **Setup > Security settings > Electronic signatures** and
select **Edit**. Under **Require an independent signer for**, select **Ticket
approval decision** if the signer should be someone who neither raised the ticket nor contributed
answers. Give a reason and save. This policy applies to subsequent signing attempts.

#### Set up a client approval step

On a ticket form, use **Add approval step** and select **Client organization**. Write the
**Name** and **What to check** for the client. To ask only on some tickets, add conditions.
For example, a condition can ask for approval when a number is at least a threshold your
laboratory sets. To show the amount itself, choose a client-visible number in **Amount
field**. If later increases should trigger another request, enter a **Margin** in the same
units. A correction asks again only when the step still applies and the current amount
exceeds the last approved amount plus the margin. Use **Try approvals** with invented
answers to check the order and conditions.

#### Set up and check a ticket rule

Open **Ticket rules** and choose **New ticket rule**. In **Inspector**, select each
trigger, condition or action to edit it. Use **Grouped rows** to see all the fields.
For example, to route portal pickup requests and email team leads when a request arrives
or becomes urgent, give the rule a name and follow these steps.

1. Keep **Ticket raised**. Select **Add trigger** and choose **Priority changed**.
   Choose **Priority** under **Changed field** and **Urgent** under **Changes to**.
2. Under **Conditions**, require the client portal channel **AND** a pickup category.
   Both triggers use these conditions. Open **Test conditions** and check a portal request.
   Change the sample channel to phone and check that the same category no longer matches.
3. Select **Add action**, then **Set team** and choose the pickup team. Select
   **Add action** again, choose **Notify by role** and check **Team leads**. The rule
   emails eligible leads of the team that has the ticket after routing.
4. Select **Preview rule** and check who could open a restricted ticket after the move.
   Enter a reason and save.

Use **Try rules** with invented values to check the saved rules together. Try each trigger
separately. For the priority change, enter Normal as the previous value and Urgent as the
new one. Neither trial sends email. At intake, a placement rule that assigns a team
ends the pass before ordinary ticket rules can run.

For a longer list of combinations, open **Decision tables** and use **CSV column reference**
for the column names and allowed values. Choose **New decision table**, upload the file and
check the changes. If two rows overlap, narrow their inputs and upload again. Give the
reason and import the version. Choose this table as the action on a rule.

To check a decision, open the ticket's timeline for the rule name and revision. In **Ticket
rules**, open the rule to see its runs. For elapsed-time actions, check **Scheduled jobs**.
The public demonstration has no scheduler.

### 13. Review the activity records

Holders of the **Can review access and audit records** grant open **Audit review** and then
**Reviews**. **Where reviews stand** shows when the next review is due and from which day activity
is not reviewed yet. The first time, a reviewer selects **Set interval** and enters the laboratory's
interval in days with a reason; nothing is set until then.

Examine the period on **Changes**, **Access records**, **Sign-ins**, **People** and **Workspace
use**, setting **From** and **To**, and open a row's record where something needs a closer look.
Then select **Record a review**. The period starts at the day after the last day reviewed. Tick the
lists you went through, note any records examined outside the application, choose the outcome and
write the findings and the follow-up, referring to tickets and accounts by number or username and
never to a patient. Enter your password and select **Sign review**. The signed review cannot be
changed. To correct it, or to record what the follow-up came to, open it and choose **Add a note**.
Use **Export CSV** to keep a copy of the reviews with their checksums.

To review who holds access, open **Access review**. On **Accounts**, narrow by **Role**,
**Capability** or **Second factor** and read under each role and capability who gave it and when;
"Not in the change history" means no recorded change gave it, or a later recorded change took it
away and it came back by a path that records nothing, so find out how the account got it.
On **Unused accounts**, the first time, select **Set the period** and enter the laboratory's
number of days with a reason. Deactivate an account that is no longer needed with **Deactivate**
on its page in the account administration, giving a reason: the page lists what the account holds
first, and the account's page then keeps what it held when it was deactivated. Use account
administration to change accounts, roles and grants. Export either list with **Export CSV**
to keep it with the review.

To schedule recurring access reviews, open **Reviews** in **Access review** and select
**Staff review schedule** or **Portal review schedule**. You need access to every region.
Enter **First review due** if shown and set **Review every** to the laboratory's interval.
Give a **Reason** and select **Save schedule**. After a signed review of the full group, the
next date is counted from that signing day. Reviewing one organization leaves the portal date
as it stands. To stop scheduling the group, clear **Review every** and **First review due**
if shown, give a reason and save.

To record an access review, open **Reviews** in Access review and select **Record an access
review**. Choose **Staff accounts**, or **Client portal accounts** and an **Organization**, and
select **Show**. Every grant each active account holds now is listed: choose **Keep** or **Remove**
for each, write the findings and who removes what in **Follow-up**, enter your password and select
**Sign access review**. If an account or its grants changed meanwhile, the form is drawn again with
the changed grants marked **New or changed**; decide them and sign again. Signing removes nothing:
a superuser then removes each grant decided for removal, or deactivates the portal account, on the
account's page in the admin console. The review's page shows each removal as **Still held** or
**No longer held** as the accounts stand when it is opened.

### 14. Use emergency access and review it

Staff the laboratory has given **Can use emergency access**, and who cannot see patient
information, use it when a ticket's patient information is needed urgently and nobody who can see
it is available. On the ticket, the notice **Patient information hidden** offers **Use emergency
access**. Choose the reason under **Why you need it**, describe the emergency in **What the
emergency is** without names, identifiers or dates of birth, confirm it is you if the page asks,
and select **Start emergency access**. For the next 60 minutes a banner on the ticket says until
when you can select **Reveal** on a patient-marked answer or **Reveal key** on the person-level
link; each reveal is recorded. Nothing else opens: other tickets, **Find by patient key** and the
link pages stay closed. Where the deployment sends email, supervisors and reviewers are sent a
notice.

The same grant lets staff read a restricted ticket within their team and location scope when nobody
who can read it is available. Type the ticket's number in the search box and select **Find**.
The notice
**Restricted ticket** offers **Use emergency access**; the page it opens shows only the
ticket's number and team. Give the reason and describe the emergency as above, confirm it is you if
the page asks, and select **Open with emergency access**. For the next 60 minutes the ticket opens
read-only, with a banner saying until when: read its conversation, details, form details and links,
and download its files. Nothing on it can be changed, and it stays out of your lists and searches,
so open it again from **Find** by its number. Its patient information stays hidden unless you can
view patient information; on the ticket, **Use emergency access** starts a separate use for it. The
record of each time you open the ticket or download one of its files names the use.

Once the use has ended, a holder of **Can review access and audit records** other than the person
who used it opens **Access review**, then **Emergency access**, chooses **Waiting for review** in
**Status** and selects **Show**. Open the use and read who used it, the reason and explanation, and
what was revealed under it, or, for a use that opened a restricted ticket, what was opened under
it. Choose the **Outcome** and write **What you checked and found**, for
example whom you asked and whether the reason held, without patient information, then select
**Record review**. The review cannot be changed, and what follows a use found not appropriate is
the laboratory's to decide.

### 15. Control a document

Where the laboratory uses the controlled documents module, a supervisor opens **Controlled
documents** under Quality and selects **New document**. Enter the laboratory's own **Number**, such
as SOP-CHEM-012, the **Title**, the **Type** and the **Owner team**. Set **Performing laboratory**
to the laboratory where it applies or leave **Whole organization**, and select **Create document**.
Check the number and type before saving because both are permanent. On the document's page, select
**Upload a version**, choose the file, check the **Version** label, describe what changed in **Change summary**, answer
**Do people need to read this version?** and select **Upload version**. Keep **Yes, people need to
read it** unless the change does not change the work, such as a corrected spelling or layout; then
choose **No new reading needed** and say so in the change summary. The answer cannot be changed
later. The version is a draft. When scanning is enabled, it starts **Awaiting scan**. When it is
ready, select **Send for approval**. The
application sends no notice, so tell the approvers.

An approver holds the grant for the document's type. They find the version with **Show** set to
**In review**, open the document and select **Approve version**. Download the file from the form,
read it, check **What you sign**, which includes **Reading**, enter **Your password** and select **Sign approval**. Wait for a pending scan before signing. A held file also blocks scheduling, periodic review and reading acknowledgement. The approval
cannot be changed or taken back. A version that should not be used is withdrawn instead, with
**Withdraw version** and a reason; a supervisor can also withdraw a draft or an approved version
that has no effective date yet.

The supervisor then selects **Set effective date** and chooses the day, today or up to 366 days
ahead. From that day the version is in effect and the one before it is retired; until then staff
keep reading the old version. Every staff member reads the version in effect on the document's page
and downloads it there. To stop using a document, a supervisor opens **More**, selects **Retire
document**, chooses the day in **Retire from** and gives a reason, once no version is on its way.
Nothing is deleted, and the document's history keeps each step with who took it and when.

To publish a desk contact guide, choose **Instruction for clients** when creating the document.
A superuser gives **Can approve client instructions** to the staff account or group that will
approve it. Use content every signed-in account at an active client organization may see, such as
a guide to contacting the help desk at `desk@example.invalid`. Upload, send for approval and set
the effective date as above. When the date arrives, clients find the file under **Instructions**.
An administrator can select it under **Client instruction** in the settings of a ticket form
clients can use and save the form. Once the instruction is in effect, the form offers its current
download and **Browse instructions**.

To have a document reviewed periodically, a supervisor selects **Set review period** in the
document's **Periodic review** panel, enters **Review period, in months**, from 1 to 60, gives a
**Reason** and selects **Save review period**. The next review then falls due that many months after
the version took effect, or after its last review that found no change needed. Eligible approvers
see due and overdue reviews in **Due**. An approver of the type can also set **Show** to **Review
due** on Controlled documents
and selects **Apply** to list the documents whose review is overdue, falls due within 30 days or
found a revision needed. They open one and select **Review version** with the version's label,
download and read the file, choose **No change needed** or **Revision needed** under **What the
review found**, write a **Note** (required for a revision), enter **Your password** and select
**Sign review**. No change needed sets the next review one period after the day of the review.
Revision needed marks the document until a new version takes effect or a later review of the same
version finds no change needed; a supervisor uploads the revised version as a draft and takes it
through approval as above.

For the master list, anyone with a staff role opens **Controlled documents**, searches or filters
the list to the documents needed and selects **Export master list**. For one laboratory, open
**More filters**, select it under **Performing laboratory** and select **Apply** before exporting.
The CSV lists every document in that view by number, with its version in effect,
effective date, approver and approval day, review period, last and next review, retirement day
and performing laboratory.
An export holds at most 10,000 documents; narrow the filters if the view lists more.

To have people read a document, a supervisor selects **Assign for reading** in the **Reading** panel
of the document's page, chooses a **Team**, a **Role** or a **Person** and selects **Assign**. Whoever that adds
is asked to read the version in effect from that day, and each later version from the day it takes
effect; someone who joins the team, or is given the role on their account, later is asked too.
For a document with a named laboratory, choose a team at that laboratory or a person who belongs
to a team there. A role assignment reaches only role holders who belong to a team there.
A **Whole organization** document can be assigned across laboratories.
An administrator is asked for a document assigned to **Supervisor** only if also given Supervisor. A version uploaded with **No new reading
needed** asks only those who did not acknowledge the version before it. Tell the people assigned.
They can open their requests from **Due** or from **To read** in **Controlled documents**. The
document's page also shows a **To read** notice with a link. They download and read the file, check **What you sign**, enter **Your password** and
select **Sign acknowledgement**. The acknowledgement cannot be changed or taken back. A version not
acknowledged lapses when the next version takes effect or the document is retired, and stays listed
under **Lapsed**. Reading is never a condition for other work.

To follow up, a supervisor or an approver of the type selects a version in the **Reading** panel.
**Reading of version** lists everyone asked, those not yet acknowledged first with the day they were
asked from. Choose **Reader’s current laboratory** and select **Apply** for readers who belong to
a team there. **Export CSV** downloads the rows in view. To stop asking a team, a role or a person,
a supervisor selects **Remove** in the assignment's row, gives a **Reason** and selects **Remove
assignment**; what was asked and acknowledged stays on record.

### Record a change or planned deviation

As a supervisor or administrator, open **Change control** under **Quality** and select **New
change**. For example, propose a change to the support desk's callback schedule. Explain the
change, why it is needed and its impact. Choose the approver and effective date. Add affected
documents and any training topics, one topic per line. To record a temporary or limited
departure from the existing process, select **Planned deviation**, give its **Justification** and
enter an **End date**, a **Scope limit** or both.

Select **Save draft** when the plan is ready for review. From an eligible CAPA action, start
with **Open change record** to keep the source action linked. To change the proposal or name a
different approver before signing, open the record, select **Edit draft** and give a **Reason**.
The record keeps the earlier proposal.

The named approver opens the draft and selects **Approve change**. Check the proposal and the
changes shown for review. Give a **Reason**, enter **Your username**, **Your password** and, if
asked, **Authenticator code**, then select **Approve and sign**. If the signing policy requires
independence, name an eligible approver who did not create the change or make any draft revision.

Carry out the work in **Controlled documents** and **Training**. On or after the change's
effective date, open the approved record and select **Close change**. Check the effective version
shown for each affected document, choose a completed training session for each topic and enter a
**Completion note**. Select **Close change** to keep those exact versions and sessions with the
record. If evidence changed while the form was open, review the current evidence before saving.
Complete and verify any linked CAPA action in CAPA.

If a draft or approved change is abandoned, select **Withdraw change** and give a **Reason**.
Open **Record history** to see the proposal revisions, approval and any closure or withdrawal.

### Maintain a personnel record

Most staff open **Training** for their own history. As a supervisor or administrator, use
**Training**, then **People**, and select a name. The page shows training and lets you open
the person's competency assessments and task authorizations. Personnel details and their
history are available to the person, the named supervisor and administrators.

| To do this | On the person's page |
| --- | --- |
| Name the direct supervisor | As an administrator, select **Edit supervisor**, choose an active supervisor, enter a **Reason** and select **Save supervisor**. Clear the choice to remove the assignment. |
| Link a position description | As the named supervisor or an administrator, select **Edit position description**. Choose the **Document version**, give a **Reason** and select **Save position description**. Clear the choice to remove the link. The version must be approved, in effect and available to you. |
| Record a credential | As the named supervisor or an administrator, select **Add credential**. Enter the type, name, issuer and issue date. Enter the issuer's number and last valid day if available. Attach one evidence file if needed, then select **Add credential**. |
| Correct or withdraw a credential | Open the credential and select **Correct credential** or **Withdraw credential**. Give the reason and save. Find previous files under **Evidence history**. |

To check expiry dates, open **Due**, choose **Personnel credential** under **Work type** and
select **Apply**. Open the credential number to see its details. **Valid until** is its last
valid day. Open **Record history** from the credential or the person's record to review
earlier values and reasons.

### Assign, sign and review a staff declaration

With **Training records** on, open **Staff declarations** under **Quality**. As a named
supervisor or administrator, select **Assign declaration** and choose the **Staff members**.
Enter the **Title**, **Statement**, **First due date** and **Repeat interval**. For
example, ask dispatch staff to declare any interests in selecting a courier. Submitting creates
a separate assignment for each selected person.

To sign your own assignment, open it in **Staff declarations** or follow its number in
**Due**, then select **Sign declaration**. Read the statement and answer whether you have an
interest to disclose. Describe the interest if you answer **Yes**. If you have already signed
and the next due date has yet to arrive, give the reason for signing again. Confirm your
identity and sign. The next due date is calculated from the day you sign.

To review a disclosure, open the assignment and select **Review interest** for that response.
The current named supervisor or an administrator other than the signer gives a **Review note**.
An interest still awaiting review stays open even if the person signs again or a manager stops
the assignment.

To end the schedule or replace the wording or repeat interval, select **Stop assignment** and
give the reason. If needed, issue a new assignment. Open **Record history** on the original
assignment to read its changes and previous signatures.

### Find quality work by laboratory

On **Nonconformances**, **CAPAs**, **Proficiency testing**, **Internal audits** or **Controlled
documents**, choose **Performing laboratory** in the list filters and select **Apply**. Use **Whole organization**
for work that applies across laboratories or choose a named laboratory, including an inactive
one. Sort by **Performing laboratory** to bring those rows together. The filters on **Corrective
actions**, **CAPA actions** and **Audit findings** follow the record they belong to. In **Quality summary**
and **Audit summary**, use the laboratory counts to compare activity across the organization.

### 16. Work a CAPA

Where the nonconformance module is on, a CAPA answers one or more nonconformances, or prevents a
problem that has not happened yet. A supervisor opens **CAPAs**, selects **New CAPA**, gives the
**Title**, the **Problem statement** and what it is **Opened for**, and chooses the **Owner**. The
owner of an open nonconformance can instead select **Start a CAPA** on its page, which links the
two; a supervisor then chooses the CAPA's owner. For a complaint, link the nonconformance opened
from it. **Link a nonconformance** under Nonconformances adds each record the CAPA answers, closed
ones included; an open one is linked by its own owner or a supervisor, here or with **Record CAPA
decision** on its page.

The owner selects **Record investigation** and records the **Extent**, the **Risk** with its
reasoning, the **Root cause** and the **Method**, choosing the level and the method from the
laboratory's **CAPA lists**, which supervisors keep. Under Plan, **Add action** for each correction,
corrective action or preventive action, with a **Person**, a **Due date** and **What will show it is
done**. Under Effectiveness check, **Plan check** with **What will be checked** and the day it **Can
be done from**, then select **Send plan for approval**. The application sends no notice, so tell a
supervisor.

A supervisor selects **Approve plan**, reads **What you sign**, enters **Your password** and selects
**Sign approval**, or returns the plan with **Return plan for changes** and a reason. The approval
opens the actions and moves the CAPA to Implementing. Each person marks their action done with
**Mark done**, describing **What was done** and the record, result or check that shows it, with
its number; **CAPA actions** lists open and overdue actions. A later change to the plan, such as a
new action, a due date changed with **Change action**, a removed action or a changed planned check,
waits for a new approval, and the CAPA's page keeps every approved revision.

Before or after marking it done, and until it is verified, the action's person, the owner or a
supervisor adds what shows it was done under Evidence on the CAPA's page: **Add files** with one
**Description** for the files chosen, such as a scan of the signed training sheet, or **Link a
record** for a record in another system, such as a change request, by its **Identifier**. Do not
add a file or label that names a patient. A record linked by mistake is removed with **Remove** and
a reason; a file added by mistake is withdrawn by a supervisor with **Withdraw** and a reason.

A done action waits as Done, to verify. The owner or a supervisor who is neither its person nor
whoever marked it done selects **Verify**, compares what was done and the action's evidence, shown
on the form, with what will show it is done, and records **Verified** or **Not verified** with what is missing, which returns the action to Open
for its person. On a CAPA that reached Effectiveness check with actions done before verification
existed, Not verified also moves the CAPA back to Implementing and clears the result of its
check, which stays listed. **To verify**
in **Show** on **CAPA actions** lists the actions waiting.

When an action needs longer, its person, the owner or a supervisor selects **Ask for more time**,
gives the **New due date** and the **Reason**. A supervisor who did not ask and is not the action's
person selects **Decide** under More time and grants it, which moves the due date without a new
approval, or refuses it with a reason. Tell a supervisor about the request. Eligible supervisors
can find it in **Due** or choose **More time asked** in **Show** on **CAPA actions**.

When every action is verified or removed, the owner moves the CAPA to Effectiveness check with
**Change status** and, from the day the check can be done, selects **Record effectiveness** and
records **Effective** or **Not effective** with **What was checked**. Not effective returns the CAPA
to Implementing: change the plan, plan the next check on a later day with **Change planned check**
and send the plan for approval; once the new revision is approved and its actions are verified, the
CAPA moves to Effectiveness check again. Every check stays listed on the CAPA. Once a
check found it effective, a supervisor who is not the owner selects **Close CAPA**, reads **What
you sign**, writes the **Closing note**, enters **Your password** and selects **Sign and close**.
The nonconformances it answers close on their own pages. A supervisor can reopen a closed CAPA with
**Reopen CAPA** and a reason; its signed closing stays on the CAPA, and closing it again signs a new
one.

### 17. Watch for trends

Where the nonconformance module is on, a supervisor opens **Trends** under Quality, selects **Trend
rules** and then **New rule** for each pattern the laboratory watches for. They give the rule a
**Name**, such as Labelling errors, tick the **Sources counted** (none for every source), choose the
**Grouping** (**By area**, **By source**, **By area and source** or **All together**), and enter the
**Period in days** and the **Threshold**, for example 3 or more in 30 days by area. **Save rule**
counts the rule at once; after that the scheduled jobs count it at each run. The sources and the
grouping are fixed once saved: to count something else, write a new rule and **Retire** the old one
with a reason. **Change** adjusts the name, period or threshold, with a reason, and counts the rule
again.

For repeat complaints, set **Count** to complaints, choose **Categories** and group by client
organization or category. Choose tickets to watch all tickets in those categories instead.
Restricted tickets never count for any role. A ticket or complaint trend appears only while
enough eligible tickets in your scope meet the rule's threshold. Open **Quality work** or
**Trends** for decisions. If the records behind a trend have changed, review the list again
before deciding.

When a group's records not yet counted by the rule reach the threshold within the period,
the rule reaches a trend, such as TRD-000012. Other eligible supervisors who can open it
get an email notice with its number. **Trends** opens on the trends waiting for a decision. The supervisor opens one, reads
**What was reached** and the records counted, and decides whether a CAPA is needed:
**Start a CAPA**, with the title and problem statement offered from the trend, then **Link a
nonconformance** on the new CAPA for each record it answers; or **Link a CAPA or record no CAPA**,
choosing **Link an open CAPA** with its **CAPA number**, or **No CAPA is needed** with **Why no CAPA
is needed**. The decision is recorded once. Until it is, that rule and group reach no other trend;
the records already counted are never counted again by the same rule. Other staff read the rules
and the trends but do not record decisions.

### Review a service risk

1. With **Nonconformance and corrective action** on, a supervisor opens **Service risks** and
   selects **New service risk**. For example, one courier covers the Friday route. Assign
   someone to try a backup route, set the review date and select **Register risk**.
2. The owner opens **Due**, finds **Service risk review** and follows the risk number.
   Select **Record review** and describe how the trial went in **What changed**. If the
   trial has a preventive CAPA, select it by number or title.
3. Select **Set another review date**, enter **Next review date** and select **Record review**.
   Check that **Due** shows only the new date.
4. Once the laboratory has confirmed the backup, the owner or a supervisor can record another
   review. Describe the result, choose **Retire risk**, leave the next date empty and enter a
   **Retirement reason**. Select **Record review**. The risk leaves **Due** and both reviews
   remain under **Service risks**.

### Review a quality indicator

Supervisors and administrators with access to every region open **Quality indicators** under **Quality** while
**Nonconformance and corrective action** is on. Select **New indicator**, name it, and use
**Definition** to explain what the laboratory counts without including ticket details or
identifiable data. Choose the **Owner**, **First month** and **Review interval**. Choose a
**Measure**, then set the **Direction** and **Target**. For a problem-reason measure, select
the reason. For a manual measure, enter its unit. Select **Create indicator**.

Open an indicator from the list or follow an indicator review from **Due**. The indicator opens
on the latest completed period when available. Use **Previous period** and **Next period** to
move between periods. Read **Monthly values** to see each month's result. For a manual measure,
select **Record value** on a completed month and give the value and a note explaining its basis.
Use **Correct value** with a reason to amend a saved figure.

After a period ends, select **Record review**. Read the monthly values and check for missing manual
entries. Enter the **Action decided**, including a decision to take no action if that is what the
laboratory decides, then save. If later entries affect the decision, read the current values and use
**Correct review** with a reason. The earlier entry remains in history.

Use **Edit indicator** with a reason to update the name, definition or owner while it is active.
To stop tracking the measure, use **Retire indicator** and give the reason. The current month
becomes its last month.

### 18. Watch for a recurrence after a CAPA closes

Where the nonconformance module is on, a supervisor opens **CAPAs** under Quality, selects **CAPA
lists** and enters **Recurrence watch (days)**, from 1 to 730, for example 180, then selects **Save
lists**. Until a period is saved, a CAPA closed starts no watch. A watch covers the areas and
sources of the nonconformances linked to the CAPA when it closes, so link the records it answers
before closing; a CAPA opened for a trend should have the records the trend counted linked. **What
you sign** on the closing page lists the watch the closing will start, or says why none starts.

After the closing, each new nonconformance raised within the period with one of those areas and
sources, or corrected to one, is marked as a possible recurrence: the CAPA's **Recurrence watch**
panel lists it, the record shows a **Possible recurrence** panel, and the CAPA's owner gets an email
notice naming the two numbers. **Recurrences** under Quality opens on the marks waiting for a
decision; **Waiting on my CAPAs** in **Show** lists those of the CAPAs you own. The owner or a
supervisor selects **Record decision**, chooses **A recurrence** or **Not a recurrence** under **Is
it a recurrence?**, writes the **Note** and selects **Record decision**. The decision is recorded
once, on both records. If it is a recurrence, a supervisor reopens the CAPA to change its plan, which
ends its watch, or a CAPA is started from the new record. Other staff read the watches and the marks
but do not record decisions.

### 19. Plan, conduct and follow up an internal audit

Where the internal audits module is on, a supervisor first opens **Internal audits** under Quality,
selects **Audit findings**, then **Finding classes**, and lists the laboratory's classes, one per
line, in **Classes that need corrective action** and **Classes that need none**, then selects
**Save classes**.

To plan the period's audits, a supervisor or a holder of **Can conduct internal audits** selects
**Audit programmes**, then **Write a programme**, enters the **Title**, **Period from**, **Period
to** and **Methods, responsibilities and reporting**, and selects **Write programme**. On the
programme, **Add an item** adds each area or process: the **Area**, any **Processes** and
**Requirements and documents**, **Performing laboratory** and **Audits in the period** (4 in a
year of whole months gives one due each quarter). Set **What the frequency takes into account**
and the **Reason for
the frequency**, then **Add item**. A supervisor then selects **Approve programme**, reads **What you
sign**, enters **Your password** and selects **Approve programme**. Audits are planned only from
items an approval has included; a change made afterwards, such as an item added or removed with a
reason, marks the programme **Changed since approval** until a supervisor approves it again. The
**Coverage** panel shows each item's parts of the period as **Audited**, **In progress**,
**Overdue**, **Planned**, **Due** or **Not yet due**, with the open findings of its audits.

A supervisor or a holder of **Can conduct internal audits** selects **Plan an audit**, either on the
Internal audits list or beside an item in the programme's **Coverage** panel, which ticks the item
under **Programme items** and fills in its area, processes and requirements. Enter the
**Title**, **Areas audited** and **Audit criteria**, the processes and documents audited, and the
**Performing laboratory**. A plan started from a programme item offers its active laboratory.
Set **Planned from** and **Planned to**, and choose the **Team responsible**, the **Manager**, the **Lead
auditor** and any **Other auditors**; the manager cannot be one of the auditors. Select **Plan
audit**. On the audit's page, **Add questions** writes the checklist, one question per line, with
the clause they come from. Each auditor selects **Make statement**; one who belongs to the team
responsible says why they audit it all the same. The lead auditor selects **Start audit**.

While the audit is in progress, each auditor who has made their statement selects **Answer** beside
each question and chooses **Conforming**, **Finding**, **Observation** or **Not examined**, with a
**Note**. For each finding, select **Record finding**, describe **What was found**, choose the
**Class**, give the **Requirement** and the **Evidence**, and set **Response due** when the class
needs corrective action. A finding recorded in error is withdrawn with **Withdraw** and a reason.
To record what you examined, select **Add what was examined**, choose **Ticket**, **Nonconformance
or CAPA** or **Controlled document**, type its **Number** and, in **Note (optional)**, what you
looked at, then select **Add**; a controlled document is recorded with the version in effect that
day. For an order, sample or report in another system, select **Add a record in another system**,
choose the **System** and **Record type**, type the **Identifier** and select **Add record**. Never
list a patient, research participant or donor. A record listed by mistake is removed with **Remove**
and a reason. To keep copies of what you examined, select **Add files**, choose the **Files**, say
what they show in **Description** and select **Add files**; a file that should not have been added,
such as one that names a patient, is withdrawn by a supervisor with **Withdraw** and a reason.
When every auditor has made their statement and every question is answered, the lead auditor
selects **Sign report**, reads **What you sign**, writes the **Summary and conclusions**, enters
**Your password** and selects **Sign report**. The audit, its checklist, what was examined, its
files and its findings then no longer change, and the report lists what was examined and the files
with their checksums. The application sends no notice, so tell the manager.

The manager named on the audit selects **Acknowledge report**, reads it and signs with their
password. Under each finding, audit staff or the manager select **Raise a nonconformance** or **Link
a record** for one that exists, or a supervisor selects **Start a CAPA**; the record is then worked
on its own page (journeys 7 and 16). When the action is carried out and checked, an auditor named on
the audit or a supervisor, not the manager, selects **Close finding** and records **What was carried
out and how it was checked**. A finding whose class needs corrective action closes only with a
record linked, which need not be closed first. **Audit findings** with **Show** set to **Response
overdue** lists the findings past their response date. The audit closes when its report is
acknowledged and every finding is closed.

For a management review, any staff member selects **Audit summary** on the Internal audits list. It
counts, over the last twelve months, each programme's items by the state of their parts, the audits
started and the reports signed by month, the findings of those reports by class and by area, and
the open findings past their response date, which **Overdue findings** lists on Audit findings.

### Record and follow up an external assessment

With **Internal audits** on, open **External assessments** under Quality and select **New external
assessment**. Choose **Inspection** or **Accreditation visit** under **Type**. Enter the
**Assessing body** and **Visit date**. Choose the **Performing laboratory** or leave **Whole
organization** for a visit that spans laboratories. Select **Create assessment**. Supervisors,
administrators and staff with **Can conduct internal audits** can make these entries.

On the assessment, select **Add finding**. For a synthetic dispatch desk example, enter
`VIS-DEMO-03` in **Reference** and describe a missing backup contact on the handoff checklist in
**Finding**. Set the **Due date** from the assessor's instructions or your laboratory's own
arrangements. Name the **Owner** and use **Response plan** to record who will update the checklist
and how the desk will confirm the update. Enter a **Reason** and select **Add finding**. Keep
patient names and identifiers out of these entries.

The owner finds the open item under **My work** in **Due**. Supervisors can also use
**Oversight**. With **Nonconformance and corrective action** on, use **Raise nonconformance** to
start a linked quality record. A supervisor can also use **Start CAPA**. Open the linked record
to work it, or return from its **External findings** section.

When the response is done, authorized staff use **Complete finding**. Record the outcome in
**Completion note** and give a **Reason**. Use **Withdraw finding** with a reason if the finding
was recorded in error. Both actions keep the finding and its history. To correct a mistaken
link, use **Remove link** on the assessment and give a reason.

### Record a management review

1. With **Management reviews** on, open it under **Quality**. A supervisor or administrator with
   access to every region selects **New management review**.
2. Enter the meeting date in **Held on** and the first and last days covered in **Period start**
   and **Period end**. Enter the participants, minutes and decisions. Select **Create review**.
3. Read **Live counts** for the period covered. The figures are calculated each time you open the
   review and can change as source records change.
4. To assign a follow-up, open **Add action**. Enter the action, choose an active staff owner
   and set a due date on or after the meeting date. Select **Add action** to save.

An assignee opens the item under **My actions** or in **My work** in **Due** and selects
**Complete action** to record the outcome. The action shows its originating review number.
Reading the meeting details and history requires management access.

An eligible supervisor or administrator can correct the meeting and action details, correct a
completion outcome or withdraw an open action. Enter the reason for the change. Use
**Record history** on the review or action to read its attributed changes.

### Recurring checklists

1. Turn on **Checklists** in **Regions and laboratories** as an administrator. A supervisor or
   administrator with access to every region opens **Checklists** under **Quality**, selects
   **Checklist templates**, then selects **New template**.
2. Enter a title such as `Dispatch desk opening`. In **Items**, put `Confirm cover for the desk`
   and `Check the callback queue` on separate lines. Set **Frequency** and **First due date**.
   Choose a **Staff member** or **Team**, then select **Create template**.
3. When the scheduler creates the dated run, open it from **Checklists** or **Due**. Use
   **Record result** on each item. Explain a failed or inapplicable result in **Comment**.
   Use **Correct result** with a reason if an entry needs to change before signing.
4. When all items have a result, select **Sign run**, review the entries, and sign. If the
   laboratory requires an independent signer, another eligible staff member who entered none
   of the results signs.

On a current failed item, select **Open ticket** or **Raise nonconformance** when available.
Enter the follow-up details in the form and submit it. The run links to the record for readers
who can open it. You can record this follow-up before or after signing.

To change future work, retire the template with a reason and create a replacement. Staff can
finish runs already created. An eligible supervisor or administrator can use **Cancel run**
with a reason on an open run.

### Client onboarding checklists

1. With **Checklists** on, open an active client organization. Under **Onboarding**, select
   **Start checklist**. Account managers, client services staff and administrators who can
   open the organization can start a checklist.
2. Give it a **Title** such as `Set up dispatch`. Choose **Account setup** or **Account
   change** in **Purpose**. In **Steps**, enter one step per line, for example
   `Confirm the courier schedule`, `Review portal accounts` and
   `Confirm the agreement review`.
3. Choose **Assigned to** and a **Due date** for the steps, then select **Start checklist**.
   A manager can use **Change assignment** on a pending step to change its assignee or
   date. Enter the **Reason for change** and select **Save assignment**.
4. An assignee can open the checklist from the organization or find a pending **Onboarding
   step** in **Due**. Select **Record result** beside your step and choose **Done** or
   **Not applicable**. Explain an inapplicable step in **Comment** and select **Save result**.
   Use **Correct result** with a reason to revise a saved result while the checklist is open.
5. A manager selects **Finish checklist** once all steps have results. To stop an open
   checklist, select **Cancel checklist** and give a reason. Use **Record history** to see
   earlier assignments and results, who changed them and when.

If a client organization becomes inactive, staff can still work its existing checklists.
**Due** follows the step's current assignment and the reader's current access to the
organization.

### Equipment register

1. An administrator turns on **Equipment** in **Regions and laboratories**. In **Equipment** under
   **Quality**, a supervisor or administrator with access to every region selects **Register
   equipment**. Enter a **Tag** such as `DISP-01`, a **Name** such as `Dispatch scale` and an
   active **Custodian**. Add the identifying details and dates the laboratory has, then select
   **Register equipment**.
2. On current equipment, its custodian or a staff member who manages the register selects
   **Record event**. Choose the **Event type**, enter the **Event date** and give a **Note**, such as
   a service report reference. Enter the **Next due date** set by the laboratory, or leave it
   blank to clear the date for that type. Select **Record event**.
3. To fix an event entry, select **Correct event** and give the **Reason**. To change the current
   schedule directly, a staff member who manages the register selects **Edit equipment**, updates
   the date and gives the **Reason**. **Record history** keeps earlier values and who changed them.
4. To take the item out of current work, a staff member who manages the register selects
   **Retire equipment** and gives the **Reason**. On the register, choose **Retired** under **Show**
   to find the record again.

With **Nonconformance and corrective action** also on, open the nonconformance and select
**Link equipment** under **Linked equipment**. Enter the **Equipment tag or number** and give the
**Reason**, then select **Link equipment**. Find the nonconformance on the equipment page under
**Nonconformances**. Remove an incorrect link from the open nonconformance with a reason. The
nonconformance history keeps the link change.

### Suppliers and referral laboratories

1. An administrator turns on **Suppliers and agreements** in **Regions and laboratories**.
   A supervisor or administrator with access to every region opens **Suppliers** under
   **Quality** and selects **Register supplier**.
2. Enter a **Name** such as `Example Dispatch Partners`, choose its **Kind** and describe
   the **Service**. Enter the certificate number if recorded. Choose the laboratory's
   **Approval** and record the evaluation date and any notes before saving.
3. On the supplier's record, select **Add agreement**. Enter a **Title** such as
   `Courier service terms`, record its term dates, attach the file and save. Open the
   agreement to download the file or use **Edit agreement** with a reason to correct
   details or attach a replacement. Earlier file versions remain in **Files**.
4. Use **Edit supplier** with a reason to record a new evaluation or correct supplier
   details. **Record history** keeps the earlier values, who changed them and when.
5. Use **Retire supplier** with a reason to prevent adding any further agreements.
   Open the supplier's existing agreement and use **End agreement** with a reason
   when that agreement ends. The supplier and its previous agreements stay readable
   to eligible staff.

### Client agreements and their review

1. With **Suppliers and agreements** on, an account manager, client services staff member
   or administrator opens an active client they can read. Under **Agreements**, select
   **Add agreement**.
2. Enter a **Title** such as `Client contact agreement`, enter the term dates and attach a
   file. Choose an active **Reviewer** who can open the organization and enter the first
   **Review due on** date. Select **Add agreement**.
3. As the named reviewer, open the agreement from the organization or find **Agreement
   review** under **My work** in **Due**. Check the current file, select **Record review**
   and enter the review date, outcome and note. Enter **Next review due on** to schedule
   another review. Leave it blank to clear the date.
4. A client manager can use **Edit agreement** to change details, reassign the reviewer or
   replace the file with a reason. A manager uses **End agreement** with a reason to close
   the agreement. A review with **End recommended** keeps the agreement open until that
   action is taken.

Open **Reviews** to see earlier outcomes and the file associated with each review. **Record
history** keeps earlier values, who changed them and when. If the organization becomes inactive,
eligible staff can still work its existing agreements.

### Record a proficiency testing event

1. As a supervisor or administrator, open **Proficiency testing** under **Quality** and select
   **New proficiency event**. Enter the program, its external reference and due date. Assign two
   different people as analyst and director and choose the performing laboratory or leave
   **Whole organization**. Select **Create proficiency event**.
2. The assigned analyst opens the event from the register or **Due** and selects **Sign as analyst**.
   Check the event details and sign to confirm participation. The assigned director then selects
   **Sign as director**, checks the event and analyst's attestation, and signs to record that review.
3. After both signatures, a supervisor or administrator selects **Record evaluation**. Enter the
   score as supplied by the program, the outcome and the evaluation. For the first unacceptable
   outcome, choose a severity. Saving opens a linked nonconformance.

Use **Correct event** with a reason before evaluation if the event details change. Both signers
sign again and **Record history** keeps the earlier signatures. After evaluation, use
**Correct evaluation** with a reason. An existing linked nonconformance remains available from the
event and continues through its own workflow.

### Review a software change in Lab eVal

1. An administrator turns on **Lab eVal** in **Regions and laboratories**. A supervisor defines the
   risk scale and registers the system. Set the owner and describe the use being evaluated.
2. The owner or a supervisor enters the proposed version, configuration and plan. For each
   requirement, record its risk and how the laboratory will assess it. The plan approver
   reviews and signs the revision.
3. Record the tests, runs and evidence. Use **Coverage** to find missing tests or open
   failures. Keep a failed result and record what happened when it was checked again. Check each
   evidence file's scan status before approval or release signing.
4. Complete the readiness list and record how each exception was handled. Review the proposed
   decision together with any limits. The owner and quality signer each sign the decision.
5. Open the approved version to print the evidence and its current scan status or download the
   archive once every original is available. Record supplier
   changes as they occur. In **Review schedule**, choose **Owned by me** to find the reviews
   of your systems.

### Post and follow up a client notice

1. As an administrator or supervisor with access to every region, open **Client notices** and
   select **New client notice**.
2. Enter the **Title** and **Notice text**. For example, tell clients about a change to front
   desk hours. Keep patient information, results, reports and other sensitive details out of
   the notice.
3. Enter **Starts on** and, if the notice should stop showing after a day, **Ends on**.
   The dates use the deployment time zone. Select **Request acknowledgement** if you want
   each recipient to confirm they read the notice.
4. Choose the audience using one of **Client organizations**, **Sites** or **Organization types**.
   Select **Review notice**, read the wording and check the recipients, then select **Post
   notice**. Review again if the audience changed while you were reviewing.

Open the posted notice to see its recipients and acknowledgement status. For an eligible
recipient with an acknowledgement outstanding, select **New follow-up ticket** to open
internal work for the desk. The ticket follows normal desk access rules.

To take a notice out of the portal, select **Withdraw notice** and give a reason. The staff
record keeps the original notice, recipients and acknowledgements.

### Service disruptions and continuity exercises

With the Service disruptions module on, an active staff supervisor or administrator with
access to every region can use both registers.

1. Open **Service disruptions** under **Quality** and select **Log disruption**. Enter a title
   such as “Dispatch phone outage”, choose **Outage** or **Limited service** in **Service**,
   and enter **Started at** in the laboratory’s time zone.
2. Fill in **What was affected** and **Actions taken**. If service has already been restored,
   enter **Ended at**. It must be later than the start. Both times must be in the past or now.
3. If a client notice has been posted, select it in **Client notice (optional)**. You can also
   start with **Log disruption** on the staff notice to fill in that choice. Select **Log
   disruption** to save the record. Clients see the posted notice through the portal as usual.
4. When service is restored, open the record and select **Edit disruption**. Enter **Ended at**,
   update **Actions taken** as needed, and give a **Reason for change**. Select **Save changes**.
   To correct a restored record, use the same action. **Record history** keeps earlier entries.

For an exercise, open **Continuity exercises** from the disruption register and select
**Record exercise**. Fill in **Exercise date**, **Scenario** and **Lessons learned**. For
example, the scenario could be “Desk rota exercise”. Select **Record exercise** to save.
To revise an entry, open it, choose **Correct exercise**, give a **Reason for change** and
select **Save changes**.

## Client journeys

### 20. Sign in and see open tickets

Check **Waiting for you** and **New replies from the laboratory**. Opening the ticket
clears it from your new replies until the next laboratory reply. Other accounts keep their own
lists. Choose a service to raise a ticket or **Tickets** for the full list. Check the resolved
tickets for any closing dates, and your organization and laboratory details at the foot of
the page. If your access is ending, contact the laboratory before the day shown. Access depends on the organization and sites assigned to your
account. A restricted ticket appears only to the client account that raised it.

### 21. Raise a ticket

Select a service, such as **Request a pickup**, or use **New ticket** to see the forms
available to your organization. Choose **Something else** for another topic. Choose a site when
asked. Fill the required details, include an order or sample number in **Your reference** if
relevant and send. Keep the ticket number for follow-up. If the form is still available to your
organization, **Request again** on a previous ticket starts another with eligible answers copied.
Check them and enter any dates, times, confirmations or patient details again.

If you approved an assistant to raise tickets, choose an offered service, confirm the site when
required and check your answers in the assistant before sending. The first message appears under
**Conversation** with the assistant's name. Use the portal for **Something else**, a follow-up
ticket or a service that requires a patient-marked answer. Leave patient information out of an
assistant request.

### 22. Follow a ticket and reply

Open a ticket to see its status, the conversation and any form details, files or references
shared with you. For an order with items listed on the ticket, check **Fulfilment** under
**Details** for the current order status. **Order quantities** shows how many of each item
you requested, how many the laboratory supplied and how many are still due.
A file marked **Awaiting scan** or **Quarantined** is held and has no download
link. Send a reply to answer the laboratory. Replying to a resolved ticket or one
waiting for you returns it to the laboratory. To continue a closed ticket, select **New
follow-up ticket**. The new record links back to the closed one.

If the laboratory asks about service on a resolved ticket you raised, select **Satisfied**,
**Neutral**, **Dissatisfied** or **Skip**. Your choice saves immediately and leaves the
ticket resolved. To ask for more help, send a reply. This reopens the ticket and ends the
question for that resolution.

If you approved an assistant to reply, it can post on a ticket you raised that is **With
the laboratory** or **With a third party**. On **Waiting for you** or **Resolved**, send the
reply here in the portal so the ticket can return to the laboratory. Replies sent through
an assistant show its name in **Conversation**.

If your ticket shows **Closed as a duplicate**, follow the number after **Work continues on**
when it appears. On the continuing ticket, check **Duplicates** under **Details** for any
closed duplicates you can still read. Open a linked ticket to read the messages and files
shared there. A notice about a duplicate takes you to your closed ticket after sign-in.

If a ticket is for a standing pickup, **Pickup window** shows the service date, start and end
in the schedule's time zone. **Pickup outcome** shows where the pickup stands. A missed window
can appear alongside a collection or cancellation that the laboratory recorded after the window
ended. You can see the same pickup details after the ticket closes.

### 23. Decide a client approval

From the portal home, use **Review approval** or **Review approvals** under **Needs my
decision**. On **Tickets**, you can choose **Needs my decision** in **Approval**. Open a ticket and select **Review client approval**. Read what the laboratory
is asking you to approve and any amount shown. Choose **Approve** or **Decline**, enter
a **Reason** and select **Send decision**. Your reason is kept with the decision, outside
the conversation. If another approver decided or the request changed while you had it
open, return to the ticket and review what is current.

### 24. Find instructions from the laboratory

On the portal home, select **Instructions** when available. Search by number or title and
select the document number to download the available version in effect. If a ticket form offers a
**Client instruction**, select **Download** followed by its title, or **Browse instructions** to open the
library. A held instruction shows its scan status in place of the download link.

### 25. Read a notice from the laboratory

From the portal home, open a notice or select **All notices** for the full list. Open a title to
read it. If the laboratory asks you to confirm you read it, select **Acknowledge notice**.
The page shows when your account acknowledged it. An email about a new notice opens the
portal after you sign in.

## Time zones, languages and notifications

Anyone signed in can choose **Language** from the account menu. English is the default, and
Arabic and Urdu pages read right to left. Text not yet translated, and what people write, appears
as it is. Dates, times and numbers keep their usual formats.

Once the organization has added a second performing laboratory, staff can choose **Time zone**
from the account menu. Automatic uses the zone shared by their active teams' laboratories,
or the deployment time zone when those teams have different zones or the staff member has none.
Portal accounts use the deployment time zone. Enter dates and times in the zone named by the
form.

Ticket age, waits and automatic closing use the performing laboratory's calendar day when
there are several laboratories. Service targets count opening hours and holidays in the
business calendar's own time zone. A transfer applies the destination calendar to the time
left when a target applies there. Organization dates, including access grant last days and
quality reporting periods, use the deployment time zone. An administrator can synchronize the
deployment record with `setup_lab --sync-timezone`.

When email is configured, a notice identifies the ticket and directs the recipient to sign in.
Read the message and download files inside the application. Eligible portal approvers can
receive a notice when a decision is requested and reminders if the step has an interval.
Staff can change their own **Email notices** setting in the account menu. It includes updates
for tickets they follow and mentions in internal notes. The assignee and the team's leads also
get a notice when a ticket passes a service target. Eligible supervisors get a notice when a trend rule reaches a trend they can
open (journey 17), and a CAPA's owner, naming only the two numbers, when a new nonconformance may
be a recurrence of its problem (journey 18). The demonstration sends no email.

## Laboratory information

In **Setup > Regions and laboratories**, select a performing laboratory's name to see its
address, contact details, logo, certificates, security and privacy contacts, and director.
Administrators keep these records current from that profile and give a reason when changing a
contact or director. **Laboratory certificates** collects certificates from all laboratories
for administrators. The deployment retention statement is in **Record retention**.

The client portal home uses the original performing laboratory's name, address, phone, email and
logo. Administrators can edit that laboratory's security and privacy contacts from either its
profile or **Setup > Security settings**. Account security notices use its security contact.
For organization-wide controlled documents, the original laboratory's name and director are
shown for reference beside approvals. Documents for a named laboratory use its own director.

**Security settings** lists how the deployment protects sign-in, sessions and patient information,
and who sets each item. Administrators set idle and maximum session limits for staff and client
portal accounts there. Pages warn before signing out and offer Stay signed in. Each
person sees where their account is signed in, from the account menu, and signs out the sessions
they do not recognize; Sign-in history, also in the account menu, lists their own recent sign-ins,
sign-outs and failed attempts. A superuser ends a person's sessions from the admin console, with a reason,
and marks a password someone else may know as compromised, which ends its sessions and makes the
person choose a new one.
Administrators can publish announcements for staff, clients or the sign-in page. Anyone visiting
sign-in can read an announcement addressed there. The Help drawer describes these audiences and
the controls on each page. [Product scope and record keeping](product.md#record-keeping-and-laboratory-policy)

## Review record retention

**Record retention** shows the laboratory's retention statement and recent changes. Administrators
open it from **Setup**. The **Review periods** table lists tickets, files, quality records, privacy
records, and audit and access records. The review list follows your ordinary access to each record,
including module, region, team and capability rules. Privacy records still require the patient
information grant. Audit and access records require **Can review access and audit records**.

1. To set a period, an administrator with access to every region selects **Set review period**
   for the class. Enter a whole-number **Amount**, choose days, months or years in **Unit**, and
   give a **Reason**. To clear a period, save with **Amount** blank and a reason. The form shows
   the period's history. The new period applies to the whole class, including earlier records.
2. To review records, select a class such as **Tickets**. **Past period** lists unheld records whose
   period ended before today in the deployment time zone. To find one earlier, choose **All records**
   in **Show**. Narrow the results with **Record type**, or enter a full reference or ID such as
   `REQ-000012` in **Search**. The list shows the date each record's period starts from, such as
   a ticket's closing date. Records with no start date or no configured period have no end date.
3. To hold one record, select **Place hold** on its row, check the reference and give a **Reason**.
   Use **On hold** in **Show** to find active holds. To lift a hold, select **Release hold** for
   that record and give a reason. If you held the wrong record, release it and place a hold on
   the correct one. Keep patient information and other sensitive details out of reasons.

A held record's end date still appears in **On hold** and **All records** when it has a date.
Period endings and hold releases leave the records and their files in place. The actor, time
and reason stay in history. If someone else saves a change first, reopen the form and review
the current period or hold before trying again.

For an email attachment, you also need access to review the mailbox. If the message has
already left the queue, its original attachment stays on the list only while it has a
retention hold. You can see the file reference and receipt date and release that hold.
The message stays closed.
