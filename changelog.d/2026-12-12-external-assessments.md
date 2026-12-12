---
date: 2026-12-12
type: added
impact: high
title: Track external assessments and findings
area: External assessments
link: internal_audits:assessment-list
---
Record inspections and accreditation visits, assign finding responses, track deadlines in Due, and open linked nonconformances or CAPAs.

## Technical notes

Apply the database migration with `python manage.py migrate`. PostgreSQL refuses to reverse the
migration once the register contains an assessment. The register uses the existing Internal
audits switch. Creating linked nonconformances and CAPAs also requires the nonconformance module.
