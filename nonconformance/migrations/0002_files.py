import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

# A nonconformance's files are history: never deleted, never changed, except that a supervisor may
# withdraw one once (the three withdrawal columns, set together). Their bytes and the record of each
# download are never changed or deleted (the download records with core's prevent_record_mutation,
# migration core 0002). reset_demo empties these tables with TRUNCATE, which row triggers do not
# see.
SQL = """
CREATE FUNCTION nonconformance_file_guard() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'Nonconformance files cannot be deleted';
  END IF;
  IF OLD.withdrawn_at IS NOT NULL
     OR NEW.withdrawn_at IS NULL
     OR (NEW.id, NEW.nonconformance_id, NEW.description, NEW.original_name, NEW.extension,
         NEW.content_type, NEW.size, NEW.sha256, NEW.scan_status, NEW.added_by_id,
         NEW.added_at)
        IS DISTINCT FROM
        (OLD.id, OLD.nonconformance_id, OLD.description, OLD.original_name, OLD.extension,
         OLD.content_type, OLD.size, OLD.sha256, OLD.scan_status, OLD.added_by_id,
         OLD.added_at)
  THEN
    RAISE EXCEPTION 'Nonconformance files cannot be changed; a file can only be withdrawn once';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_file_immutable
BEFORE UPDATE OR DELETE ON nonconformance_recordfile
FOR EACH ROW EXECUTE FUNCTION nonconformance_file_guard();

CREATE FUNCTION nonconformance_file_blob_guard() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'Nonconformance file contents cannot be changed or deleted';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER nonconformance_file_blob_immutable
BEFORE UPDATE OR DELETE ON nonconformance_recordfileblob
FOR EACH ROW EXECUTE FUNCTION nonconformance_file_blob_guard();

CREATE TRIGGER nonconformance_file_download_immutable
BEFORE UPDATE OR DELETE ON nonconformance_filedownload
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
# Reversing it would drop the tables and the files in them: refused while any exists.
REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM nonconformance_recordfile) THEN
    RAISE EXCEPTION 'Nonconformance files exist: migration nonconformance 0002 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER nonconformance_file_download_immutable ON nonconformance_filedownload;
DROP TRIGGER nonconformance_file_blob_immutable ON nonconformance_recordfileblob;
DROP FUNCTION nonconformance_file_blob_guard();
DROP TRIGGER nonconformance_file_immutable ON nonconformance_recordfile;
DROP FUNCTION nonconformance_file_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("nonconformance", "0001_initial"),
        ("core", "0002_history_immutable"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RecordFile",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("description", models.CharField(max_length=200)),
                ("original_name", models.CharField(max_length=200)),
                ("extension", models.CharField(max_length=8)),
                ("content_type", models.CharField(max_length=100)),
                ("size", models.PositiveIntegerField()),
                ("sha256", models.CharField(max_length=64)),
                (
                    "scan_status",
                    models.CharField(
                        choices=[("not_scanned", "Not scanned")],
                        default="not_scanned",
                        max_length=20,
                    ),
                ),
                ("added_at", models.DateTimeField(auto_now_add=True)),
                ("withdrawn_at", models.DateTimeField(blank=True, null=True)),
                ("withdrawal_reason", models.TextField(blank=True)),
                (
                    "added_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "nonconformance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="files",
                        to="nonconformance.nonconformance",
                    ),
                ),
                (
                    "withdrawn_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "nonconformance file",
                "ordering": ["added_at", "pk"],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("size__gt", 0), ("size__lte", 52428800)),
                        name="nonconformance_file_size",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("withdrawal_reason", ""),
                                ("withdrawn_at__isnull", True),
                                ("withdrawn_by__isnull", True),
                            ),
                            models.Q(
                                ("withdrawn_at__isnull", False),
                                ("withdrawn_by__isnull", False),
                                models.Q(("withdrawal_reason", ""), _negated=True),
                            ),
                            _connector="OR",
                        ),
                        name="nonconformance_file_withdrawal_complete",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="RecordFileBlob",
            fields=[
                (
                    "file",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="blob",
                        serialize=False,
                        to="nonconformance.recordfile",
                    ),
                ),
                ("data", models.BinaryField()),
            ],
        ),
        migrations.CreateModel(
            name="FileDownload",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "occurred_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "request_ref",
                    models.CharField(blank=True, max_length=32, verbose_name="request ID"),
                ),
                (
                    "account",
                    models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.DO_NOTHING,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "file",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="downloads",
                        to="nonconformance.recordfile",
                    ),
                ),
                (
                    "nonconformance",
                    models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="nonconformance.nonconformance",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "indexes": [
                    models.Index(fields=["nonconformance", "-id"], name="nc_file_download_record")
                ],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
