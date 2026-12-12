---
date: 2026-12-12
type: added
impact: high
title: Count stock for client supplies
area: Teams
---
Team leads can record stock counts and minimums for their laboratory. Team members see low stock beside supplies on orders.

## Technical notes

Apply `request_forms.0009_supply_stock_counts` with `manage.py migrate`. It adds an empty history table. The migration can be reversed until the first stock count is recorded.
