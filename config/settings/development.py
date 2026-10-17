"""وضع التجربة على هذا الجهاز: أخطاء ظاهرة، وإيميل يطبع في الطرفية."""

from .base import *  # noqa: F403

# يظهر تفاصيل الخطأ للمطور فقط. لا يُستخدم هذا الملف على الدومين الحقيقي.
DEBUG = True

# في التجربة نُجبر خلفية الطرفية حتى لو تغيّر ملف .env بالخطأ نحو SMTP.
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
