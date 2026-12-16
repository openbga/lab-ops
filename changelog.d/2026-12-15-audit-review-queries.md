---
date: 2026-12-15
type: fixed
impact: medium
title: Prevent timeouts when opening Audit review
area: Audit review
link: audit_review:changes
---
Reviewers can open lists and export records without waiting for PostgreSQL to compile complex access checks.

## Technical notes

Audit review turns off PostgreSQL just-in-time compilation for the list or export transaction. Other requests keep the database setting.
