"""إعدادات مشتركة بين التجربة والنشر.

الأسرار (المفتاح، قاعدة البيانات، الإيميل) تُقرأ من ملف .env
ولا تُكتب داخل هذا الملف.
"""

import os
from pathlib import Path
from urllib.parse import unquote, urlparse
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

# جذر المشروع: sunflower/ (فوق مجلد config)
BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_dotenv(BASE_DIR / ".env")


def _required(name):
    """تقرأ متغيرًا إجباريًا من البيئة وتوقف التشغيل إذا كان ناقصًا."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"المتغير {name} ناقص في ملف .env")
    return value


# مفتاح توقيع الجلسات. تغييره بعد النشر يُخرج كل المستخدمين.
SECRET_KEY = _required("DJANGO_SECRET_KEY")

# المضيفون المسموح لهم بفتح الموقع. على الدومين الحقيقي نضع اسم الدومين هنا.
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]

# اسم احتياطي إذا تعذّرت قراءة صف بيانات المدرسة. الشاشة هي المصدر.
SCHOOL_NAME = os.environ.get("SCHOOL_NAME", "مدرسة دوار الشمس").strip() or "مدرسة دوار الشمس"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # تطبيقات المدرسة. الحسابات أولًا لأن نموذج المستخدم مخصص.
    "apps.accounts",
    "apps.core",
    "apps.students",
    "apps.finance",
    "apps.academics",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "apps.accounts.middleware.SplitSessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.academics.middleware.SchoolTimezoneMiddleware",
    "apps.accounts.middleware.AccessMiddleware",
    "apps.accounts.middleware.LastSeenMiddleware",
    "apps.accounts.middleware.DatabaseRoleMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # يوفّر {{ school_name }} لكل الصفحات
                "apps.core.context_processors.school",
                "apps.core.context_processors.customization",
                # يخفي عناصر القائمة التي لا يملك الدور تبويبًا فيها
                "apps.core.context_processors.navigation",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# PostgreSQL من البداية حتى لا ننتقل لاحقًا من SQLite مع بيانات حقيقية.
#كنت مدايرته ب اس كيو الا ولكن توا درته ب قاعدة فراكل و محلي و
DATABASE_URL = (
    os.environ.get("DATABASE_URL_UNPOOLED") or os.environ.get("DATABASE_URL") or ""
).strip()

if DATABASE_URL:
    # قاعدة خارجية (Neon على Vercel)
    _db = urlparse(DATABASE_URL)
    _db_options = {"sslmode": "require", "connect_timeout": 10}
    if _db.hostname and _db.hostname.startswith("ep-") and ".neon.tech" in _db.hostname:
        _db_options["options"] = f"endpoint={_db.hostname.split('.')[0]}"
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": _db.path.lstrip("/"),
            "USER": unquote(_db.username or ""),
            "PASSWORD": unquote(_db.password or ""),
            "HOST": _db.hostname,
            "PORT": _db.port or 5432,
            "CONN_MAX_AGE": 0,
            "OPTIONS": _db_options,
        }
    }
else:
    # جهازك المحلي، زي قبل
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": _required("POSTGRES_DB"),
            "USER": _required("POSTGRES_USER"),
            "PASSWORD": _required("POSTGRES_PASSWORD"),
            "HOST": os.environ.get("POSTGRES_HOST", "localhost").strip() or "localhost",
            "PORT": os.environ.get("POSTGRES_PORT", "5432").strip() or "5432",
            "CONN_MAX_AGE": 60,
            "OPTIONS": {"connect_timeout": 5},
        }
    }

# نموذج المستخدم المخصص. يجب أن يبقى ثابتًا قبل أول migrate.
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 6},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "apps.accounts.security.SchoolPasswordValidator"},
]

# واجهة عربية ومنطقة زمنية ليبيا. إذا كانت المدرسة في بلد آخر نغيّر المنطقة فقط.
LANGUAGE_CODE = "ar"
TIME_ZONE = "Africa/Tripoli"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
# مجلد يجمع فيه collectstatic ملفات الواجهة عند النشر.
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = True
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}
# الشعار العام فقط. المرفقات وصور الطلاب والختم خارج هذا المجلد.
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
PRIVATE_MEDIA_ROOT = BASE_DIR / "private"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# الإيميل من البيئة. في التجربة الخلفية هي الطرفية، وعند الربط الحقيقي نغيّر .env فقط.
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587") or "587")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "true").lower() == "true"
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "noreply@localhost")

# الدخول من البطاقة العربية، وبعد النجاح صفحة ترحيب إلى أن تُبنى لوحة التحكم.
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:welcome"

# ثلاثون دقيقة بلا طلب تُنهي الجلسة، وكل تنقّل يمدّدها.
SESSION_COOKIE_AGE = 1800
SESSION_SAVE_EVERY_REQUEST = True

# إعدادات CSRF للمنافذ المحلية
CSRF_TRUSTED_ORIGINS = [
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:8001",
    "http://localhost:8001",
    "https://*.vercel.app",
]
CSRF_FAILURE_VIEW = "apps.core.views.csrf_failure"
# تعطيل الفحص الصارم لملفات الـ CSS ليعمل الموقع فوراً
WHITENOISE_MANIFEST_STRICT = False
STATICFILES_STORAGE = "whitenoise.storage.CompressedStaticFilesStorage"
