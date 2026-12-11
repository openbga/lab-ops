---
date: 2026-12-11
type: added
impact: high
title: Track trends in tickets and complaints
area: Nonconformances
link: nonconformance:trend-list
---
Supervisors can count tickets or complaints by category or client organization and decide on a CAPA. Restricted tickets never count.

## Technical notes

Apply nonconformance migration 0012 before deploying. Finish replacing older web and job processes before creating a ticket rule. Older versions do not understand ticket trends or apply their visibility checks. Once a ticket rule exists, reversing this migration is refused to preserve history.
