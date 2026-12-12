# Outbound webhooks

A laboratory can send ticket and quality status events to a receiver it approves for a
connected external system. Each message carries an event name, a Lab Ops record number
and, for a quality event, the new status code. There is no record text, link, attachment,
contact, client detail or patient information in the message.

[Set up a receiver](#set-up-a-receiver) · [Events and payloads](#events-and-payloads) ·
[Verify and process deliveries](#verify-and-process-deliveries) · [Delivery and retries](#delivery-and-retries)

## Set up a receiver

1. Apply the database migrations and deploy the same release to the web and scheduled jobs
   services. Configure a [scheduled run](operations.md#scheduled-jobs) every few minutes.
2. Connect an active **OpenBGA product** or **Other** external system in **Setup → External
   systems → Inbound API**. Use **Edit access policy** to grant the organizations, sites and
   ticket categories the system needs. A webhook can operate without an inbound API token.
3. Set `WEBHOOK_DESTINATIONS` to a JSON object in both services. Each key names a receiver
   and uses 1 to 40 letters, digits, hyphens or underscores. Its `system` is the external
   system's key and its `url` is the exact endpoint to receive the POST. Give each system and
   endpoint pair one receiver name. This example uses a synthetic system with key `partner`.

   ```json
   {"dispatch":{"system":"partner","url":"https://partner.example/updates"}}
   ```

4. For each receiver, generate 32 random bytes and encode them using standard base64. Add the
   `whsec_` prefix and store the result with the receiver. Set `WEBHOOK_SIGNING_KEYS` in the
   scheduler's secret settings to a JSON object whose keys match `WEBHOOK_DESTINATIONS` and
   whose values are those prefixed secrets. Keep signing keys out of the web service, source
   files and logs.
5. Sign in as an administrator with **Every region** if regional staff access is on. Open the
   connected system's **Outbound webhooks** page. Select **Register webhook** for the receiver,
   choose the events, and give a reason. The subscription applies to future events from the
   time it is saved.

The URL is supplied by the deploying laboratory. Use `https://` with a fully qualified,
lowercase DNS name on the default port 443. Leave the port out of the URL. A path can contain
letters, digits, slashes, hyphens, underscores, dots and tildes, with no `.` or `..` segments.
Keep credentials and other secrets out of the URL, including the path. The URL accepts no
query string or fragment. The receiver can use private DNS and needs a valid TLS certificate.
Lab Ops posts to the exact configured URL without following redirects. Malformed destination
configuration makes the receivers unavailable.

## Events and payloads

| Type | When it is recorded | Fields in `data` |
| --- | --- | --- |
| `ticket.opened` | A ticket is opened and its initial placement is saved | `number` |
| `ticket.status_changed` | An existing ticket changes to a status other than Closed | `number` |
| `ticket.closed` | A ticket enters Closed, including automatic and duplicate closure | `number` |
| `nonconformance.status_changed` | An existing nonconformance changes status | `number`, `status` |
| `capa.status_changed` | An existing CAPA changes status | `number`, `status` |

Closing a ticket produces one event type, `ticket.closed`, with the closed ticket's own
number. This is the payload when `REQ-000321` closes.

```json
{"type":"ticket.closed","data":{"number":"REQ-000321"}}
```

Quality events carry the status saved with that change. This is the payload when CAPA
`CAPA-000321` closes.

```json
{"type":"capa.status_changed","data":{"number":"CAPA-000321","status":"closed"}}
```

| Quality record | Number format example | Status codes |
| --- | --- | --- |
| Nonconformance | `NC-000321` | `open`, `investigating`, `corrective_action`, `verification`, `closed` |
| CAPA | `CAPA-000321` | `open`, `investigating`, `plan_approval`, `implementing`, `effectiveness_check`, `closed` |

At the time of the change and again before delivery, the connection must be available and the
record must meet these rules.

| Record | Scope |
| --- | --- |
| Ticket | Its client organization, site and category match the connection's grants. All three are active and the site belongs to the organization. The category must be an unrestricted category within a group. Tickets without a site are excluded. |
| Nonconformance | The nonconformance module is on and the system opened the record. |
| CAPA | The nonconformance module is on and the CAPA currently links to at least one nonconformance the system opened. |

Adding a supplementary reference from a system does not grant that system any access to
quality events. Changing access or adding a subscription does not queue earlier events.

## Verify and process deliveries

Lab Ops sends `POST` requests with `Content-Type: application/json` and signs them with
HMAC-SHA256 under Standard Webhooks version 1. The signature covers the original request
body bytes, prefixed with the `Webhook-Id`, a dot, the `Webhook-Timestamp` and a dot.
Use the standard base64-decoded secret bytes after removing the `whsec_` prefix.
[Standard Webhooks specification](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md)

| Header | Value |
| --- | --- |
| `Webhook-Id` | A UUID identifying this event for this receiver. It stays the same on retries. |
| `Webhook-Timestamp` | Unix time in seconds. It is set for each delivery attempt. |
| `Webhook-Signature` | `v1,` followed by the standard base64-encoded HMAC-SHA256 digest. |

Verify the signature against the raw body and check the timestamp before processing the event.
Use `Webhook-Id` to handle repeats. A receiver may accept a delivery before Lab Ops can record
that outcome. If Lab Ops retries, the body and event ID are the same and the timestamp and
signature are generated again. Deliveries can arrive out of order, for example if an earlier
event had to wait for a retry. Treat a quality status as the status recorded at that change.

## Delivery and retries

The scheduler delivers queued events after their record changes commit. Lab Ops treats any
HTTP 2xx response as acceptance. An attempt allows up to five seconds for the receiver. A
connection error, missing or invalid signing key, or response outside 2xx leads to a retry.
Retries become due 5, 15, 30, 60, 120, 240 and 480 minutes after successive failures. They run
on or after those times, when the scheduler reaches them. The eighth failure is final.

Look in **Recent deliveries** on **Outbound webhooks** for this system, and in **Scheduled
jobs → Send webhooks** for the most recent job result. The application keeps generic
failure reasons and does not store the receiver's response body.

Choose **Stop webhook** to end a subscription. The scheduler marks a pending event **Not sent**
if the subscription has changed or stopped, the receiver is missing or its URL has changed,
or the connection or record fails its current scope check. Edit the subscription to approve a
changed address for future events.
