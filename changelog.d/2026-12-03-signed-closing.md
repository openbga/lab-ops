---
date: 2026-12-03
type: changed
impact: high
title: Sign the closing of CAPAs and nonconformances
area: Nonconformances
link: nonconformance:capa-list
---
Closing a CAPA or a nonconformance now shows what you sign and asks for your password; each signed closing stays on the record after a reopening.

## Technical notes

Migration `nonconformance.0006_signed_closings` adds the tables `nonconformance_capaclosing` and `nonconformance_nonconformanceclosing`: each signed closing with its record, its number (from 1, unique per record) and its sign-off in `core_signoff` by id (`sign_off_id`, unique). The triggers `nonconformance_capa_closing_history` and `nonconformance_closing_history` refuse changing or deleting a closing. It rewrites no existing row. Reversing it is refused while any closing exists.

Closing writes a sign-off with `record_type` `nonconformance.capa` or `nonconformance.nonconformance` and the meaning Approved, over the record as closed and the closing note; a nonconformance's linked tickets are not part of it. The `capa.closed` and `nonconformance.closed` events now also record, in their values after, the closing's number (`closing`), the sign-off's id (`sign_off`), `meaning`, `signer_roles`, `signed_at` and `checksum`. Records closed before this release keep their closing as it was, with no signature, and their page says so. Who may close is unchanged: a supervisor who is not the owner. No new route, setting or environment variable. At the demonstration's next daily reset, the closed nonconformance carries a closing signed by `demo_supervisor`.
