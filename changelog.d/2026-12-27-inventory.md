---
date: 2026-12-27
type: added
impact: high
title: Track internal supplies in Inventory
area: Inventory
link: inventory:list
pr: 285
---
Staff can check stock by laboratory and lot, spot shortages and expiry dates, and trace receipts, issues and recounts.

## Technical notes

Run migrations before enabling Inventory in Regions and laboratories. The module starts off.
Staff need access to every region. Supervisors and administrators with that access can record
stock changes. Switch Inventory off to hide it and keep its records. The initial migration
refuses reversal once an item exists.
