---
date: 2026-12-12
type: changed
impact: high
title: Open profiles for individual laboratories
area: Regions and laboratories
link: locations:overview
---

Select a laboratory in Regions and laboratories to see its contact details, logo, director,
certificates and history.

## Technical notes

Stop old web and scheduled-job writers before migrating with the new release. Existing
certificates, contacts, logo and profile history carry forward to the original performing
laboratory. The upgrade keeps any address already recorded there and copies the old shared
address only if the laboratory address is wholly blank. Restart writers on the new release.
