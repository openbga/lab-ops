---
date: 2026-12-10
type: changed
impact: high
title: The Dashboard shows your own work
area: Dashboard
link: dashboard
highlight: true
---
The Dashboard now counts your own work: tickets waiting for our answer or on the client too long, undecided complaints and your quality actions, each row opening its list.

## Technical notes

Migration core 0013 adds the table of the dashboards' settings. It writes no row and can be reversed. No deployment setting, environment variable or scheduled job is added. The Overdue tickets queue and Recently added organizations are no longer on the Dashboard: the Overdue view of Tickets and Client organizations show them. Each row counts what its list shows through the same permissions, on each visit; nothing is cached. An administrator sets after how many days a ticket has waited on the client too long on Dashboard settings (7 until changed, from 1 to 90), with a reason, recorded in the audit history as `lab.dashboard_settings_changed`. The demonstration's seed changes with its next daily reset.
