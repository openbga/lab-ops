"""Activate or rotate field encryption offline, without passing a key as an argument."""

from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from core.encryption_maintenance import convert
from core.protection import ProtectionError


class Command(BaseCommand):
    help = (
        "With writers stopped, encrypt existing fields with the first configured data key. "
        "Keep all earlier keys configured until conversion succeeds."
    )
    requires_migrations_checks = True

    def handle(self, *args, **options):
        try:
            with transaction.atomic():
                totals = convert()
        except ImproperlyConfigured as error:
            raise CommandError(str(error)) from None
        except ProtectionError:
            raise CommandError(
                "Unable to open protected fields. Check the previous keys and stored data. "
                "No changes were committed."
            ) from None
        except DatabaseError:
            raise CommandError(
                "Could not convert the database. Check the schema, stop all writers and make "
                "sure the maintenance role owns the tables. No changes were committed."
            ) from None
        for label, count in totals.items():
            self.stdout.write(f"Updated {label}: {count}")
        self.stdout.write(self.style.SUCCESS("Field encryption is current."))
