---
date: 2026-12-03
type: added
impact: medium
title: Add files and linked records as evidence on a CAPA action
area: Nonconformances
link: nonconformance:capa-list
---
Keep the files and records that show a CAPA action was done on the action, where whoever verifies it reads them and the closing signs them.

## Technical notes

Migration `nonconformance.0007_capa_evidence` adds the tables `nonconformance_capaevidencefile` (an action's evidence file: description, name, type, size, SHA-256, who added it and when, and its one withdrawal with who, when and a non-blank reason), `nonconformance_capaevidencefileblob` (its bytes), `nonconformance_capaevidencedownload` (each download: account, CAPA, file, time and request ID) and `nonconformance_capaevidencelink` (a record in another system linked to an action, with one removal with who, when and a non-blank reason, and one current row per action and link). Its triggers refuse deleting a file or a linked record and any update but the one withdrawal or removal, any update or deletion of a file's bytes or of a download, and linking a link that does not exist or is person-level. The guard on `links_externalrecordlink` now also keeps the record type and person-level flag of a link a CAPA action carries or carried. Reversing the migration is refused while any evidence file or linked record exists.

Changes are recorded as `capa_action.evidence_added`, `capa_action.evidence_withdrawn`, `capa_action.record_linked` and `capa_action.record_unlinked` events on the action, with ids, sizes, checksums and codes, never a file's name, a description, a label or an identifier. Each evidence change advances the CAPA's revision. New routes under `quality/capas/<id>/`: `actions/<id>/evidence/files/new/`, `actions/<id>/evidence/records/new/`, `evidence/records/<id>/remove/`, `evidence/files/<id>/`, `evidence/files/<id>/withdraw/` and `evidence/downloads/`. Files use the same upload limits as a nonconformance's files; no new setting or environment variable.

Closing a CAPA now also signs each action's evidence: its files with size and SHA-256, withdrawn ones marked, and the records linked then. Closings of CAPAs and nonconformances now also sign each linked record's identifier scheme, so two records that share a number under different schemes stay apart. Closings signed before this release hold no evidence or schemes and still show as signed. Closing a CAPA or a nonconformance now holds the records it links and their systems until the signature commits, so an edit of a link's label or a system's name waits for it. At the demonstration's next daily reset, the first, verified action of CAPA-000001 carries a file and a linked record.
