---
date: 2026-12-12
type: added
impact: high
title: Verify audit history with seals
area: Security settings
link: security-settings
---
Administrators can see whether the scheduled check verified sealed change history, sensitive access records, sign-in events and sign-offs.

## Technical notes

Apply the database migration and deploy the updated scheduler. The first successful run seals existing history. Use `check_audit_seals` to verify the chain and retain a signed checkpoint outside the database for backup and recovery checks.
