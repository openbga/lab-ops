---
date: 2026-12-12
type: added
impact: high
title: Close a duplicate and keep both conversations
area: Tickets
link: desk:request-list
---
Under **More**, choose **Mark as duplicate**. Enter the ticket number that continues, review both tickets and give a reason. They must belong to the same client organization. Each ticket keeps its entries and files, and readers with access to both can follow the links between them. The account that raised the duplicate can receive a notice directing them to the signed-in page.

Cancel now returns keyboard focus to the menu button when the original action is hidden. The dismiss button fits inside single-line notices on phones.

## Technical notes

Migration `desk.0015_duplicate_tickets` protects the link. Reversal is blocked after the first duplicate. Both revisions and access to both tickets are checked on save. A duplicate resolves and closes in one change unless it has already been resolved.
