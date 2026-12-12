---
date: 2026-12-12
type: added
impact: high
title: Ask clients to approve ticket work
---
Portal approvers can decide a ticket's current client approval, including requests for changes and increases beyond a configured amount margin.

## Technical notes

Run the database migrations during deployment. Existing portal access grants have no approval authority until staff grant it.
