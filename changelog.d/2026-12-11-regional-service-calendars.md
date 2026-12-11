---
date: 2026-12-11
type: added
impact: high
title: Set service calendars by laboratory and region
area: Service targets
link: service_levels:target-list
---
Set local opening hours and holidays for each laboratory. Transferred tickets count the time left on the destination calendar.

## Technical notes

Run the database migrations before starting the application. Existing targets still cover
all laboratories and regions. Existing business clocks keep the organization’s time zone
and their deadlines. The migration refuses reversal if a calendar has an explicit time
zone, a target names a laboratory or region, or a clock records a transfer or a time zone
different from the organization’s.
