---
date: 2026-12-08
type: added
impact: medium
title: Assign documents for reading to roles
area: Controlled documents
link: documents:to-read
---
Assign a document for reading to a laboratory role; everyone given that role, now or later, is asked to read it.

## Technical notes

Migration documents 0005 adds the role column to reading assignments, with a database default so that an instance of the previous release still serving during the upgrade adds team and person assignments as before. An assignment names exactly one of a team, a role or a person, one active assignment is allowed per document and role, and the trigger of migration 0004 now also refuses changing an assignment's role. It cannot be reversed while any assignment names a role. While the upgrade runs, a role given by a worker of the previous release asks nobody to read, an effective date it sets asks named people and team members but not someone assigned only through a role, and the previous release answers with a server error on the page and the assignment forms of a document assigned to a role, and shows requests made through a role as no longer assigned, off the To read list. Roles given after the upgrade ask as usual. No setting or scheduled job is added.
