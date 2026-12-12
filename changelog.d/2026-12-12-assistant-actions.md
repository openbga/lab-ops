---
date: 2026-12-12
type: added
impact: high
title: Allow individual assistant actions on tickets
area: Assistant access
link: assistants:settings
---
Staff can let an assistant add an internal note or take a ticket for them. Portal accounts can allow replies on tickets they raised. If a reply would reopen a ticket, send it in the portal.

Each action starts off. An administrator enables it and the person approves it when connecting. Existing connections stay read-only. The conversation and printable record show which assistant the person used.

## Technical notes

Apply `assistants.0003_desk_actions` before enabling actions. A write needs its own scope, the ticket revision and a retry key. Repeating the same request on the same connection returns the saved result while the person still has access.
