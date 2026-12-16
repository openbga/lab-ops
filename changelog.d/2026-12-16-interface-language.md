---
date: 2026-12-16
type: added
impact: medium
title: Choose the language of your pages
link: account-language
---
Choose English, Simplified Chinese, Hindi, Spanish, Arabic, French, Bengali, Portuguese,
Indonesian or Urdu from **Language** in your account menu. Arabic and Urdu pages read right to
left. This first part translates the client portal's menus, the account and theme menus, shared
form messages and the Language page. Other text appears in English until it is translated.
Dates, times and numbers keep their usual formats, and nothing changes for people who keep
English.

## Technical notes

Translations live in `locale/<language>/LC_MESSAGES/` with their compiled `django.mo`, which the
image includes. No migration or setting is needed.
