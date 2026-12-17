---
date: 2026-12-16
type: fixed
impact: low
title: Verify private container images
---
The publishing workflow now reports the image digest even when the package is still private.

## Technical notes

The workflow stays signed in to the registry while it checks the image. Hosts still need credentials to pull a private image.
