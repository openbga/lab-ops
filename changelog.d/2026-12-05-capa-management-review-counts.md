---
date: 2026-12-05
type: added
impact: medium
title: Count CAPAs for management review
area: Nonconformances
link: nonconformance:summary
---
The quality summary now counts CAPAs opened and closed, days to close, effectiveness checks, actions due and requests for more time, by month.

## Technical notes

No migration, setting or scheduled job. The page at `quality/summary/` is now titled Quality summary, and its two nonconformance tables are headed Nonconformances by month and source and Nonconformances by area. Every table on it is counted in one REPEATABLE READ transaction when the page opens. Existing data is counted as it stands: a CAPA closed before closings were signed counts once, at its closing date, while it stays closed.
