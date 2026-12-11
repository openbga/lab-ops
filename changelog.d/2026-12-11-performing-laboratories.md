---
date: 2026-12-11
type: added
impact: high
title: Set up regions and performing laboratories
area: Regions and laboratories
link: locations:overview
---
Administrators can group countries into regions, record which regions each laboratory serves and assign teams to laboratories.

## Technical notes

Run migrations before starting the updated application. The locations migration creates one
laboratory from the existing profile. The teams migration assigns every team to that laboratory.
No regions are added. To move a team, reassign or close its outstanding tickets first.
