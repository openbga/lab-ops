import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
from core.encryption_maintenance import require_current_key

application = get_wsgi_application()
require_current_key()
