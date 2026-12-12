---
date: 2026-12-12
type: added
impact: high
title: Review request and approval counts
area: Desk reports
link: desk:reports
---
Review monthly requests, approval outcomes, elapsed times and tasks, and download each table as CSV. Forms can total one number field by outcome.

## Technical notes

Apply the `request_forms` migration `0006_approval_reporting_field` to add the optional number field selection. Existing forms and tickets start without a selection. The migration refuses rollback once a form or ticket has a selection.
