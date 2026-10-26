"""وضع التجربة على هذا الجهاز: أخطاء ظاهرة، وإيميل يطبع في الطرفية."""

import os
import sys

from .base import *  # noqa: F403

# يظهر تفاصيل الخطأ للمطور فقط. لا يُستخدم هذا الملف على الدومين الحقيقي.
DEBUG = True

# قاعدة بيانات التجربة. لا تساوي قاعدة المدرسة في .env.
DEMO_DATABASE_NAME = "sunflower_demo"

# SUNFLOWER_USE_DEMO=1 يحوّل هذا التشغيل فقط إلى قاعدة التجربة، بلا تعديل .env.
if os.environ.get("SUNFLOWER_USE_DEMO") == "1":
    _school_db = DATABASES["default"]["NAME"]  # noqa: F405
    if _school_db != DEMO_DATABASE_NAME:
        if _school_db.endswith("_demo"):
            raise ImproperlyConfigured(  # noqa: F405
                "SUNFLOWER_USE_DEMO لا يبدّل قاعدة اسمها ينتهي بـ _demo. أبقِ POSTGRES_DB على قاعدة المدرسة."
            )
        DATABASES["default"]["NAME"] = DEMO_DATABASE_NAME  # noqa: F405

# في التجربة نُجبر خلفية الطرفية حتى لو تغيّر ملف .env بالخطأ نحو SMTP.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# الاختبارات فقط: تجزئة سريعة، واتصال لا يبقى مفتوحًا بين العمليات.
if "test" in sys.argv:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    DATABASES["default"]["CONN_MAX_AGE"] = 0  # noqa: F405

TEST_RUNNER = "config.testrunner.SunflowerRunner"
