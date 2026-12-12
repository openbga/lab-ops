---
date: 2026-12-12
type: added
impact: high
title: Exchange ticket replies by email
area: Ticket email
link: ticket_mail:settings
---
When the laboratory enables Ticket email, recorded contacts can send a new ticket or reply
to an existing one by email. Staff replies send a sign-in notice by default. The laboratory
can allow plain-text replies in eligible categories. Authorized supervisors can review held
messages and release them after independent sender verification when the original contact
and destination are still eligible.

## Technical notes

Apply the ticket email migration. The channel starts off and requires a dedicated receiving
domain, signed SendGrid Inbound Parse, the `TICKET_MAIL_ADDRESS` and `SENDGRID_PARSE_PUBLIC_KEY`
settings, and SMTP for outbound notices. Follow the ticket email setup in the operations guide
before enabling the channel.
