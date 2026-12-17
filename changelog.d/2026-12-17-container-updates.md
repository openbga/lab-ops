---
date: 2026-12-17
type: changed
impact: low
title: Container image uses Python 3.14.11
---
The application image now runs Python 3.14.11 with the same deployment settings.

## Technical notes

The Dockerfile uses `python:3.14.11-slim-bookworm` and installs dependencies with `uv` 0.13.17. The image scan no longer excludes CVE-2026-119170 for Python 3.14.10.
