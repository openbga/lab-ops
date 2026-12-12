---
date: 2026-12-12
type: added
impact: high
title: Send signed notices to connected systems
area: External systems
link: inbound_admin:index
---
Open a connected system under **External systems** and choose **Outbound webhooks**. Select an approved receiver and the ticket or quality events it needs. Ticket notices include only the event and ticket number. Quality notices add the new status for a nonconformance the system opened or a CAPA linked to it.

The scheduler checks access before each attempt and retries delivery failures. Review recent outcomes on the receiver page and totals in **Scheduled jobs**.

## Technical notes

Apply `webhooks.0001_initial`. No receiver starts enabled. The deployment supplies approved addresses and the scheduler needs a separate signing key for each receiver. Keep the delivery history in backups. Migration reversal is blocked after the first registration.
