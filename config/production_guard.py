"""فحوص تُشغَّل عند تحميل إعداد الإنتاج. الاختبار يستدعيها دون تشغيل الموقع."""

from django.core.exceptions import ImproperlyConfigured

STRONG_HASHERS = (
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
)
WEAK_MARKERS = ("MD5", "Unsalted", "SHA1PasswordHasher")
INSECURE_KEYS = {
    "changeme",
    "change-me",
    "secret",
    "password",
    "insecure",
    "your-secret-key",
}


def assert_production_settings(*, debug, secret_key, password_hashers):
    if debug:
        raise ImproperlyConfigured("وضع الإنتاج يرفض DEBUG=True.")
    value = (secret_key or "").strip()
    lowered = value.lower()
    if (
        not value
        or lowered in INSECURE_KEYS
        or lowered.startswith("django-insecure")
        or "changeme" in lowered
        or len(value) < 50
    ):
        raise ImproperlyConfigured("DJANGO_SECRET_KEY ناقص أو قيمة افتراضية غير آمنة.")
    if not password_hashers:
        raise ImproperlyConfigured("تجزئة كلمة المرور غير محددة.")
    for hasher in password_hashers:
        if any(marker in hasher for marker in WEAK_MARKERS):
            raise ImproperlyConfigured("وضع الإنتاج يرفض تجزئة ضعيفة لكلمة المرور.")
    if password_hashers[0] not in STRONG_HASHERS:
        raise ImproperlyConfigured("وضع الإنتاج يلزم تجزئة PBKDF2 أو Argon2 أو bcrypt.")
