---
date: 2026-12-12
type: added
impact: high
title: Field encryption for sign-in and ticket data
area: Security settings
---
Deployments can encrypt authenticator secrets, recovery-code data, person-level link keys, and
saved ticket form answers and correction notes.

## Technical notes

Set `DATA_ENCRYPTION_KEYS` to activate protection. Migration `core.0020_data_encryption` converts
existing values if a key is configured. Use `rotate_data_key` to activate after migration or to
rotate keys. Follow the offline activation, rotation and recovery procedures in the operations
guide.
