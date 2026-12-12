---
date: 2026-12-12
type: added
impact: high
title: Offer catalogs by organization and track order fulfilment
area: Supply orders
link: request_forms:catalog-list
---
Administrators can select the organizations that may order from each catalog. Existing catalogs stay open to all organizations until an administrator limits them. A form and each of its active catalogs must allow the same organization.

Staff can update fulfilment on a ticket with client-visible items. Applicable approvals must cover the current items before staff can mark the order partly or fully filled. Clients see the current status. Staff changes and their reasons stay in the ticket history.

## Technical notes

Apply the desk and ticket form migrations before serving requests. The migrations prevent reversal while named catalog assignments or fulfilment decisions exist. See `docs/operations.md` for upgrade details.
