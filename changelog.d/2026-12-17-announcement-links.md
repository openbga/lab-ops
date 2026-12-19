---
date: 2026-12-17
type: added
impact: low
title: Open web addresses from an announcement
area: Announcements
link: announcement-list
---
Web and email addresses in an announcement's message are now links that readers can select.

## Technical notes

Django's `urlize` escapes the message text as it links email addresses, web addresses starting with `http://`, `https://` or `www.`, and names ending in `.com`, `.org`, `.net`, `.edu`, `.gov`, `.int` or `.mil`. Links open in the same tab. HTML and other formatting still appear as typed, and `**bold**` works as before. Existing announcements display these links without an edit.

At the next daily reset, the public demo posts a hosting registration link on the sign-in page and staff dashboard. This announcement comes from `seed_demo --announce-accounts`, which `reset_demo` calls. No migration or setting change is required.
