---
date: 2026-12-11
type: added
impact: high
title: Ask for decisions in order on ticket forms
area: Ticket approvals
link: approvals:todo
---
Administrators can set up and try up to three steps, choose approvers by rule or decision table and start with twelve tracking presets. Staff see requests in To decide and can record a decision or ask again. Clients see the overall result. A waiting decision prevents resolution.

## Technical notes

Apply the approval, decision table, routing and service level migrations. Run the scheduler to send reminders and overdue notices. Existing tickets keep their previous workflow. New preset steps need approvers before they run.
