---
date: 2026-12-12
type: added
impact: high
title: Hand over work between shifts
area: Tickets
link: desk:request-list
---
Flag an internal note for the next shift so a colleague can find and acknowledge it in the team queue.

## Technical notes

Run `python manage.py migrate` to apply `desk.0017_shift_handovers` and the other pending migrations.
Replace web and scheduled-job workers before staff flag handovers so resolving a ticket clears its pending notes.
The migration refuses reversal once a handover has been recorded.
