---
date: 2026-12-15
type: added
impact: medium
title: Published container images
---
Each stable release publishes a ready-to-run image to `ghcr.io/openbga/lab-ops`, so a host can deploy a release without building it.

## Technical notes

The image is built for `linux/amd64`. Each publish writes the image digest and the 40-character source commit to its run summary. Deploy by the `@sha256:` digest. See "Published images" in `docs/operations.md`.
