---
date: 2026-12-02
type: added
impact: low
title: Show words in bold in an announcement
area: Announcements
link: announcement-list
---
Type double asterisks around words in an announcement's message, such as `**closed today**`, to show them in bold.

## Technical notes

A message that already holds a pair of double asterisks on one line now shows the words between them in bold, without the asterisks. Links, HTML and other formatting are still shown as typed. The demonstration's sign-in announcement (`seed_demo --announce-accounts`) lists its usernames in bold; an announcement posted earlier keeps its text until the demonstration is reset. No migration or setting.
