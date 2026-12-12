# Read-only assistant access

A laboratory can let people connect an AI assistant to OpenBGA Lab Ops through the Model
Context Protocol (MCP). The assistant reads as the person who approved the connection.
Lab Ops calls no AI model and exposes only the read operations described here. The laboratory
chooses which services may connect and which information it is appropriate to share with them.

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
Select any look-up groups and additional field classes the laboratory can share, and review the
resulting **Look-ups and fields** before allowing a client. Enable the switch when ready.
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
and the available look-ups. The other groups start off.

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

The additional classes start off. **Look-ups and fields** shows the fields each operation can
return under the current settings. Dates, free text, record references and links can identify a
patient even without a patient mark. Enable ordinary look-ups and fields only where the
laboratory knows they carry no patient information. Ordinary look-ups exclude patient-marked
answers and person-level keys, even in masked form. Files, audit browsing, general text search
and record changes are outside the tool catalog.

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
computer**. Approval includes the listed look-ups and their record facts. Optional classes and
patient access, when offered, each require a separate choice. Approval requires identity
confirmation. **Decline** needs no confirmation. If navigation pauses on **Return to the
assistant**, use **Continue** on that page.

A connection binds one account, client, return address and deployment resource. Every MCP
request rechecks current policy and the existing approval. The account must be active, hold
an allowed role or current portal grant and have any required second factor. The request fails
if the password is marked as compromised. Policy can remove access immediately. A look-up or
field class the person has never approved requires a new connection and approval.

| Limit | How it works |
| --- | --- |
| Maximum lifetime | Defaults to 30 days from approval. The administrator can set 1–90 days, and a later increase cannot extend the original approval. |
| Inactivity | Defaults to 7 days, configurable from 1–30. Starts at approval and moves with authenticated MCP requests admitted by the request limit. OAuth renewal alone does not reset it. |
| Calls per minute | Defaults to 60 per connection, including discovery. A request over the limit gets HTTP 429. |

The account menu's **Assistant connections** lists each approval, last use and end.
The owner can end a connection there. An administrator can end any live connection from
**All assistant connections**, with confirmation and a reason. Loss of account eligibility
blocks requests even if the list still shows a connection within its time limits. Sign-out
ends the browser session only. Use **End connection** to revoke the approval itself.

| What changed | How to recover or stop sharing |
| --- | --- |
| Consent page expired, a newer request replaced it or settings changed before approval | Start again in the assistant. The approval page lasts ten minutes. |
| Browser return took too long, or the connection expired or ended | Start a new approval in the assistant. |
| Turned off assistant access, removed the last applicable role from the Assistant access policy, or cleared portal access in the policy | The affected connections end. Restore the intended policy and have people approve new connections. |
| A manual client name or return address changed, the client was disabled, or the client ID changed | Update the exact registration and callback to match the client. A rename, deactivation or removal of the address a connection uses ends that connection. To replace an ID, deactivate the old registration and add the new one. Reconnect after the change. |
| Client metadata or its DNS changed | Metadata is checked during consent. Existing grants use the approved client details and the live host policy without fetching metadata again. Remove the approved host to end its metadata connections, or save an inactive manual registration for the exact ID to block only that client. Restore or replace the intended registration and reconnect before use. |
| The public HTTPS origin changed | Turn assistant access off before changing `PUBLIC_URL` to end all old approvals. Configure the new origin, router and proxy, then turn the switch back on and reconnect using the new server address. Changing the resource alone blocks old connections but does not end them. If the origin already changed, use the switch to end the old approvals before restoring either origin. |
| The assistant reaches its calls-per-minute limit | Wait for the limit to reset. A rate-limited response includes a 60-second retry interval. |

## Protocol and records

| Address | Purpose |
| --- | --- |
| `POST /mcp` | One UTF-8 JSON-RPC message. All MCP POSTs, including discovery, require OAuth authorization. Browser cookies are ignored. |
| `GET` or `HEAD /.well-known/oauth-protected-resource/mcp` | Resource, issuer and the `mcp:read` scope. An unauthorized MCP request receives a 401 challenge pointing here. |
| `GET` or `HEAD /.well-known/oauth-authorization-server` | Issuer, authorization and token endpoints, supported grants and client metadata support. |
| `GET` or `POST /oauth/authorize` | Sign-in and browser consent. The decision returns to the exact verified callback with the issuer and, if supplied, state. |
| `POST /oauth/token` | Public-client authorization-code exchange with PKCE S256 and refresh. Both flows require the exact resource. |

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

The same field declarations generate the administration catalog, tool schemas and authorized
responses. Lab Ops validates inputs and projected outputs against those schemas, including
related records. The structured reply and compatibility text use the same projection. Ticket
and patient reads record access under the connection's account. An allowed patient read also
records the same kind of change event as a browser reveal. Lab Ops commits the required
records before sending the reply.

**Audit review workspace → Assistants** shows and exports append-only activity for connection
decisions, exchanges, renewals, endings and MCP calls within the reviewer's scope. Entries keep
the time, server request ID, event and outcome, and, where known, the account, assistant and
connection. For look-ups the record can include the fixed operation name, opened record or row
count, and disclosed classes. Activity omits search arguments, credentials, returned values and
payloads. **Who opened it** identifies ticket reads through an assistant. The workspace's
**People** tab counts patient information sent to assistants separately from information shown
in the browser. The laboratory and its host decide which disclosures to permit, how they
review activity, and how they protect retained records. Ending a connection stops future reads.
The laboratory and its chosen service handle the information already sent.
[Safeguards reference](safeguards.md)
