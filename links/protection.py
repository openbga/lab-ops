"""Protect person keys while retaining the existing exact and natural-key indexes."""

from django.views.decorators.debug import sensitive_variables

from core import protection

PURPOSE = "person-key"


@sensitive_variables()
def person_lookup(key):
    # Never match a digest as a raw key if the deployment has lost its keys.
    if not protection.enabled():
        return {"identifier": key, "encrypted_person_key": ""}
    return {
        "identifier": protection.digest(key, purpose=PURPOSE),
        "encrypted_person_key__gt": "",
    }


@sensitive_variables()
def reencrypt(apps, connection):
    """Called offline under the table lock, with either historical or live models."""
    if not protection.enabled():
        return 0
    link = apps.get_model("links", "ExternalRecordLink")
    rows = link._base_manager.using(connection.alias).filter(is_person=True)
    changed = 0
    for pk, identifier, encrypted in rows.values_list(
        "pk", "identifier", "encrypted_person_key"
    ).iterator():
        # A legacy identifier is opaque, even when it resembles an encryption envelope.
        key = protection.reveal(encrypted, purpose=PURPOSE) if encrypted else identifier
        digest = protection.digest(key, purpose=PURPOSE)
        if encrypted and protection.current_key(encrypted) and identifier == digest:
            continue
        rows.filter(pk=pk).update(
            identifier=digest, encrypted_person_key=protection.protect(key, purpose=PURPOSE)
        )
        changed += 1
    return changed
