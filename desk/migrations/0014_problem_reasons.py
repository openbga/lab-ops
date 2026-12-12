import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

SQL = """
CREATE FUNCTION desk_problem_reason_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.retired_at IS NOT NULL THEN
        RAISE EXCEPTION 'Problem reasons cannot be deleted or changed after retirement';
    END IF;
    IF NEW.id <> OLD.id OR NEW.category_id <> OLD.category_id
       OR NEW.revision <> OLD.revision + 1 THEN
        RAISE EXCEPTION 'A problem reason must keep its category and advance its revision';
    END IF;
    IF NEW.retired_at IS NOT NULL AND NEW.name IS DISTINCT FROM OLD.name THEN
        RAISE EXCEPTION 'Retirement must preserve the problem reason name';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER desk_problem_reason_history BEFORE UPDATE OR DELETE ON desk_problemreason
FOR EACH ROW EXECUTE FUNCTION desk_problem_reason_guard();

-- A ticket may keep a retired reason. An older worker changing the category
-- cannot silently carry a reason into a different category.
CREATE FUNCTION desk_ticket_reason_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.problem_reason_id = OLD.problem_reason_id
       AND NEW.category_id = OLD.category_id THEN
        RETURN NEW;
    END IF;
    PERFORM 1 FROM desk_problemreason
        WHERE id = NEW.problem_reason_id AND category_id = NEW.category_id
          AND retired_at IS NULL FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Choose an active problem reason for this category';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER desk_ticket_reason BEFORE INSERT OR UPDATE OF category_id, problem_reason_id
ON desk_servicerequest FOR EACH ROW WHEN (NEW.problem_reason_id IS NOT NULL)
EXECUTE FUNCTION desk_ticket_reason_guard();
"""
REVERSE = """
DROP TRIGGER desk_ticket_reason ON desk_servicerequest;
DROP FUNCTION desk_ticket_reason_guard();
DROP TRIGGER desk_problem_reason_history ON desk_problemreason;
DROP FUNCTION desk_problem_reason_guard();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("desk", "0013_ticket_following"),
        ("taxonomy", "0002_ticket_terminology"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ProblemReason",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=80)),
                ("revision", models.PositiveIntegerField(default=1)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("retired_at", models.DateTimeField(blank=True, null=True)),
                (
                    "category",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="problem_reasons",
                        to="taxonomy.requestcategory",
                    ),
                ),
                (
                    "updated_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["name", "pk"],
            },
        ),
        migrations.AddField(
            model_name="servicerequest",
            name="problem_reason",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tickets",
                to="desk.problemreason",
            ),
        ),
        migrations.AddConstraint(
            model_name="problemreason",
            constraint=models.UniqueConstraint(
                models.F("category"),
                django.db.models.functions.text.Upper(django.db.models.functions.text.Trim("name")),
                name="desk_problem_reason_name",
                violation_error_message="This category already has a problem reason with this name, including retired reasons.",
            ),
        ),
        migrations.RunSQL(SQL, REVERSE),
    ]
