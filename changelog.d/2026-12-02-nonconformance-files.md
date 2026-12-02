---
date: 2026-12-02
type: added
impact: medium
title: Keep photos, logs and reports on a nonconformance
area: Nonconformances
link: nonconformance:list
---
The owner or a supervisor adds files that show what happened. Every staff role downloads them, and supervisors see who downloaded each one.

## Technical notes

Migration `nonconformance.0002_files` adds three tables: `nonconformance_recordfile` (a file's description, its name for display, its type, size and SHA-256 checksum, who added it and its withdrawal), `nonconformance_recordfileblob` (its bytes) and `nonconformance_filedownload` (one row for each download sent: the account, the time by the database's clock, the record, the file and the request ID, never the file's name or content). Its triggers `nonconformance_file_immutable` and `nonconformance_file_blob_immutable` refuse deleting a file or its bytes, changing the bytes, and any change to a file other than its one withdrawal, and `nonconformance_file_download_immutable` (core's `prevent_record_mutation`) refuses `UPDATE` and `DELETE` of a download row. It rewrites no existing row; reversing it is refused while a file exists. No new setting or environment variable: files go through the attachment inspection and its limits (`ATTACHMENT_MAX_FILE_BYTES`, `ATTACHMENT_MAX_ENTRY_BYTES`, `ATTACHMENT_MAX_FILES`). Changes are recorded on the record as the change events `nonconformance.file_added` and `nonconformance.file_withdrawn`, whose values hold the file's id, size, type and checksum, never its name, description or content; a withdrawal keeps its reason, which may name the file. Download rows are not access records: supervisors read them on the record's Who downloaded its files page, and the Audit review workspace does not list them. At its next reset the demonstration seed adds one synthetic temperature log (PDF), added by `demo_technical`, to the specimen refrigerator nonconformance.
