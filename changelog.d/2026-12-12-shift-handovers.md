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

Apply desk migration 0017 and replace web and scheduled-job workers before staff begin flagging handovers. Clearing pending handovers at resolution requires upgraded workers. The migration refuses reversal once a handover has been recorded.
