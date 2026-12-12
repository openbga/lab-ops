---
date: 2026-12-11
type: changed
impact: high
title: Confirm each signature and check saved decisions
area: Security settings
link: security-settings
---
Staff enter their username and password each time they sign. Administrators can require an authenticator code, set a separate signing pause and choose which decisions need an independent signer. The lead auditor prepares the report before a supervisor signs. Staff can sign returns of document versions, CAPA plans and actions with a reason. Security settings shows the result of the last completed signature check.

## Technical notes

Stop old web and worker processes before migrating. Run `python manage.py migrate` and restart with the same version throughout. The new scheduled check includes disabled modules. Run `python manage.py check_signatures` for a direct check. Earlier signatures and signed reviews retain their original evidence. Review the upgrade and rollback guidance in `docs/operations.md` before upgrading.
