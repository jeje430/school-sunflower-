"""إعداد الإنتاج يرفض التصحيح الظاهر والتجزئة الضعيفة."""

from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.production_guard import assert_production_settings

PBKDF2 = "django.contrib.auth.hashers.PBKDF2PasswordHasher"
ARGON2 = "django.contrib.auth.hashers.Argon2PasswordHasher"
BCRYPT = "django.contrib.auth.hashers.BCryptSHA256PasswordHasher"
SECRET = "p" * 50


class ProductionSettingsTests(SimpleTestCase):
    def test_production_source_locks_debug_and_headers(self):
        text = Path(settings.BASE_DIR, "config", "settings", "production.py").read_text(encoding="utf-8")
        self.assertIn("DEBUG = False", text)
        self.assertIn("assert_production_settings(", text)
        for line in (
            "SECURE_BROWSER_XSS_FILTER = True",
            'X_FRAME_OPTIONS = "DENY"',
            "SECURE_CONTENT_TYPE_NOSNIFF = True",
            "CSRF_COOKIE_SECURE = True",
            "SESSION_COOKIE_SECURE = True",
            'DJANGO_SECURE_SSL_REDIRECT',
        ):
            self.assertIn(line, text)
        self.assertNotIn("MD5PasswordHasher", text)

    def test_debug_true_and_weak_hasher_and_insecure_secret_are_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_production_settings(debug=True, secret_key=SECRET, password_hashers=[PBKDF2])
        for hasher in (
            "django.contrib.auth.hashers.MD5PasswordHasher",
            "django.contrib.auth.hashers.UnsaltedSHA1PasswordHasher",
            "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
        ):
            with self.assertRaises(ImproperlyConfigured):
                assert_production_settings(debug=False, secret_key=SECRET, password_hashers=[hasher])
        for secret in ("", "changeme", "django-insecure-demo", "x" * 20):
            with self.assertRaises(ImproperlyConfigured):
                assert_production_settings(debug=False, secret_key=secret, password_hashers=[PBKDF2])
        for hasher in (PBKDF2, ARGON2, BCRYPT):
            assert_production_settings(debug=False, secret_key=SECRET, password_hashers=[hasher])
