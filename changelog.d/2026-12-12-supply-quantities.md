---
date: 2026-12-12
type: added
impact: high
title: See quantities still due on supply orders
area: Tickets
---
Record partial supplies by item. Staff and clients can see how many were requested, how many were supplied and how many remain.

## Technical notes

Run migrations before serving requests. The desk migration adds append-only supply lines. Older status-only orders keep their status until staff record a change. No supplied amounts are inferred. The migration cannot be reversed once a line is recorded.
