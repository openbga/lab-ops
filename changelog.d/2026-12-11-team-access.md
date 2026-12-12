---
date: 2026-12-11
type: added
impact: high
title: Limit staff ticket access by team
area: Team access
link: teams:access-overview
---
Administrators can limit staff to their teams’ tickets, with cross-team grants for staff who need to read unrestricted tickets.

## Technical notes

Apply the migrations and replace web and scheduled-job workers before enabling Team access. The
setting starts off. A deployment superuser can give Can access tickets across teams to a staff
account or group and set a last day on a direct grant. Region access and restricted categories
continue to apply.
