# Inbound API

A connected system can open and follow nonconformances, attach typed references to tickets, and
read supply orders and pickups. Each connection belongs to one Lab Ops deployment.

The laboratory can also register [outbound webhooks](webhooks.md) for a connected system.
Webhooks use the connection's current ticket grants and a separate subscription. An inbound
token's scopes and expiry apply to API calls only.

[Set up a connection](#set-up-a-connection) · [Send requests](#send-requests) ·
[Retry a change](#retry-a-change) · [Review activity](#review-activity)

| Method and path | Token scope | Success | Operation |
| --- | --- | --- | --- |
| `GET /api/v1/capabilities/` | Any valid token | 200 | [Check the token](#check-the-token) |
| `POST /api/v1/nonconformances/` | `nc.open` | 201 | [Open a nonconformance](#open-a-nonconformance) |
| `GET /api/v1/nonconformances/{number}/` | `nc.read` | 200 | [Read a nonconformance](#read-a-nonconformance) |
| `POST /api/v1/nonconformances/{number}/references/` | `nc.link` | 201 | [Add a quality reference](#add-a-quality-reference) |
| `POST /api/v1/ticket-links/` | `links` | 200 | [Attach or refresh one ticket reference](#attach-or-refresh-one-ticket-reference) |
| `POST /api/v1/ticket-links/batch/` | `links` | 200 | [Attach or refresh a batch](#attach-or-refresh-a-batch) |
| `POST /api/v1/ticket-links/find/` | `links` | 200 | [Find tickets by reference](#find-tickets-by-reference) |
| `GET /api/v1/orders/{number}/` | `orders` | 200 | [Read an order or pickup by number](#read-an-order-or-pickup-by-number) |
| `POST /api/v1/orders/by-reference/` | `orders` | 200 | [Read an order or pickup by reference](#read-an-order-or-pickup-by-reference) |
| `GET /api/v1/orders/` | `orders` | 200 | [List changed orders and pickups](#list-changed-orders-and-pickups) |

## Set up a connection

1. Sign in as an administrator. With regional staff access on, you need an effective
   **Every region** grant to manage inbound connections. A connection can cover client sites
   across regions according to its own grants.
2. In **Setup**, open **External systems**. Register or select an active system of kind
   **OpenBGA product** or **Other**. Set its HTTPS base address if it will send links with
   addresses. Open **Inbound API**, select the system and choose **Connect system**. The
   connection starts with no tokens, ticket grants, snapshot keys or person-link approval.
3. For ticket links or orders, choose **Edit access policy**. Select the client organizations,
   specific sites within them and eligible ticket categories. A ticket must match all three
   current grants. Its client, site and category must be active, and the site must belong to
   that client. Tickets without a site, tickets in restricted categories and tickets in
   category groups are excluded. For orders, choose **Order and pickup categories** from the
   ticket categories already selected and opt in to individual **Order and pickup fields**
   from their forms. Save with a reason. This policy applies to every token on the connection.
4. Open **Issue token** over HTTPS. Choose one or more scopes, then an expiry in the future,
   at most 366 days away. The form uses the laboratory time zone. The successful authenticated,
   CSRF-protected administrator POST displays the full token once on a page that forbids
   caching. Copy the whole value into the caller's credential store. If you lose it, revoke it
   and issue a replacement. Lab Ops keeps the public token ID and a digest of its secret. Keep
   the bearer value out of URLs, logs, source control and audit notes.

A system can have two unexpired, unrevoked tokens at once. To replace a token, issue the new
one while the old one still works. Switch the caller to the replacement and check its
capabilities before revoking the old token. To end access or respond to a lost or exposed
token, find it by its public token ID in **Tokens**, select **Revoke token** and give a
reason. Revocation is permanent. Expiry, revocation or loss of system eligibility blocks
authentication. If you deactivate the system to suspend it and plan to reactivate it later,
revoke any token that should stay unusable after reactivation.

Lab Ops attributes calls and changes to the connection's system account. It has no role,
staff capability, portal access or interactive sign-in. A staff member following a link
returned by the API signs in separately and needs ordinary access to that record.

## Send requests

Use HTTPS and the exact versioned paths above, including the trailing slash. Send the
issued value verbatim in `Authorization: Bearer <issued-token>`. Lab Ops authenticates
this header alone and ignores browser cookies. Send credentials only to the Lab Ops
deployment that issued them.

Use `GET` without a body and pass only the query parameters specified for the operation,
each at most once. Use `POST` with `Content-Type: application/json` and a UTF-8 JSON object,
with no query string. If you specify a charset, use `utf-8`. JSON objects take only the
listed fields, with no duplicate names at any depth. Invalid UTF-8, NUL characters,
non-finite numbers and excessive nesting are refused. Unless a field says otherwise,
strings are trimmed and maximum lengths apply before trimming.

| Limit | Maximum |
| --- | --- |
| Requests | 60 per token per fixed UTC minute across workers, including requests later refused by the operation |
| JSON body | 65,536 bytes |
| Query string | 4,096 characters and 50 parameters |
| JSON nesting | 10 levels below the top-level object |
| Batch write | 50 entries |
| Ticket reference search page | 50 tickets |
| Changed order page | 25 by default, 1 to 50 when requested |
| Cursor | 512 characters |
| Idempotency key | 128 characters |

Lab Ops returns JSON with `Cache-Control: no-store` as part of the cache policy.
`X-Request-ID` identifies the call in the request log and, when retained, in activity.
Errors use a single code and omit submitted values. For example, a token without the
required scope receives the following response.

```http
HTTP/1.1 403 Forbidden
Content-Type: application/json

{"error":"forbidden"}
```

| HTTP status | Error code | When it applies |
| --- | --- | --- |
| 400 | `invalid_request` | Invalid input, including a missing or malformed required idempotency key, unsupported input fields, bad ticket-search cursor, duplicate quality reference or a new write to a closed record |
| 400 | `https_required` | The API received an insecure request |
| 400 | `invalid_cursor` | The order list could not validate a supplied cursor against this listing |
| 401 | `invalid_token` | Missing or invalid credentials, expired or revoked token, or unavailable system or machine identity. Includes `WWW-Authenticate: Bearer` |
| 403 | `forbidden` | The token lacks the required scope, or the connection may not send person links |
| 404 | `not_found` | Unknown route, missing or out-of-scope record or account, or nonconformance module off |
| 405 | `method_not_allowed` | Wrong method for a known route. Includes `Allow` |
| 409 | `conflict` | The connection already used the idempotency key for a different request |
| 409 | `ambiguous_reference` | More than one eligible order or pickup matches the reference |
| 413 | `too_large` | Request body or query exceeds the transport limit |
| 415 | `unsupported_media_type` | POST media type or charset differs from the JSON requirements |
| 429 | `rate_limited` | The token used its budget for the minute. Wait for the next UTC minute before retrying |
| 500 | `server_error` | The application could not complete the call |

All examples are synthetic. They show the headers needed to understand the exchange and
omit message framing and routine response headers. Use the same `Host` and
`Authorization` headers as in the first example for every subsequent example.

### Check the token

Any active token can check its granted scopes and expiry. The `modules` object contains
`nonconformance` only for a token with at least one `nc.*` scope. A value of `false`
means calls under `/api/v1/nonconformances/` return `404 not_found` before authentication,
body validation or replay, with no API activity, receipt lookup or domain change. Live
grants still apply to record access. A token with only `links` or `orders` receives
`"modules":{}`.

```http
GET /api/v1/capabilities/ HTTP/1.1
Host: lab.example.invalid
Authorization: Bearer <issued-token>
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "expires_at": "2027-01-28T17:00:00+00:00",
  "modules": {
    "nonconformance": true
  },
  "scopes": [
    "links",
    "nc.link",
    "nc.open",
    "nc.read",
    "orders"
  ]
}
```

## Retry a change

Send `Idempotency-Key` on `nc.open`, `nc.link`, single ticket-reference writes and batch
writes. Generate a fresh random opaque key for each intended change, for example a random
UUID. Use 1 to 128 ASCII letters, digits, underscores, periods, colons or hyphens. Keep
secrets, person data or keys, snapshot values and system or record identifiers out of
idempotency keys. The key can be retained in history.

For a retry, send the same key, method, path and exact body bytes. Changes in JSON spacing
or field order change the fingerprint. Successful mutations commit with the audit record
and a receipt containing the original minimal answer. The key is shared by all tokens
for the connection and receipts have no scheduled expiry. A replacement token with the
required scope can retry an earlier request. Current authorization is checked again before
Lab Ops returns the original status and answer. Ticket link retries must also pass current
person-link and snapshot-key rules. A replay creates
no second domain change and does not refresh a snapshot or its expiry. Reuse for a
different request returns `409 conflict`. A refusal creates no receipt.

The two POST lookup routes, `ticket-links/find/` and `orders/by-reference/`, are reads
and need no idempotency key.

## Typed references

The token fixes the source system. Lab Ops matches a reference by that system, the type,
the identifier scheme and the identifier. The scheme defaults to an empty string and
allows up to 40 characters. The identifier allows up to 200 characters. It is matched
exactly after trimming, with case and leading zeroes preserved. Control and invisible
characters are refused.

| Field | Rules |
| --- | --- |
| `record_type` | Non-person codes are `order`, `accession`, `requisition`, `sample`, `custody_form`, `report`, `invoice`, `shipment`, `project`, `lot`, `study` and `other`. See [person links](#person-links) for `patient`, `participant` and `donor`. |
| `display_label` | Optional, up to 120 characters. For a new non-person reference, it defaults to the identifier if it fits. Supply a label when a new identifier exceeds 120 characters. |
| `url` | Up to 500 characters. Required on a new nonconformance's origin and optional on supplemental quality and ticket links. Use lowercase `https://`, the host and effective port of the system's configured base address, and no embedded credentials. Lab Ops does not fetch these addresses. |

An existing shared reference keeps its saved label and address. Send only non-patient
information in fields, labels, URLs and free text. The narrowly scoped person-link
identifier is the only exception. Prefer a related order, sample or report for quality
records.

## Nonconformances

The optional nonconformance module must be on. To read or add a reference, the caller
must have opened the record or the record must currently carry a non-person reference
for that system. Staff removing a reference ends reference-based access, while the
original system keeps its access through the immutable origin.

Creation and its origin appear together in the record history under the system account.
When the system adds another reference, the history records why it was added and the
local link number. A replay does not add a second revision.

### Open a nonconformance

All top-level fields in the example are required. The title allows 160 characters,
description 4,000, area 80 and external raiser's name 120. `source` takes `complaint`,
`internal`, `audit`, `proficiency`, `equipment`, `external_assessment`, `improvement`
or `other`. `severity` takes `minor`, `major` or `critical`. Use a non-person typed
reference with a URL. The system account raises the record as Open, without an owner.
Staff see the external origin and the supplied raiser's name. A supervisor chooses an
owner. Distinct idempotency keys can open separate records for the same source reference.

```http
POST /api/v1/nonconformances/ HTTP/1.1
Content-Type: application/json
Idempotency-Key: 49dd3970-f957-4fa5-8951-2273b3eba259

{
  "title": "Print test failed",
  "description": "The test page was blank.",
  "source": "equipment",
  "severity": "minor",
  "area": "Receiving",
  "raised_by": "Alex Example",
  "reference": {
    "record_type": "report",
    "identifier": "PRINT-042",
    "url": "https://qm.example.invalid/reports/42"
  }
}
```

```http
HTTP/1.1 201 Created
Content-Type: application/json

{"number":"NC-000042","status":"open","url":"https://lab.example.invalid/quality/nonconformances/42/"}
```

### Read a nonconformance

Pass the public number in the path. The response is limited to the fields shown.
`capas` lists current CAPA links and is empty when there are none. The closing date is
an ISO date in the deployment time zone. `impact`, `effectiveness` and `closed_on` are
`null` until their corresponding result or date is recorded.

| Field | Codes |
| --- | --- |
| `status` | `open`, `investigating`, `corrective_action`, `verification`, `closed` |
| `impact` | `none` (no reported results affected), `affected`, `not_applicable` |
| `effectiveness` | `effective`, `not_effective`, `no_action_needed` |
| `capas[].status` | `open`, `investigating`, `plan_approval`, `implementing`, `effectiveness_check`, `closed` |

```http
GET /api/v1/nonconformances/NC-000042/ HTTP/1.1
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "number": "NC-000042",
  "status": "investigating",
  "url": "https://lab.example.invalid/quality/nonconformances/42/",
  "impact": null,
  "effectiveness": null,
  "closed_on": null,
  "capas": [
    {
      "number": "CAPA-000019",
      "status": "open"
    }
  ]
}
```

### Add a quality reference

Send the non-person reference as the top-level body. `record_type` and `identifier`
are required. Like the origin, the supplemental reference has the **Involved** role.
It appears with the nonconformance's references on linked CAPAs. The operation leaves
CAPA evidence, status and sign-offs untouched. A closed record or a reference already
attached under a different idempotency key returns `400 invalid_request`.

```http
POST /api/v1/nonconformances/NC-000042/references/ HTTP/1.1
Content-Type: application/json
Idempotency-Key: 8aff5779-5de7-479c-aeb7-51cb312de31d

{"record_type":"other","identifier":"ASSESS-042","display_label":"Print test assessment"}
```

```http
HTTP/1.1 201 Created
Content-Type: application/json

{"number":"NC-000042"}
```

## Ticket links

All three ticket-link operations require the `links` scope and current client, site and
category grants. Restricted tickets are absent from searches and return `404 not_found`
on writes. A new write can change links on a resolved ticket. Closed tickets are frozen.

### Attach or refresh one ticket reference

Send the ticket number as `ticket` (up to 20 characters), plus `record_type` and
`identifier`. Optional fields for a non-person link are `identifier_scheme`,
`display_label`, `url`, `role` and `snapshot`. A new attachment is staff-only and
defaults to `related`. The other `role` values are `primary`, `original` and
`replacement`. When the ticket already carries that exact active reference once,
a supplied role updates that attachment. Omit the role to keep it. If the ticket
has the same reference in multiple roles, the write is refused. The same operation
attaches references to orders and pickups using their ticket number and general ticket
grants. It requires `links`, independently of `orders`, and takes no account-code field.

```http
POST /api/v1/ticket-links/ HTTP/1.1
Content-Type: application/json
Idempotency-Key: 9c282272-ef5b-40ac-bc86-7fd124173d24

{
  "ticket": "REQ-000123",
  "record_type": "custody_form",
  "identifier": "CHAIN-042",
  "identifier_scheme": "chain",
  "role": "primary",
  "snapshot": {
    "phase": "received"
  }
}
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{"accepted":1}
```

### Attach or refresh a batch

Send 1 to 50 entries in `links`, each with the same schema as a single write. A batch
cannot repeat the same typed reference for the same ticket. Lab Ops applies the batch
as a unit. If any entry fails, the entire batch is refused.

```http
POST /api/v1/ticket-links/batch/ HTTP/1.1
Content-Type: application/json
Idempotency-Key: 207f78c0-de0f-4e3c-aa3e-fba6ea03b4cf

{
  "links": [
    {
      "ticket": "REQ-000123",
      "record_type": "sample",
      "identifier": "RECEIPT-001"
    },
    {
      "ticket": "REQ-000124",
      "record_type": "sample",
      "identifier": "RECEIPT-002"
    }
  ]
}
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{"accepted":2}
```

### Find tickets by reference

Send `record_type`, `identifier` and, if used on the original reference,
`identifier_scheme`. Lab Ops matches current, exact non-person references belonging to
the calling system. Each matching ticket number appears once on a page. An empty result
is `{"tickets":[],"next_cursor":null}`. To continue, repeat the same reference with
`"cursor":"<next_cursor>"` in the body. Treat the cursor as opaque. It is tied to the
system and exact reference. Pages follow internal ticket ID order and check current grants
each time.

```http
POST /api/v1/ticket-links/find/ HTTP/1.1
Content-Type: application/json

{"record_type":"custody_form","identifier":"CHAIN-042","identifier_scheme":"chain"}
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{"tickets":[{"number":"REQ-000123"}],"next_cursor":null}
```

### Person links

Only a connection with **Allow person links** can send `patient`, `participant` or
`donor` to a ticket. Its request may contain only `ticket`, `record_type` and
`identifier`. The identifier must be 8 to 200 characters after trimming so Lab Ops
can create a masked label under the usual person-link rules. Each ticket accepts
one active person link. A second write with a new key is refused, including a write
of the same identifier. The API never returns person links or their keys and refuses
them in every lookup and on quality records.

### Snapshots

An administrator can allow up to 20 distinct snapshot keys of 1 to 40 ASCII letters,
digits, hyphens or underscores. Each value is a nonempty string of up to 200 characters.
Send only approved non-patient context. A supplied `snapshot` replaces all saved
values for that attachment and starts a new expiry. Omit it to preserve the saved
values or send `{}` to delete them immediately. The lifetime is 1 to 30 days from
receipt, with 7 days as the starting setting. Changing it applies to new snapshots.

Snapshots are visible only on eligible staff tickets with active non-person attachments,
an eligible system and current grants. The Links panel filters values through the system's
current key list and hides expired snapshots immediately. The scheduled job
`remove_snapshots` deletes expired values. The reference and its history remain. Snapshot
values never appear in API answers, receipts or audit events.

## Supply orders and pickups

Use the `orders` scope and the client's exact, nonempty **Account code** (maximum 40
characters) from Lab Ops. Case and whitespace must match exactly. An unknown or
ungranted code returns `404 not_found`. In addition to the live ticket grants, the
ticket's category must be in **Order and pickup categories**.

Each returned record contains the ticket number and status, account code, site code and
name, last ticket update, and the authorized form answers and item lines. Status is
`open`, `waiting_client`, `waiting_third_party`, `resolved` or `closed`.
`updated_at` is a UTC timestamp. The API leaves out contacts, addresses, access or
delivery notes, internal notes, conversations and superseded answers.

The administrator must opt in to each stable form field, including an item list.
Lab Ops reads current captured values only when their active field definition still
matches. Either a captured or a current patient classification excludes the value.
Both the captured and current audience must allow clients to see the answer. An
explicitly allowed short-text `pickup/courier` field is the sole staff-audience
exception and is still excluded if either definition marks it as patient information.
Preset fields available for opt-in include the following.

| Preset | Fields |
| --- | --- |
| `supply-order` | `items`, `needed-by`, `shipped-on`, `tracking` |
| `pickup` | `ready-at`, `container-count`, `courier`, `picked-up-at` |

The `items` array contains each captured code and whole-number quantity from 1 to 9,999,
plus its catalog key when available. Older items without a code return `null` for
`code`. A missing catalog item yields a `null` catalog key. The `fields` object uses
form field keys. Dates are `YYYY-MM-DD`, times are `HH:MM`, and date-times preserve
the captured local wall time as `YYYY-MM-DD HH:MM`. Number answers are decimal strings
to preserve precision. Choices and text are strings, multiple choices are arrays of
strings, and yes/no and confirmation answers are booleans. Unanswered or ineligible
fields are omitted. With no eligible item lines or answers, the projection uses `[]` or `{}`.

### Read an order or pickup by number

Send the public ticket number in the path and the account code in the query.

```http
GET /api/v1/orders/REQ-000123/?account_code=EXAMPLE-01 HTTP/1.1
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "number": "REQ-000123",
  "status": "open",
  "account_code": "EXAMPLE-01",
  "site": {
    "code": "NORTH",
    "name": "North station"
  },
  "updated_at": "2026-12-01T14:30:00Z",
  "items": [
    {
      "catalog_key": "kits",
      "code": "BOTTLE-01",
      "quantity": 2
    }
  ],
  "fields": {
    "needed-by": "2026-12-04",
    "tracking": "SHIP-123"
  }
}
```

### Read an order or pickup by reference

Send `account_code`, `record_type` and `identifier`, with `identifier_scheme` when
used on the original reference. The current non-person attachment must match the
calling system and exactly one ticket in the requested account and order scope. No
match returns `404 not_found`. More than one eligible match returns `409 ambiguous_reference`.

```http
POST /api/v1/orders/by-reference/ HTTP/1.1
Content-Type: application/json

{
  "account_code": "EXAMPLE-01",
  "record_type": "custody_form",
  "identifier": "CHAIN-042",
  "identifier_scheme": "chain"
}
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "number": "REQ-000123",
  "status": "open",
  "account_code": "EXAMPLE-01",
  "site": {
    "code": "NORTH",
    "name": "North station"
  },
  "updated_at": "2026-12-01T14:30:00Z",
  "items": [
    {
      "catalog_key": "kits",
      "code": "BOTTLE-01",
      "quantity": 2
    }
  ],
  "fields": {
    "needed-by": "2026-12-04",
    "tracking": "SHIP-123"
  }
}
```

### List changed orders and pickups

Send `account_code` and inclusive `changed_since`. Use a timestamp
`YYYY-MM-DDTHH:MM:SS` with optional one to six fractional digits and a required
`Z` or numeric UTC offset. Percent-encode the plus sign in a positive offset as
`%2B`. The list orders records by last ticket update, with a stable tie-breaker.
For the next page, repeat the account code and timestamp with `cursor` set to
the URL-encoded `next_cursor`. Treat the cursor as opaque and keep paging until
it is `null`, even if an earlier page has fewer records than requested. An empty
final page has `"orders":[]`. The cursor is tied to the connection, account and
starting time.

The list shows current tickets and settings at each call. As tickets and grants
change, a ticket may appear again or leave the list. An update to grants, site or
catalog settings alone does not advance a ticket's timestamp. The list has no
intermediate events or removal notices.

```http
GET /api/v1/orders/?account_code=EXAMPLE-01&changed_since=2026-12-01T00%3A00%3A00Z&limit=10 HTTP/1.1
```

```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "orders": [
    {
      "number": "REQ-000123",
      "status": "open",
      "account_code": "EXAMPLE-01",
      "site": {
        "code": "NORTH",
        "name": "North station"
      },
      "updated_at": "2026-12-01T14:30:00Z",
      "items": [
        {
          "catalog_key": "kits",
          "code": "BOTTLE-01",
          "quantity": 2
        }
      ],
      "fields": {
        "needed-by": "2026-12-04",
        "tracking": "SHIP-123"
      }
    },
    {
      "number": "REQ-000124",
      "status": "resolved",
      "account_code": "EXAMPLE-01",
      "site": {
        "code": "NORTH",
        "name": "North station"
      },
      "updated_at": "2026-12-01T15:00:00Z",
      "items": [],
      "fields": {
        "ready-at": "2026-12-01 08:30",
        "container-count": "3",
        "courier": "ROUTE-7"
      }
    }
  ],
  "next_cursor": null
}
```

## Review activity

Staff with **Can review access and audit records** and a laboratory role can open
**Audit review → Inbound API**, filter by system, scope, outcome, client, ticket or
date, and export matching activity. The list shows 50 rows per page and exports up to
10,000 matching rows. The list records reads, changes, replays and
authenticated refusals handled by an operation. Invalid credentials, throttled calls
and calls blocked by the nonconformance switch have no inbound activity row.
A row includes the public token ID, operation, outcome, HTTP status, any recorded target
numbers and request ID. Token secrets, idempotency keys and submitted or returned
values stay out of this list and export.

Successful changes also appear in **Changes** with the system account, public token
ID, idempotency key and request ID. The receipt and associated domain changes commit
together. Token expiry and revocation preserve history. Readers must have current
access to every recorded target in an activity row, including when paging or
exporting. Nonconformance activity and its changes are hidden while the module is off
and reappear when it is enabled. Reviewers can record **Inbound API** under
**Lists examined** in a signed review.
