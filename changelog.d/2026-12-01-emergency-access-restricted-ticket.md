---
date: 2026-12-01
type: added
impact: high
title: Open a restricted ticket in an emergency
area: Tickets
link: desk:request-find
---
Staff you give Can use emergency access can open a restricted ticket from Find by its number, read-only for 60 minutes after giving a reason; someone else reviews each use.

## Technical notes

Migration `core.0011_access_record_emergency_use` adds the nullable column `emergency_use_id` to `core_accessrecord` (the use of emergency access by which a staff account opened a restricted ticket, by id, without a foreign key), the check constraint `access_record_emergency_staff`, which allows a value only on a record of capacity `laboratory`, and the partial index `access_record_emergency` on that column with `occurred_at`; no existing row is rewritten. Migration `desk.0009_emergency_restricted_ticket` widens the check constraint `emergency_kind` on `desk_emergencyaccess` (dropped and recreated) to allow the kind `restricted_ticket`; reversing it fails once a use of that kind is recorded. Nothing is needed besides migrating: no new setting or environment variable, and a use still lasts 60 minutes (`desk.emergency.MINUTES`). Starting a use of the new kind records the change event `emergency_access.started` with the kind `restricted_ticket`, and its notices under the outbox topic `desk.emergency` carry the new event `emergency_ticket`. New route `requests/<id>/emergency/open/`.
