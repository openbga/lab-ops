---
date: 2026-12-11
type: added
impact: high
title: Allow selected assistants to read records
area: Assistant access
link: assistants:settings
---
An administrator can choose which assistants, people and look-ups to allow. Each person approves their own connection and can end it. Current permissions apply on every call. Sharing one patient value requires separate approval. Audit review lists calls and their outcomes.

## Technical notes

Apply the assistants, core and audit_review migrations. Access starts off. Set PUBLIC_URL to the public HTTPS origin and check request logging before enabling the Model Context Protocol endpoint. Follow docs/assistant-access.md for registration and connection recovery.
