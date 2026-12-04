---
date: 2026-12-04
type: added
impact: medium
title: Plan a CAPA's effectiveness check with its plan
area: Nonconformances
link: nonconformance:capa-list
---
A CAPA's plan now says what will be checked and from which day, approved with the plan. Not effective returns the CAPA to Implementing for a new revision, and every check is kept.

## Technical notes

Migration `nonconformance.0008_capa_planned_check` adds `check_plan` (what will be checked, up to 2,000 characters) and `check_from` (the first day the check can be recorded) to `nonconformance_capa`, both set or both empty (check constraint `capa_check_planned_complete`). It adds the table `nonconformance_capacheck`: each effectiveness check recorded on a CAPA, numbered from 1 per CAPA, with the approved plan revision it checked, the check that revision planned, the result, the note, who and when. The trigger `capa_check_immutable` refuses any update or deletion of a row. The migration copies each CAPA's current check (its effectiveness result, note, who and when) as its check 1, with no planned check; checks a CAPA recorded before that are in its history only. The trigger `capa_check_kept` adds a row for a check written to a CAPA's effectiveness columns without one, as the release before records a check while both run during an upgrade, and `check_plan` has a database default, so that release can still open a CAPA. While both run, the release before keeps its own rules: it records a check on any day, approves a plan without signing its planned check and closes a CAPA without signing the checks; what it writes is kept as written. Reversing it locks both tables and is refused while any CAPA has a planned check or a check exists other than that copy.

Upgrade: a plan is now sent for approval, and approved, only with its check planned. A plan waiting for approval when this release is installed has none, so it cannot be approved: return it, select Plan check on the CAPA and send it again. A CAPA whose approved revision has no planned check is checked as before, on any day while it is in Effectiveness check; its next revision plans one. A CAPA left in Effectiveness check with a Not effective result is not checked again until it is moved back to Implementing and a changed plan, with its check planned, is approved as a new revision.

The change is recorded as a `capa.check_planned` event; `capa.effectiveness_recorded` adds the check's number and result to its `after`. Plan approvals now sign the planned check (`effectiveness_check`), and CAPA closings sign the planned check (`planned_check`) and the checks recorded before the one they close on (`earlier_checks`); approvals and closings signed before keep showing as signed. New route `quality/capas/<id>/check/plan/`. No new setting or environment variable. At the demonstration's next daily reset, CAPA-000001's approved plan carries its planned check and CAPA-000002's draft plan plans one.
