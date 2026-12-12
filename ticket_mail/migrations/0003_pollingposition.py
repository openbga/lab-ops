from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("ticket_mail", "0002_mailboxitem"),
    ]

    operations = [
        migrations.CreateModel(
            name="PollingPosition",
            fields=[
                ("mailbox_key", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("after_key", models.CharField(max_length=64)),
            ],
        ),
    ]
