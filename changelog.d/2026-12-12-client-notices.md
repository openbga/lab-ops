---
date: 2026-12-12
type: added
impact: high
title: Post client notices and track acknowledgements
area: Client notices
link: client_notices:list
---
Post updates to selected clients, request portal acknowledgements, and open follow-up tickets for accounts that have yet to acknowledge.

## Technical notes

Drain old web workers and pause scheduled jobs before migrating. An older worker could omit a linked notice when signing a nonconformance closing. Run the web service and scheduled jobs on the same new release. Use a forward fix once notices are in use.
