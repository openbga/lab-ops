---
date: 2026-12-26
type: added
impact: high
title: Give a ticket rule several triggers
area: Ticket rules
link: routing:rule-list
---
One rule can route a ticket and email staff when the ticket arrives or its priority changes to Urgent.

## Technical notes

Stop older web and job processes, apply routing.0005_rule_triggers, then start all processes with the new code. Existing rules keep their event and history. Reversal is blocked once a revision uses multiple triggers, a trigger with a specific new value or an intake email action.
