"""مدخل WSGI الذي يستخدمه خادم النشر (مثل gunicorn أو waitress)."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

application = get_wsgi_application()
app = application
