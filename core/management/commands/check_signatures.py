"""Check stored signature checksums and report discrepancies by row ID."""

from django.core.management.base import BaseCommand, CommandError

from core.signature_integrity import DEFAULT_TIMEOUT, PROBLEMS, scan_signatures


class Command(BaseCommand):
    help = (
        "Check sign-offs and audit and access reviews, including in disabled modules. "
        "Exit with an error when a checksum disagrees or the check cannot finish."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--timeout",
            type=int,
            default=DEFAULT_TIMEOUT,
            metavar="SECONDS",
            help=f"Time limit for the scan, in seconds (default {DEFAULT_TIMEOUT}).",
        )

    def handle(self, *args, timeout=DEFAULT_TIMEOUT, **options):
        if timeout < 1:
            raise CommandError("The check time limit must be at least one second.")
        result = scan_signatures(timeout=timeout)
        self.stdout.write(f"Finished at {result.finished_at.isoformat()}.")
        for group in result.groups.values():
            unit = "discrepancy" if group.mismatches == 1 else "discrepancies"
            self.stdout.write(f"{group.label}: {group.checked} checked, {group.mismatches} {unit}.")
            if group.mismatch_ids:
                ids = ", ".join(map(str, group.mismatch_ids))
                extra = group.mismatches - len(group.mismatch_ids)
                self.stdout.write(f"  Row IDs: {ids}" + (f" ({extra} more)." if extra else "."))
        if result.problem:
            raise CommandError(f"Incomplete signature check. {PROBLEMS[result.problem]}")
        if result.mismatches:
            raise CommandError("Signature discrepancies found.")
