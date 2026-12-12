"""Check the live history protections without modifying the database."""

from django.core.management.base import BaseCommand, CommandError

from core.history_integrity import check_history


class Command(BaseCommand):
    help = (
        "Check PostgreSQL history triggers, including those for disabled modules. "
        "Exit with an error if protections are missing, inactive or cannot be checked."
    )

    def handle(self, *args, **options):
        result = check_history()
        if result.passed:
            return f"All {result.expected} expected history triggers are present and enabled."
        if result.unavailable:
            raise CommandError("Could not read the PostgreSQL history triggers.")
        for table, name, problem in result.problems:
            self.stderr.write(f"{problem}: {name} on {table}.")
        raise CommandError("History trigger check failed.")
