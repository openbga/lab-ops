"""Verify stored audit seals and optionally check or export a signed checkpoint."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.audit_seals import CHECKPOINT_LIMIT, verify


class Command(BaseCommand):
    help = (
        "Verify audit seals without writing to the database. Exit with an error if "
        "verification fails. A signed checkpoint retained outside the database can show "
        "whether an earlier seal is missing or has changed."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--checkpoint",
            metavar="PATH",
            help="Verify against an independently retained signed checkpoint.",
        )
        parser.add_argument(
            "--write-checkpoint",
            metavar="PATH",
            help="Write a signed checkpoint for the latest verified seal to a new file.",
        )

    def handle(self, *args, checkpoint=None, write_checkpoint=None, **options):
        anchor = _read_checkpoint(checkpoint) if checkpoint is not None else None
        result = verify(checkpoint=anchor)
        if not result.ok:
            raise CommandError(f"Audit seal verification failed. {result.problem}")

        if result.latest is None:
            self.stdout.write("No audit seals have been recorded.")
        else:
            seals = "seal" if result.seals == 1 else "seals"
            records = "record" if result.records == 1 else "records"
            self.stdout.write(
                f"Verified {result.seals} {seals} covering {result.records} audit {records}."
            )
            self.stdout.write(
                f"Latest seal {result.latest.pk} was recorded at "
                f"{result.latest.sealed_at.isoformat()}."
            )
        self.stdout.write(f"Audit records awaiting a seal total {result.pending}.")
        if anchor is not None:
            self.stdout.write("Verified the supplied checkpoint.")
        if write_checkpoint is not None:
            if result.latest is None:
                raise CommandError("A checkpoint requires at least one verified audit seal.")
            _write_checkpoint(write_checkpoint, result.checkpoint())
            self.stdout.write("Wrote a signed checkpoint for the latest verified seal.")


def _read_checkpoint(path):
    try:
        with Path(path).open("rb") as stream:
            contents = stream.read(CHECKPOINT_LIMIT + 2)
        checkpoint = contents.decode("ascii").removesuffix("\n")
    except OSError, ValueError:
        raise CommandError("Could not read the signed audit seal checkpoint.") from None
    if not checkpoint or len(checkpoint) > CHECKPOINT_LIMIT:
        raise CommandError("Invalid signed audit seal checkpoint.")
    return checkpoint


def _write_checkpoint(path, checkpoint):
    try:
        with Path(path).open("xb") as stream:
            stream.write((checkpoint + "\n").encode("ascii"))
    except FileExistsError:
        raise CommandError("The checkpoint file already exists. Choose a new file.") from None
    except OSError, ValueError:
        raise CommandError("Could not write the signed audit seal checkpoint.") from None
