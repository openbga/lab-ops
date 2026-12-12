---
date: 2026-12-12
type: added
impact: high
title: Record suppliers, referral laboratories and their agreements
area: Suppliers
link: agreements:list
---
Supervisors and administrators with access to every region can register a supplier, service provider or referral laboratory. Record evaluations, approval and a certificate number. Attach agreements with dates and keep earlier files and decisions. Retiring a supplier prevents new agreements and keeps existing records available.

## Technical notes

Apply the agreements migration and check history before restarting workers. Suppliers and agreements starts off. File versions are stored in PostgreSQL. Once records exist, rollback requires a restore from backup.
