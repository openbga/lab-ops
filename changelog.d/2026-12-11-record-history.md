---
date: 2026-12-11
type: added
impact: high
title: Review and export record history
area: Security settings
link: security-settings
---
See why a record changed, compare saved revisions, review changes before signing and export the history with its signatures. Administrators can offer saved reasons.

## Technical notes

Drain old web and job processes before running `python manage.py migrate`. Run `python manage.py check_history` to verify the database triggers before resuming writes on the new revision. Earlier events retain the details originally recorded and can appear as incomplete history. See `docs/operations.md` for upgrade and recovery steps.
