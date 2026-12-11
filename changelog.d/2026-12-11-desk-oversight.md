---
date: 2026-12-11
type: added
impact: high
title: Review team work on Desk oversight
area: Dashboard
link: dashboard
---
Supervisors and team leads can open tickets by team, age or assignee and track complaints still awaiting a decision.

## Technical notes

Apply core migration 0014 before deploying the new code. The complaint threshold starts at 5 laboratory days.
Administrators can choose 1 to 60 days in Dashboard settings. Rolling back the migration removes this
setting and retains its audit history.
