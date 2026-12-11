---
date: 2026-12-11
type: added
impact: high
title: Act on ticket changes and elapsed time
area: Ticket rules
link: routing:rule-list
---
Rules can change a team or priority, add an internal note and notify staff after a ticket changes, a service target passes or a ticket stays in a state for a chosen period. Each action names the rule responsible.

## Technical notes

Apply jobs.0002_rule_account with the routing migrations. The existing scheduler runs Timed ticket rules. The first automated change creates an account named Automation rules that cannot sign in. The public demonstration has no scheduler.
