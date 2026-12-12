---
date: 2026-12-12
type: added
impact: high
title: Keep credentials and position descriptions with training records
area: Training
link: training:list
---
Staff can see their credentials, position description, training and competency on one page. An administrator can name a supervisor to manage the person's credentials and link a controlled position description. Credential expiry dates appear in Due for authorized staff.

## Technical notes

Apply the database migration before restarting web and scheduled workers. Credential files and earlier copies stay in PostgreSQL. Existing installations keep their Training records setting and start without named supervisors.
