---
date: 2026-12-12
type: added
impact: high
title: Require signatures on staff ticket approvals
area: Ticket approvals
link: approvals:todo
---
Administrators can require a signature on a staff approval step for future tickets. Approvers review
the available form answers and enter fresh signing credentials. Staff can see verified signatures
in Step history and include them in ticket form history exports.

## Technical notes

Migration `approvals.0006_signed_decisions` adds the optional signature setting to ticket form
steps and pins it to the approval slot on the ticket. It adds an optional link from the immutable
approval ending to its shared sign-off. The `approval_end_signature` trigger checks that a signed
staff decision has a matching sign-off and that other endings have no signature link. Existing
tickets and decisions keep their prior evidence. Reversal is refused while a signature requirement
is configured or pinned. The signing policy adds Ticket approval decision as an optional
independence requirement, initially off.
