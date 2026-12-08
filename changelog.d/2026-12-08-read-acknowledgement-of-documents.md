---
date: 2026-12-08
type: added
impact: high
title: Ask staff to read and acknowledge documents
area: Controlled documents
link: documents:to-read
highlight: true
---
Assign a document to teams or people; each person acknowledges the version in effect from their To read list, and supervisors and approvers see who has read it.

## Technical notes

Migration documents 0004 adds reading assignments and reading requests, with triggers that refuse deleting either, changing an assignment other than by removing it, changing a request, and an acknowledgement not signed by the request's person with the meaning Acknowledged for that request and version. It cannot be reversed once any assignment or request exists. Requests are written by this release's services: while the upgrade runs, a version given its effective date, or a member added to a team, by a worker of the previous release asks nobody to read. Assignments made and members added after the upgrade ask as usual. No setting or scheduled job is added.
