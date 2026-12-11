---
date: 2026-12-11
type: added
impact: high
title: Route new tickets with rules
area: Ticket rules
link: routing:rule-list
---
Administrators can try and order rules that choose a new ticket's team and priority. The ticket keeps the rule revision that acted. Administrators and supervisors can review runs for tickets they can open.

## Technical notes

Apply the routing and decision_tables migrations and deploy the updated web and job workers together. No routing rule is installed on an existing desk. A new synthetic demonstration includes example pickup rules.
