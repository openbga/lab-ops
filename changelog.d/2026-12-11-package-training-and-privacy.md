---
date: 2026-12-11
type: fixed
impact: high
title: Include training and privacy in container builds
---
Container deployments can now load the training and privacy modules and apply their database migrations.

## Technical notes

If a migration stopped because the image lacked the training or privacy module, rebuild the
image from this revision and rerun the migration before starting the application.
