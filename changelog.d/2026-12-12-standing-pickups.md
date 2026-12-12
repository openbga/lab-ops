---
date: 2026-12-12
type: added
impact: high
title: Schedule regular site pickups and follow up on missed windows
area: Standing pickups
link: clients:client-list
---
Staff who manage a client site can choose weekdays, a service window and a time zone. The scheduled job opens one ticket for each service date. If a window ends without a recorded outcome, the job alerts eligible staff. Closing a ticket leaves the pickup outcome unchanged.

Staff can record or correct the outcome with a reason. Clients see the window and outcome on tickets they can open. Stopping a schedule preserves existing tickets and their history.

## Technical notes

Apply the pickups migration before serving requests. Include `standing_pickups` if you run selected jobs. With no schedules the job has no pickups to create. The migration cannot be reversed after a schedule has been recorded. See `docs/operations.md` for the upgrade steps.
