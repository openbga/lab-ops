---
date: 2026-12-12
type: added
impact: high
title: Ask clients to rate service
area: Desk reports
link: desk:reports
---
Portal requesters can rate service once per resolution. Desk reports show eligible resolutions and responses by rating.

## Technical notes

Run `python manage.py migrate` before enabling Service rating settings in Desk reports.
Ratings start off. Only future eligible resolutions count. The migration cannot be reversed
once a setting or invitation is recorded.
