---
date: 2026-12-12
type: added
impact: high
title: Record time worked on tickets
area: Tickets
link: desk:request-list
---
Staff can record and correct time worked, filter tickets by recorded time, and require time before resolution for selected categories or all tickets.

## Technical notes

Apply the work_time migration. The requirement starts off. Reversing the migration is refused once time entries exist or the requirement is on.
