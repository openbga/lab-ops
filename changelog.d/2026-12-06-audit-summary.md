---
date: 2026-12-06
type: added
impact: medium
title: Count internal audits on an Audit summary
area: Internal audits
link: internal_audits:summary
---
The Audit summary counts audits against each programme, audits started and reports signed by month, findings by class and area, and responses past their date.

## Technical notes

No migration, setting or scheduled job. The page is at `audits/summary/` and reads only. On the Internal audits list, Finding classes moved to the Audit findings list to make room for Audit summary.
