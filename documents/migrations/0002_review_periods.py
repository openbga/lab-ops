import django.db.models.deletion
from django.db import migrations, models

# Periodic review of controlled documents: an optional review period on each document, and the
# signed reviews of the version in effect. The database refuses to change or delete a review, and
# accepts one only for a version of its document, of a document not retired, that was in effect on
# the review's day, with a sign-off of that version meaning Reviewed whose signed outcome and note
# are the review's. reset_demo empties the table with TRUNCATE, which row triggers do not see.
SQL = """
CREATE FUNCTION documents_review_guard() RETURNS trigger AS $$
BEGIN
  IF NOT EXISTS (
       SELECT 1 FROM documents_version v
       JOIN documents_document d ON d.id = v.document_id
       WHERE v.id = NEW.version_id AND v.document_id = NEW.document_id
         AND d.retired_on IS NULL
         AND v.state = 'approved' AND v.effective_from IS NOT NULL
         AND v.effective_from <= NEW.reviewed_on
         AND (v.retired_on IS NULL OR v.retired_on > NEW.reviewed_on)) THEN
    RAISE EXCEPTION 'A review is of the version of its document in effect on its day';
  END IF;
  IF NOT EXISTS (
       SELECT 1 FROM core_signoff s
       WHERE s.id = NEW.sign_off_id AND s.record_type = 'documents.version'
         AND s.record_id = NEW.version_id AND s.meaning = 'reviewed'
         AND json_typeof(s.content::json -> 'record' -> 'review') = 'object'
         AND s.content::json -> 'record' -> 'review' ->> 'outcome' = NEW.outcome
         AND s.content::json -> 'record' -> 'review' ->> 'note' = NEW.note) THEN
    RAISE EXCEPTION 'A review is signed for its version as reviewed, with its outcome and note';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER document_review_insert BEFORE INSERT ON documents_review
FOR EACH ROW EXECUTE FUNCTION documents_review_guard();
CREATE TRIGGER document_review_immutable BEFORE UPDATE OR DELETE ON documents_review
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
# Reversing it would drop the reviews and the review periods: refused while any exists.
REVERSE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM documents_review)
     OR EXISTS (SELECT 1 FROM documents_document WHERE review_months IS NOT NULL) THEN
    RAISE EXCEPTION 'Document reviews or review periods exist: migration documents 0002 cannot be reversed';
  END IF;
END
$$;
DROP TRIGGER document_review_immutable ON documents_review;
DROP TRIGGER document_review_insert ON documents_review;
DROP FUNCTION documents_review_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0012_signoff_and_director"),
        ("documents", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="document",
            name="review_months",
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, verbose_name="review period"
            ),
        ),
        migrations.AddConstraint(
            model_name="document",
            constraint=models.CheckConstraint(
                condition=models.Q(("review_months__isnull", True))
                | models.Q(("review_months__gte", 1), ("review_months__lte", 60)),
                name="document_review_months",
            ),
        ),
        migrations.CreateModel(
            name="Review",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("no_change", "No change needed"),
                            ("revision_needed", "Revision needed"),
                        ],
                        max_length=20,
                    ),
                ),
                ("note", models.TextField(blank=True, max_length=2000)),
                ("reviewed_on", models.DateField()),
                (
                    "document",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reviews",
                        to="documents.document",
                    ),
                ),
                (
                    "sign_off",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.signoff",
                    ),
                ),
                (
                    "version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reviews",
                        to="documents.version",
                    ),
                ),
            ],
            options={
                "verbose_name": "document review",
                "ordering": ["document", "pk"],
                "indexes": [
                    models.Index(
                        fields=["version", "outcome", "reviewed_on"], name="document_review_ver"
                    )
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("outcome__in", ["no_change", "revision_needed"])),
                        name="document_review_outcome",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("outcome", "no_change")) | ~models.Q(("note", "")),
                        name="document_review_revision_noted",
                    ),
                ],
            },
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
