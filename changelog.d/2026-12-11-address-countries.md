---
date: 2026-12-11
type: added
impact: medium
title: Record countries on addresses
area: Client organizations
link: clients:client-list
---
Record countries on laboratory, organization and site addresses, filter organizations by country, and import countries by name or two-letter code.

## Technical notes

Run migrations before serving this release. The core and clients country migrations leave existing countries blank and widen the state and postal code fields. They refuse reversal while any affected address has a recorded country.
