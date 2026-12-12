---
date: 2026-12-12
type: fixed
impact: medium
title: Keep receiving ticket email after an interrupted download
area: Ticket email
link: jobs:overview
---
If a download breaks the mailbox connection, the next poll tries later messages before retrying the interrupted one. **Scheduled jobs** reports a failure if listing the mailbox takes too long to start any waiting message.

## Technical notes

Apply `ticket_mail.0003_pollingposition` before restarting the scheduler. It saves the polling position separately from receipts. Reversing this migration loses only the position.
