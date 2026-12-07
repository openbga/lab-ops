---
date: 2026-12-07
type: added
impact: medium
title: Review controlled documents on a schedule
area: Controlled documents
link: documents:list
---
Give a document a review period, sign each review of the version in effect, and list the documents whose review is due.

## Technical notes

Migration documents 0002 adds a review period column to documents, a table of reviews and triggers that refuse changing or deleting a review and accept one only for the version in effect, signed with the meaning Reviewed. Reversing it is refused while any review or review period exists. No setting or scheduled job: the next review is worked out on each reading.
