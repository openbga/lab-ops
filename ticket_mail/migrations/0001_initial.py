import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("clients", "0009_countries"),
        ("desk", "0010_ticket_locations"),
        ("jobs", "0003_signature_check_state"),
        ("taxonomy", "0002_ticket_terminology"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Delivery",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("contact_revision", models.PositiveIntegerField()),
                ("address_digest", models.CharField(max_length=64)),
                ("message_id", models.CharField(max_length=255, unique=True)),
                ("reference", models.UUIDField(default=uuid.uuid4, unique=True)),
                (
                    "contact",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.clientcontact",
                    ),
                ),
                (
                    "entry",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="desk.requestentry",
                    ),
                ),
                (
                    "notice",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="jobs.notice",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="HeldMessage",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sender", models.CharField(blank=True, max_length=320)),
                ("subject", models.CharField(blank=True, max_length=998)),
                ("body", models.TextField(blank=True)),
                ("verified", models.BooleanField()),
                ("thread_reference", models.UUIDField(null=True)),
                ("can_release", models.BooleanField(default=False)),
                ("contact_revision", models.PositiveIntegerField(null=True)),
                (
                    "category",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="taxonomy.requestcategory",
                    ),
                ),
                (
                    "contact",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.clientcontact",
                    ),
                ),
                (
                    "site",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.clientsite",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="HeldFile",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("name", models.CharField(max_length=255)),
                ("content", models.BinaryField()),
                (
                    "message",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="files",
                        to="ticket_mail.heldmessage",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="Receipt",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("fingerprint", models.CharField(max_length=64, unique=True)),
                ("received_at", models.DateTimeField(auto_now_add=True)),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("delivered", "Delivered"),
                            ("held", "Held"),
                            ("ignored", "Ignored"),
                        ],
                        max_length=10,
                    ),
                ),
                ("reason", models.CharField(blank=True, max_length=60)),
                (
                    "ticket",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="desk.servicerequest",
                    ),
                ),
            ],
        ),
        migrations.AddField(
            model_name="heldmessage",
            name="receipt",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT, to="ticket_mail.receipt"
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
                ("decided_at", models.DateTimeField(auto_now_add=True)),
                ("reason", models.TextField()),
                (
                    "message",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="review",
                        to="ticket_mail.heldmessage",
                    ),
                ),
                (
                    "reviewer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "ticket",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="desk.servicerequest",
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name="Mailbox",
            fields=[
                (
                    "id",
                    models.PositiveSmallIntegerField(
                        default=1, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("enabled", models.BooleanField(default=False)),
                ("revision", models.PositiveIntegerField(default=0)),
                (
                    "actor",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "category",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="taxonomy.requestcategory",
                    ),
                ),
                (
                    "text_categories",
                    models.ManyToManyField(related_name="+", to="taxonomy.requestcategory"),
                ),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(condition=models.Q(("pk", 1)), name="mailbox_singleton"),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("enabled", False),
                            models.Q(("actor__isnull", False), ("category__isnull", False)),
                            _connector="OR",
                        ),
                        name="enabled_mailbox_has_actor_and_category",
                    ),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="receipt",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("outcome", "delivered"), ("ticket__isnull", False)),
                    models.Q(("outcome__in", ["held", "ignored"]), ("ticket__isnull", True)),
                    _connector="OR",
                ),
                name="mail_receipt_ticket",
            ),
        ),
        migrations.AddConstraint(
            model_name="heldmessage",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("can_release", False),
                    models.Q(
                        ("contact__isnull", False),
                        ("contact_revision__isnull", False),
                        models.Q(
                            ("thread_reference__isnull", False),
                            ("category__isnull", False),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="held_mail_has_destination",
            ),
        ),
        migrations.AddConstraint(
            model_name="review",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason", ""), _negated=True), name="mail_review_explanation"
            ),
        ),
        migrations.RunSQL(
            """
            CREATE TRIGGER ticket_mail_delivery_history BEFORE UPDATE OR DELETE ON ticket_mail_delivery
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER ticket_mail_receipt_history BEFORE UPDATE OR DELETE ON ticket_mail_receipt
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER ticket_mail_heldmessage_history BEFORE UPDATE OR DELETE ON ticket_mail_heldmessage
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER ticket_mail_heldfile_history BEFORE UPDATE OR DELETE ON ticket_mail_heldfile
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            CREATE TRIGGER ticket_mail_review_history BEFORE UPDATE OR DELETE ON ticket_mail_review
            FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
            """,
            """
            LOCK TABLE ticket_mail_mailbox, ticket_mail_receipt, ticket_mail_delivery
                IN ACCESS EXCLUSIVE MODE;
            DO $$
            BEGIN
              IF EXISTS (SELECT FROM ticket_mail_mailbox)
                 OR EXISTS (SELECT FROM ticket_mail_receipt)
                 OR EXISTS (SELECT FROM ticket_mail_delivery) THEN
                RAISE EXCEPTION 'Cannot discard saved ticket email settings or history';
              END IF;
            END $$;
            DROP TRIGGER ticket_mail_delivery_history ON ticket_mail_delivery;
            DROP TRIGGER ticket_mail_receipt_history ON ticket_mail_receipt;
            DROP TRIGGER ticket_mail_heldmessage_history ON ticket_mail_heldmessage;
            DROP TRIGGER ticket_mail_heldfile_history ON ticket_mail_heldfile;
            DROP TRIGGER ticket_mail_review_history ON ticket_mail_review;
            """,
        ),
    ]
