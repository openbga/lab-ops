---
date: 2026-12-08
type: added
impact: medium
title: Export the master list of controlled documents
area: Controlled documents
link: documents:list
---
Download the documents the list shows as a CSV master list, and record on each new version whether people need to read it.

## Technical notes

Migration documents 0003 adds a column to document versions recording whether people need to read each one, and a trigger that refuses a new version without an answer, any change to it, and an approval signed with another answer or, for a version that needs no new reading, without it. Versions uploaded before it show Not recorded. While a previous release still serves during the upgrade, a version it uploads is recorded as needing reading, whatever its form chose; it approves such a version without the answer in what is signed, and it cannot approve a version that needs no new reading: that approval succeeds on the new release. Reversing it is refused once any version has an answer. No setting is added.
