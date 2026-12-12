---
date: 2026-12-12
type: added
impact: high
title: Connect existing staff accounts to single sign-on
area: Accounts
link: security-settings
---
A superuser can link an existing staff account to the laboratory’s OpenID Connect provider and remove a link to end that person’s provider sessions. Security settings shows whether the laboratory trusts the provider for the second factor. Local sign-in remains available for staff and clients.

## Technical notes

Single sign-on starts off. Apply the migrations and replace all web and worker processes before enabling the provider. A link is matched by issuer and subject. The migration preserves link history and cannot be reversed once the first link has been recorded. See `docs/operations.md` for provider setup and retirement.
