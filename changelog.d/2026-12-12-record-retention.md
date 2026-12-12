---
date: 2026-12-12
type: added
impact: high
title: Set review periods and place holds on individual records
area: Record retention
link: record-retention
---
Administrators can review tickets, files, quality records, privacy records, and audit and access records. Administrators with access to every region can set a review period for each class. A hold keeps a record off the past-period list until someone releases it. Each decision keeps the reason, date and person responsible. Nothing is deleted.

## Technical notes

Apply the retention migration before serving requests. All periods start unset. Once a period or hold is recorded, the migration cannot be reversed. See `docs/operations.md` for the upgrade procedure.
