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

Apply the database migrations and keep the scheduler on the same release as the web service.
The existing scheduled jobs command now queues email for notices that come into effect.
