---
date: 2026-12-06
type: added
impact: medium
title: Record what an internal audit examined, with files
area: Internal audits
link: internal_audits:list
---
Auditors list the tickets, quality records, documents and records in other systems they examined, and add files; the signed report lists them.

## Technical notes

Migration internal_audits `0002_examined` adds the tables for records examined, audit files, their contents and their downloads, with database triggers that refuse deleting a record examined or a file, changing one except to remove a record once or withdraw a file once, adding or removing either once the report is signed, listing a person-level record, changing or deleting a file's contents or a download row, and changing the record type of a link an audit examined. From this migration on, the database also refuses a report or an acknowledgement whose signature leaves out what was examined and the files, so a server of the previous release still running during the upgrade cannot sign one. Reversing `0002_examined` is refused while a record examined or a file exists.

Files take the same types and size limits as a nonconformance's files. The demonstration seed lists examples of what was examined, with one file, at the next reset.
