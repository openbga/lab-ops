---
date: 2026-12-12
type: added
impact: high
title: Record proficiency testing events
area: Proficiency testing
link: nonconformance:proficiency-list
---
Register external events, collect analyst and director sign-offs, and record evaluations that open linked nonconformances for unacceptable outcomes.

## Technical notes

Apply the database migration with `python manage.py migrate`. The register uses the existing
Nonconformance and corrective action switch. PostgreSQL refuses to reverse the migration once the
register contains an event.
