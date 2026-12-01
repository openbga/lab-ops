---
date: 2026-12-01
type: added
impact: high
title: Control procedures, policies and forms with approved versions
area: Controlled documents
link: documents:list
highlight: true
---
Upload each version as a file, have it signed by the staff you name to approve its type, and let everyone read the version in effect.

## Technical notes

A new optional module, Controlled documents (`documents`), starts switched off like every module: an upgraded laboratory sees no change until an administrator switches it on in the laboratory profile. Its pages are under `/documents/`. Migration `accounts.0014_document_approver_capabilities` adds four capabilities, "Can approve procedures", "Can approve policies", "Can approve forms" and "Can approve external documents" (`approve_procedures`, `approve_policies`, `approve_forms`, `approve_external_documents`), granted to nobody, so no version can be approved until a superuser gives one to a person or a role group; each counts only with a laboratory role and can have a last day like the other capabilities. Reversing it deletes the permissions with their grants. Migration `core.0012_signoff_and_director` adds the table `core_signoff` (one person's signature on one record, with the exact signed content and its SHA-256 checksum), whose trigger `sign_off_immutable` refuses `UPDATE` and `DELETE` (core's `prevent_record_mutation`), and allows a third laboratory contact, the laboratory director (`director`), without writing a row; reversing it is refused while a sign-off or a director is recorded. Migration `documents.0001_initial` adds the tables `documents_document`, `documents_version` and `documents_versionfile` (a version's bytes), with triggers that refuse deleting any of their rows, changing a document's number or type or its retirement once set, changing a version's file, label, change summary or uploader, changing a withdrawn version, moving a version back a step, changing a step once recorded and changing a file's bytes; reversing it is refused while a document exists. None of the three rewrites an existing row. No new setting or environment variable: a version's file goes through the attachment inspection and its limits (`ATTACHMENT_MAX_FILE_BYTES`). Changes are recorded as the change events `document.created`, `document.edited`, `document.retired`, `document.version_added`, `document.version_submitted`, `document.version_approved`, `document.version_withdrawn` and `document.version_scheduled`; no notice is sent. At its next reset the demonstration seed switches the module on, names a laboratory director, gives `demo_technical` the four capabilities, recorded as `account.capability_granted`, and adds five synthetic documents; the sign-in page's lines for `demo_supervisor` and `demo_technical` say so.
