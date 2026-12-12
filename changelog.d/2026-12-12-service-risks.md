---
date: 2026-12-12
type: added
impact: high
title: Track service risks and review dates
area: Service risks
link: nonconformance:risk-list
---
Supervisors can assign service risks. Owners see reviews in Due and can record progress, link a preventive CAPA or retire the risk.

## Technical notes

Run `python manage.py migrate` to apply nonconformance migration 0020. The register uses the existing Nonconformance and corrective action switch. The migration refuses reversal once risks exist.
