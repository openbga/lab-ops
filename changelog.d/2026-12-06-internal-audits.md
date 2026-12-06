---
date: 2026-12-06
type: added
impact: high
title: Plan and record internal audits with a signed report
area: Internal audits
link: internal_audits:list
---
Plan an audit with its checklist and auditors, record findings, sign the report, and follow each finding up with a nonconformance or CAPA.

## Technical notes

Migrations: accounts `0015_internal_audit_capability` adds the capability Can conduct internal audits, granted to nobody; nonconformance `0011_capa_origin_audit` adds Audit finding to what a CAPA is opened for; internal_audits `0001_initial` creates the module's tables with database triggers that refuse deleting its records and changing what a signed report fixes. Reversing `0001_initial` is refused while an audit exists.

The new optional module Internal audits stays off until an administrator switches it on on the laboratory profile. The laboratory's finding classes start empty; a supervisor writes them before a finding can be recorded. The module's pages are at `audits/`.

The demonstration seed switches the module on, with example finding classes and four example audits, at the next reset.
