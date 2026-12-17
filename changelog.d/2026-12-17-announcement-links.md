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

Addresses are linked with Django's `urlize` after the message is escaped: those starting with `http://`, `https://` or `www.`, names ending in `.com`, `.org`, `.net`, `.edu`, `.gov`, `.int` or `.mil`, and email addresses. Links open in the same tab. HTML and other formatting are still shown as typed, and `**bold**` works as before. Announcements already posted show their addresses as links from this release, without being edited. The public demonstration's seed (`seed_demo --announce-accounts`, as run by `reset_demo`) also posts a second announcement, with a hosting registration link, on the sign-in page and the staff dashboard, from the next daily reset; a laboratory's own deployment never runs it. No migration or setting.
