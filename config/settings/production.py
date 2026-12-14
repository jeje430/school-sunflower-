"""إعداد النشر على الدومين. يُفعَّل بتغيير DJANGO_SETTINGS_MODULE فقط.

لا تضع كلمات مرور هنا. كلها تبقى في بيئة الخادم أو ملف .env على الخادم.
"""

import os

from django.core.exceptions import ImproperlyConfigured

from config.production_guard import assert_production_settings

from .base import *  # noqa: F403

# الإنتاج لا يعمل وصفحات الأخطاء ظاهرة.
DEBUG = False
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
allowed = [host.strip() for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if host.strip()]
if not allowed or allowed == ["localhost"] or allowed == ["127.0.0.1"]:
    raise ImproperlyConfigured("في الإنتاج ضع الدومين الحقيقي داخل DJANGO_ALLOWED_HOSTS")

ALLOWED_HOSTS = allowed

# الجلسة وملفات الحماية تُرسل عبر HTTPS. خلف Nginx أو Traefik اجعل DJANGO_SECURE_SSL_REDIRECT=false.
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "true").lower() == "true"
SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_BROWSER_XSS_FILTER = True
X_FRAME_OPTIONS = "DENY"

# التجزئة القوية فقط. MD5 تبقى داخل أمر الاختبار في development.py.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

assert_production_settings(debug=DEBUG, secret_key=SECRET_KEY, password_hashers=PASSWORD_HASHERS)  # noqa: F405

# خلفية الإيميل الحقيقية تُحدد من .env (SMTP) عند الربط. لا نرسل الآن.
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend",
)
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}