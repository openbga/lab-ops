---
date: 2026-12-06
type: added
impact: high
title: Plan internal audits from an approved audit programme
area: Internal audits
link: internal_audits:programme-list
---
Write the areas to audit in a period and how often, have a supervisor approve it, plan audits from it and see what is overdue.

## Technical notes

Migration internal_audits `0003_programme` adds the tables for audit programmes, their items, their approved revisions and the programme items each audit is planned from. It is append-only: database triggers refuse deleting these rows, changing an approved revision, changing a removed item, and adding or taking off a programme item on an audit once its report is signed; an audit is planned only from an item that an approval has included and that is not removed. Reversing `0003_programme` is refused while a programme exists.

An approval is a sign-off with the meaning Approved and the record type `internal_audits.programme`. The pages are at `audits/programmes/`. The demonstration seed adds an example programme, approved in two revisions, with the four example audits planned from its items, at the next reset.
