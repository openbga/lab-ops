---
date: 2026-12-11
type: added
impact: high
title: Track the laboratory handling each ticket
area: Tickets
link: desk:request-list
---
Staff can group tickets by region or performing laboratory and record why work moved between laboratories.

## Technical notes

Run migrations before starting the updated application. Existing tickets keep the original laboratory
and have no country or region. The new controls appear after adding a region or a second laboratory.
