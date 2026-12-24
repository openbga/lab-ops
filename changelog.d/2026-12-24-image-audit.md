---
date: 2026-12-24
type: fixed
impact: low
title: Pillow exception in dependency scans
---
The dependency audit no longer blocks updates over an ImageMath operation that Lab Ops never calls.

## Technical notes

The exception covers GHSA-rr9w-vmjp-9cg9 only for Pillow 13.0.0. Add --show-suppressed to the Grype command to see it in the scan table.
