---
date: 2026-12-11
type: added
impact: high
title: Connect external systems to quality records and ticket links
area: External systems
link: inbound_admin:index
---
Administrators with access to all regions can issue expiring tokens and set limits for each connected system. A system can open and follow nonconformances, attach ticket references, or read permitted orders and pickups. Staff see the source of an incoming record. Reviewers can inspect calls under Inbound API in Audit review.

## Technical notes

Run migrations and collect static files before starting the new application and job runners. The API uses HTTPS at `/api/v1/`. No system receives access on upgrade. Keep authorization headers and request contents out of proxy logs. The scheduled jobs remove expired ticket snapshots. See `docs/inbound-api.md` for grants, limits, rotation, retries and examples.
