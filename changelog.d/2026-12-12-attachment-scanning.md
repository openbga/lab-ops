---
date: 2026-12-12
type: added
impact: high
title: Hold uploaded files until the local scanner checks them
area: Scheduled jobs
link: jobs:overview
---
Laboratories can connect their own ClamAV scanner. Files awaiting a scan stay unavailable. A quarantined file shows a reason. Ticket exports retain the file details and leave out unavailable originals. When scanning is off, new uploads show Not scanned. Files already held stay held.

## Technical notes

Apply the migrations and replace older web and worker processes before enabling scanning. Set `ATTACHMENT_SCANNER_SOCKET` on both services and run the `scan_attachments` scheduled job. Older uploads wait for their first check. The migration preserves history and cannot be reversed after the first file is queued. Existing browsers may retain earlier cached logos. See `docs/operations.md` for rollout and recovery.
