---
date: 2026-12-12
type: added
impact: high
title: Let an approved assistant open tickets
area: Assistant access
link: assistants:settings
---
Staff can log a ticket for a client organization with an internal note. Portal accounts can raise a ticket from their own service menu. Each action needs separate approval. The conversation names the assistant beside the person who opened the ticket.

An assistant cannot supply a patient-marked answer. Use the portal when one is required. If the form or category changes, review the new details before trying again.

## Technical notes

Apply `assistants.0004_intake_actions`. Both actions start off and require new approvals. Retrying the same request on the connection with the same key creates only one ticket.
