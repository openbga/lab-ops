# Assistant access

A laboratory can let people connect an AI assistant to OpenBGA Lab Ops through the Model
Context Protocol (MCP). The assistant acts as the person who approved the connection.
The laboratory chooses which services may connect, which information they may read, and
which ticket actions a person can approve. Lab Ops calls no AI model.

## Set up the deployment

1. Apply the application migrations as part of the usual [deployment](../README.md).
   Set `PUBLIC_URL` explicitly to the public HTTPS origin, for example
   `https://lab.example`. Use the origin alone, with no path, query string or fragment.
   Lab Ops uses it as the OAuth issuer and appends `/mcp` for the resource and server
   address. Assistant access requires this setting even on a host that supplies a public
   address automatically for email links.
2. Serve the application at that origin and route the exact endpoints below from its root.
   Set `ALLOWED_HOSTS` for the hostname and configure `CSRF_TRUSTED_ORIGINS` for the
   deployment's browser forms where needed. With a TLS proxy, have it set
   `X-Forwarded-Proto: https` on secure requests and overwrite any value from the visitor.
   MCP and the token endpoint accept a supplied `Origin` only if it exactly matches the
   configured HTTPS origin. A client without an `Origin` header can also use those endpoints.
3. Use `DEBUG=false` in production. Configure each proxy, platform access log and
   monitoring service to omit query strings, headers and request or response bodies on
   the OAuth and MCP routes. OAuth uses browser URLs for authorization and the callback.
   Lab Ops logs the matched route and request ID. Edge and destination logging are separate.
   See [Operations](operations.md) for the deployment's other HTTPS and logging settings.

Assistant access starts off. The protocol and OAuth addresses return 404 while the switch is
off or the public HTTPS origin is missing or invalid. On a sealed demonstration the deployment
operator must also supply the exact allowed client IDs in `ASSISTANT_DEMO_CLIENTS`, separated
by commas. An empty list allows no assistant on that demonstration. Each allowed ID must still
qualify under the laboratory's policy.

## Choose who and what to allow

In **Setup → Assistant access**, open **Edit assistant access**. Select the directly assigned
staff roles that may connect, or allow portal accounts with a current portal grant. Both start
with nobody eligible, and an administrator needs a selected role to connect their own assistant.
Select any look-up groups and additional field classes the laboratory can share. To offer an
optional action, select **Tickets** under **Look-up groups** and the action under **Ticket
actions**. Review **Look-ups and actions** before allowing a client. Enable the switch when ready.
Saving settings or registrations requires identity confirmation and a reason. A recent
confirmation in the same sign-in can count. **Security settings** shows the switch and who
last changed it.

| Way to allow an assistant | What the administrator supplies |
| --- | --- |
| **Add assistant** | Display name, exact public client ID and at least one exact return address. A manual registration takes precedence over metadata for that ID, including when inactive. The ID is fixed after saving. |
| **Metadata hosts** | One exact public DNS name per line. The client ID must be an HTTPS URL with a document path on an approved host, on port 443, with no query or fragment. Approve only hosts the laboratory trusts to name clients and choose their return addresses. |

The server fetches metadata at both steps of the consent page. It checks that all resolved
addresses are public, uses TLS and requires a direct JSON response. The fetch follows no
redirects and is limited to 64 KiB and five seconds. The server checks the document's client ID,
display name and return addresses, and accepts public clients using the authorization-code flow.
Only a manual registration can permit patient disclosures.

Register and use the entire return address including its path, any fixed query and any port.
Use HTTPS with a DNS hostname. For a local app, HTTP works only with the exact address
`127.0.0.1` or `[::1]` and a fixed, explicitly registered port. Clients that choose a new
loopback port at each connection cannot use a fixed registration.

### Look-ups and fields

**See whose account this is** is available with every approved connection. It returns the
account holder's name, directly held staff roles or the portal organization, the laboratory name
and the available tools. The other groups start off.

| Look-up group | Records available to eligible accounts |
| --- | --- |
| Tickets | Staff can find tickets by number, status, category, team, assignee, organization, priority, service clock state or dates, and open one ticket. Portal accounts can find and open tickets in their portal scope and read the service menu. |
| Client organizations | Staff can find organizations by name or account code and open one with its sites. |
| Nonconformances and CAPAs | Staff can find and open nonconformances, CAPAs and their actions while the module is on. |
| Controlled documents | Staff can find and open in-effect documents with their versions and review dates, and list their own outstanding **To read** requests while the module is on. |
| Internal audits | Staff can find and open internal audits with findings while the module is on. |

The live tool list follows the connection's approval, audience, enabled groups and modules.
The look-up itself also checks the account's current authority for the requested record.
Restricted tickets are always excluded. An out-of-scope record and a missing record give the
same reply. Lists and related-record pages contain at most 50 rows and follow a stated order.
Returned records have links back to the application.

| Field class | What it can include |
| --- | --- |
| Record facts | Included with each approved look-up. Examples include record numbers, statuses, categories, teams, organization names, account codes and dates. |
| Text people wrote | Optional. It can include subjects, replies, staff notes, resolutions, form answers and text from quality records. |
| Links to external records | Optional. References in the laboratory's other systems. |
| Contact details | Optional. Names, phone numbers and email addresses where the look-up offers them. |

The additional classes start off. **Look-ups and actions** shows the fields each operation can
return under the current settings. Dates, free text, record references and links can identify a
patient even without a patient mark. Enable ordinary look-ups and fields only where the
laboratory knows they carry no patient information. Ordinary look-ups exclude patient-marked
answers and person-level keys, even in masked form. Files, audit browsing and general text search
are outside the tool catalog.

### Ticket actions

Each action starts off. The assistant must request it and the person must check the box
for that action under **Ticket actions (optional)** during approval. Connections approved before
ticket actions were offered stay read-only. Any additional action needs a new approval.

| Action and tool | Who can approve it | Effect on one ticket |
| --- | --- | --- |
| **Add an internal note** (`add_internal_note`) | Staff | Adds a staff-only note to a ticket the account can work, including a closed ticket. |
| **Take a ticket** (`take_ticket`) | Staff | Assigns a non-closed ticket to the account holder, even if someone else has it. They need active membership of the ticket's current team. |
| **Log a ticket** (`log_ticket`) | Staff | Opens a ticket for a client organization with a staff-only first note. Portal users may see the ticket and its subject according to their access. |
| **Reply to a ticket you raised** (`portal_reply`) | Client portal | Posts a reply on a ticket raised by that account. Requires current portal access. The ticket must be **With the laboratory** or **With a third party**. |
| **Raise a ticket from the service menu** (`portal_raise_ticket`) | Client portal | Submits an eligible service form with its answers to the laboratory. People with access to the ticket can read the first message. Requires current portal access. |

Use the portal on a ticket that is **Waiting for you** or **Resolved**. An ordinary reply there
returns the ticket to the laboratory. The assistant refuses a reply that would do this. On a
closed ticket, use **New follow-up ticket** in the portal when it is available.

Every call checks the live account, its approval, the laboratory's policy and current access.
Restricted tickets and emergency access are excluded. Ticket rules still run and can set
routing or priority. If routing would place a staff ticket outside the acting account's
scope, the action is refused and nothing is saved. A service form can still start the
normal approval or task workflow. Decisions stay with the people responsible for them.
Leave patient information out of ticket text and answers. Use the application to attach files,
open restricted or privacy tickets, send replies to clients as staff, assign others, change
status or sign a decision.

### Patient information

For one exact, manually registered client, an administrator may record an **Agreement statement**
that the laboratory has a written agreement covering disclosures to that service. The application
records the statement, its author and time. The laboratory determines applicability and agreement
coverage. Enable **Allow patient information** on that active registration and enable **Tickets**
in the laboratory policy. Each eligible staff member must separately opt in when confirming their
connection. A metadata-host approval or a portal connection cannot enable this disclosure.

At the time of the read, the staff account must still hold **Can view patient information** and
be able to open the unrestricted ticket through ordinary staff access. The tool can return a
single value from one exact ticket, addressed by a field key or an external system key.
Emergency access and searches by patient value or person-level key are excluded. Switching off
patient access or editing the agreement statement ends the affected patient-approved connections.
Removing the capability or letting it expire stops patient reads at the next request.

## Approve, end and recover connections

Start in the assistant with the server address shown in **Assistant access**. In the browser,
sign in with any required second factor. Check the assistant name, client ID and return host
before choosing **Approve connection**. A local return address is marked **Return to this
computer**. Approval includes the listed look-ups and their record facts. Optional classes,
patient access and each offered ticket action require separate choices. Leave the action boxes
clear for read-only access. Approval requires identity confirmation. **Decline** needs no
confirmation. If navigation pauses on **Return to the assistant**, use **Continue** there.

A connection binds one account, client, return address and deployment resource. Every MCP
request rechecks current policy and the existing approval. The account must be active, hold
an allowed role or current portal grant and have any required second factor. The request fails
if the password is marked as compromised. Policy can remove access immediately. A look-up,
field class or ticket action the person has never approved requires a new connection and approval.

| Limit | How it works |
| --- | --- |
| Maximum lifetime | Defaults to 30 days from approval. The administrator can set 1–90 days, and a later increase cannot extend the original approval. |
| Inactivity | Defaults to 7 days, configurable from 1–30. Starts at approval and moves with authenticated MCP requests admitted by the request limit. OAuth renewal alone does not reset it. |
| Calls per minute | Defaults to 60 per connection, including discovery. A request over the limit gets HTTP 429. |

The account menu's **Assistant connections** lists each approval, the ticket actions approved,
last use and end.
The owner can end a connection there. An administrator can end any live connection from
**All assistant connections**, with confirmation and a reason. Loss of account eligibility
blocks requests even if the list still shows a connection within its time limits. Sign-out
ends the browser session only. Use **End connection** to revoke the approval itself.

| What changed | How to recover or stop sharing |
| --- | --- |
| Consent page expired, a newer request replaced it or settings changed before approval | Start again in the assistant. The approval page lasts ten minutes. |
| Browser return took too long, or the connection expired or ended | Start a new approval in the assistant. |
| Turned off assistant access, removed the last applicable role from the Assistant access policy, or cleared portal access in the policy | The affected connections end. Restore the intended policy and have people approve new connections. |
| Removed a ticket action from the policy or cleared the Tickets group | Connections approved for the removed action end. Clearing Tickets clears the action selections and ends every connection approved for a ticket action. Re-enabling an action requires a new approval. |
| A manual client name or return address changed, the client was disabled, or the client ID changed | Update the exact registration and callback to match the client. A rename, deactivation or removal of the address a connection uses ends that connection. To replace an ID, deactivate the old registration and add the new one. Reconnect after the change. |
| Client metadata or its DNS changed | Metadata is checked during consent. Existing grants use the approved client details and the live host policy without fetching metadata again. Remove the approved host to end its metadata connections, or save an inactive manual registration for the exact ID to block only that client. Restore or replace the intended registration and reconnect before use. |
| The public HTTPS origin changed | Turn assistant access off before changing `PUBLIC_URL` to end all old approvals. Configure the new origin, router and proxy, then turn the switch back on and reconnect using the new server address. Changing the resource alone blocks old connections but does not end them. If the origin already changed, use the switch to end the old approvals before restoring either origin. |
| The assistant reaches its calls-per-minute limit | Wait for the limit to reset. A rate-limited response includes a 60-second retry interval. |

## Protocol and records

| Address | Purpose |
| --- | --- |
| `POST /mcp` | One UTF-8 JSON-RPC message. All MCP POSTs, including discovery, require OAuth authorization. Browser cookies are ignored. |
| `GET` or `HEAD /.well-known/oauth-protected-resource/mcp` | Resource, issuer and the `mcp:read` scope. An unauthorized MCP request receives a 401 challenge pointing here. |
| `GET` or `HEAD /.well-known/oauth-authorization-server` | Issuer, authorization and token endpoints, supported grants and scopes, and client metadata support. |
| `GET` or `POST /oauth/authorize` | Sign-in and browser consent. The decision returns to the exact verified callback with the issuer and, if supplied, state. |
| `POST /oauth/token` | Public-client authorization-code exchange with PKCE S256 and refresh. Both flows require the exact resource. |

Request `mcp:read` for look-ups. An authorization request that omits `scope` defaults to
`mcp:read`. To request an action, include its scope alongside `mcp:read`, separated by
spaces. The action scopes are `mcp:add_internal_note`, `mcp:take_ticket`,
`mcp:log_ticket`, `mcp:portal_reply` and `mcp:portal_raise_ticket`.
The token response lists the approved scopes. A token or renewal
request can omit `scope`. If supplied, the set must match the approval exactly.

The database stores credential digests. Authorization codes are single-use and expire after
five minutes. Access lasts at most 15 minutes and is bounded by the connection's remaining
life. A renewal rotates the refresh credential atomically. Reuse of a replaced credential
ends the connection, so clients need to coordinate renewals. A connection ended this way needs
a new approval. Lab Ops has no dynamic client registration, client-credentials grant or OAuth
revocation endpoint. End connections through the account or the administration page.

MCP uses Streamable HTTP over HTTPS. Clients advertise both `application/json` and
`text/event-stream` in `Accept` and receive JSON. With revision 2026-07-28, clients may
call `server/discover` or go straight to a tool. The server requires protocol and client
capability metadata. It compares the protocol version and method to their headers and
checks the tool name header on calls. Discovery and tool catalogs are private and have zero
cache lifetime. Clients using 2025-11-25, 2025-06-18 or 2025-03-26 can start with `initialize`
and receive legacy replies. A versionless legacy request defaults to 2025-03-26. Legacy
initialization notifications receive an empty HTTP 202. The endpoint is stateless and only
supports POST. Sessions, streams, MCP resources and prompts are unsupported. Verify that a
client supports this transport, OAuth discovery and one of these versions before allowing it.
[MCP 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28) ·
[Legacy initialization](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)

### Work on an existing ticket

Read the ticket with `get_ticket` (staff) or `portal_get_ticket` (portal) to get its
current `revision`. Supply that revision, the exact number and a fresh key for the intended
change. For example, a synthetic `add_internal_note` call takes these arguments.

```json
{
  "number": "REQ-000321",
  "expected_revision": 7,
  "idempotency_key": "synthetic-note-001",
  "body": "Confirm the demonstration courier schedule."
}
```

| Argument | Rule |
| --- | --- |
| `number` | Exact, case-sensitive ticket number, with `REQ-` and 6 to 16 digits. |
| `expected_revision` | The revision returned by the ticket look-up, a whole number from 1 to 2,147,483,647. |
| `idempotency_key` | 16 to 128 ASCII letters, digits, periods, underscores, hyphens or colons. Use a different key for each intended change on the connection. |
| `body` | Required for a note or reply, up to 10,000 characters with some non-whitespace text. The saved entry trims surrounding whitespace. Omit for `take_ticket`. |

If the ticket changed, read it again and review it before sending a new intended action
with a new key and revision.

### Log a ticket as staff

Identify the active organization and, if the ticket concerns one site, an eligible active
site. Use known IDs or, with separate **Client organizations** access, find the organization
with `search_clients` and open it with `get_client`. A connection approved for `log_ticket`
can receive each site's `site_id` from `get_client`. If it returns `sites_next_offset`, pass
that value as `sites_offset` to see more sites.

Use `ticket_categories` to find an offered category. It requires approval for `log_ticket`.
Set `limit` to request up to 50 rows. When the reply has a `next_offset`, pass that as
`offset` for the next page. The lookup shows the category key and name, whether it is a
complaint category, and its default team and priority. Copy the `category` and opaque
`category_terms` from the same result. If the category's terms changed, read the available
categories again and review the choice before submitting.

A synthetic call to `log_ticket` for a courier schedule inquiry could use these arguments.
Replace the IDs, category and terms with values from the current deployment.

```json
{
  "client_id": 42,
  "site_id": 8,
  "channel": "phone",
  "category": "courier-schedule",
  "category_terms": "123:0123456789abcdef0123456789abcdef",
  "subject": "Courier schedule inquiry",
  "body": "The demonstration site asked about the afternoon pickup window.",
  "idempotency_key": "synthetic-log-001"
}
```

Supply `client_id`, `category`, `category_terms`, `channel`, `subject`, `body` and
`idempotency_key`. The channel is one of `phone`, `email`, `fax`, `in_person`, `internal`
or `other`. The subject and note take up to 120 and 10,000 characters respectively.
Omit `site_id` for a ticket about the organization as a whole. Use the desk to log a ticket
that needs a staff form or a client-facing first message.

### Raise a ticket from the service menu

1. Call `portal_service_menu` and select an offered form that has a `service_key`. Approval
   for `portal_raise_ticket` enables those keys and the supporting `portal_get_service` lookup.
   Use the portal for **Something else** or a follow-up ticket.
2. Call `portal_get_service` with the `service_key`. Use the field keys, required settings,
   accepted choices and available site IDs from the reply. Supply an eligible `site_id`
   if `site_required` is true. Match catalog items to their question by `field_key`.
   If the reply has a next offset for fields, sites or catalog items, send that offset in
   the corresponding `fields_offset`, `sites_offset` or `items_offset` argument. Use pages
   from one `expected_definition`. Fetch them again if the token changes.
3. If the lookup returns `portal_required: true`, use the returned link to open the form
   in the portal. The action refuses a form with a required patient-marked answer.
   Leave optional patient-marked fields out of the call entirely. The lookup never
   returns those fields, even if the assistant has a separate patient information grant.
4. Call `portal_raise_ticket` with the service key, exact `expected_definition`,
   `answers` object and a fresh `idempotency_key`. Supply the site when required.
   The service provides defaults for omitted `subject` (up to 120 characters) and `body`
   (up to 10,000 characters). If the call says the form changed, read the service again and
   review the current fields before sending.

Use the values offered by the current definition. Instructions and field help require
permission for **Text people wrote**. A submission with a hidden, retired, unknown or
patient-marked field is refused even when its value is empty.

| Field kind | JSON answer |
| --- | --- |
| `short_text`, `long_text` | Text, up to 200 and 4,000 characters respectively. |
| `number` | Decimal string such as `"2.5"`, within the field's precision and range. Use plain decimal notation. |
| `date`, `datetime`, `time` | Strings in `YYYY-MM-DD`, `YYYY-MM-DDTHH:MM` or `HH:MM` format respectively. Times use the laboratory's time zone. |
| `choice`, `multiple_choice` | One exact offered string or an array of distinct offered strings respectively. |
| `yes_no`, `confirmation` | JSON `true` or `false`. A required confirmation needs `true`. |
| `items` | Object keyed by item ID strings. Each quantity is a whole JSON number from 1 through 9,999 within the item's limit. |

These synthetic `portal_raise_ticket` arguments show a pickup service with a number
field, one choice and a catalog item. Copy the actual token and use the current field
keys, choices and IDs from the lookup.

```json
{
  "service_key": "pickup",
  "expected_definition": "token-from-portal_get_service",
  "site_id": 8,
  "answers": {
    "count": "2",
    "delivery": "Today",
    "items": {"12": 3}
  },
  "idempotency_key": "synthetic-raise-001"
}
```

### Retry an action

The key format is the same for every action. A key names one intended change on one
connection.

Success returns only the ticket's `number`, the `revision` after the action, and its
`url` in the staff desk or portal. If the response goes missing, send the same tool and
arguments with the same key on the same connection. With current access to the ticket, the
retry returns the saved result from the first success and makes no second change or ticket,
even if the ticket has since advanced. Reusing a successful key with a different tool or
different arguments is refused.

Tool errors such as a stale revision or definition, a form answer that no longer fits or a reply
that would reopen the ticket return `isError: true` with guidance. A ticket outside current
access gives the same response as a missing ticket. An action outside the connection's current
grants is unavailable and returns JSON-RPC error `-32602`.

If the connection ended or a retry was refused after a deployment signing-key change,
check the application for the ticket and its entries before submitting a new action.

### Records and attribution

The same field declarations generate the administration catalog, tool schemas and authorized
responses. Lab Ops validates inputs and projected outputs against those schemas, including
related records. The structured reply and compatibility text use the same projection. Ticket
and patient reads record access under the connection's account. An allowed patient read also
records the same kind of change event as a browser reveal. A ticket action credits the
person who approved the connection. Staff see the approved name on the entry in the
ticket and its printable staff record, for example **Via assistant Example Helper**.
Portal readers see the attribution on first messages and replies visible to them. Each successful action,
its change event and its retry receipt commit together before the server sends the reply.

**Audit review workspace → Assistants** shows and exports append-only activity for connection
decisions, exchanges, renewals, endings and MCP calls within the reviewer's scope. Entries keep
the time, server request ID, event and outcome, and, where known, the account, assistant and
connection. For look-ups the record can include the fixed operation name, opened record or row
count, and disclosed classes. For ticket actions the activity includes the operation and, on
success, the ticket. The primary change event identifies the connection. Activity omits
arguments, credentials, raw retry keys, returned field values and payloads. Read the note
or reply on the ticket. **Who opened it** identifies ticket reads through an assistant.
The workspace's **People** tab counts patient information sent to assistants separately
from information shown in the browser. The laboratory and its host decide which
disclosures to permit, how they review activity, and how they protect retained records.
Ending a connection stops future calls.
The laboratory and its chosen service handle the information already sent.
[Safeguards reference](safeguards.md)
