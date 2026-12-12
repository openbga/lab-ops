---
date: 2026-12-12
type: added
impact: high
title: Receive ticket email from a dedicated mailbox
area: Ticket email
link: ticket_mail:settings
---
Administrators can enable scheduled polling of a dedicated POP3 mailbox over TLS. A supervisor with access to every region and permission to view patient information can release a held email to a new or existing ticket after verifying the sender independently. Polling leaves messages on the mail server.

Changing the incoming route or mailbox pauses ticket email until an administrator reviews and saves the settings with a reason.

## Technical notes

Apply the ticket mail migration before serving requests or running scheduled jobs. Configure one incoming route and check the mailbox for existing messages before enabling polling. Include `poll_ticket_mail` if you run selected jobs. The migration prevents rollback while a mailbox is bound or after a mailbox receipt is recorded. See `docs/operations.md` for setup and verification.
