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

Migration documents 0003 adds a column to document versions recording whether people need to read each one, and a trigger that refuses a new version without an answer and any change to it. Versions uploaded before it show Not recorded. Reversing it is refused once any version has an answer. No setting is added.
