from django.apps import AppConfig


class DocumentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "documents"
    verbose_name = "Controlled documents"

    def ready(self):
        from . import reading

        reading.connect()  # a role given asks its holder to read the documents assigned to it
