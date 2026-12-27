---
date: 2026-12-26
type: fixed
impact: low
title: Keep scheduled jobs running after a reporting error
area: Scheduled jobs
link: jobs:overview
---
If a job reports unreadable counts, Scheduled jobs marks it as failed and runs the remaining jobs.

## Technical notes

`run_scheduled_jobs` returns an error after the remaining jobs finish. Check the failed job before retrying it, as it may have completed some work.
