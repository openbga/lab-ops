---
date: 2026-12-11
type: added
impact: high
title: Publish client instructions in the portal
area: Controlled documents
link: documents:list
---
Publish approved instructions for clients to download from the portal library or from the ticket forms that use them.

## Technical notes

This feature uses the existing Controlled documents module. A superuser must explicitly
grant Can approve client instructions before staff can sign approvals for this type.

Migration `accounts.0020_client_instruction_approval` adds the capability. Reversing it
removes grants for the capability. Migration `documents.0008_client_instruction` adds the
document type. Reversing it requires a database with no client instruction documents.
Migration `request_forms.0005_client_instruction` adds the optional instruction link to
ticket forms.
