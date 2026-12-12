---
date: 2026-12-12
type: added
impact: high
title: Offer ticket forms to whole organization types
area: Ticket forms
link: request_forms:template-list
---
Administrators can choose organization types alongside named organizations. For example, a form can be available to every clinic and one named employer. A match on either list qualifies. Leave both empty for every organization and for staff tickets without an organization. Staff and portal intake check the current offer again on save. Existing tickets keep their answers.

## Technical notes

Drain older workers and apply the request forms migration before configuring types. The migration preserves existing named offers. Older versions cannot interpret a restriction by type, so reversal is blocked while any form uses it.
