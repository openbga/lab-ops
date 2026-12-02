---
date: 2026-12-02
type: added
impact: medium
title: Link orders, samples and reports to a nonconformance
area: Nonconformances
link: nonconformance:list
---
Mark each one as involved, reviewed, affected or corrected, and link nonconformances that are related or repeat an earlier one.

## Technical notes

Migration `nonconformance.0003_links_and_relations` adds two append-only tables: `nonconformance_externallink` (a nonconformance's link to a shared `links_externalrecordlink` row, its role, who added it and when, and its removal: who, when and why, set together once) and `nonconformance_relation` (a link between two nonconformances, stored once for the pair with the lower number first, related or recurrence, with the same removal columns). Partial unique constraints allow one current row per nonconformance and link and one per pair. Its triggers `nonconformance_external_link_history` and `nonconformance_relation_history` refuse deleting a row and any update other than its one removal, and the first also refuses a row whose link is person-level (patient, research participant or donor). It rewrites no existing row; reversing it is refused while either table holds a row. No new setting or environment variable. Changes are recorded as the change events `nonconformance.record_linked` and `nonconformance.record_unlinked` on the nonconformance, and `nonconformance.relation_added` and `nonconformance.relation_removed` on both nonconformances, whose values hold ids and codes only (the row, the link's id, its record type and the role; or the row, both records and the kind), never an identifier or a label; a removal keeps its reason. A link created from a nonconformance records `external_link.created` on the link, as one created from a ticket does. The Record impact form's text field is now labelled What was reviewed and the conclusion; text already written is unchanged. New routes under `quality/nonconformances/<id>/`: `records/new/`, `records/<id>/remove/`, `related/new/` and `related/<id>/remove/`. At its next reset the demonstration seed links accession ACC-TEST-000301 to NC-000001, order ORD-TEST-000042 (the link a seeded ticket carries) to NC-000002 and report RPT-TEST-000210 to NC-000003, and links NC-000002 and NC-000003 as related.
