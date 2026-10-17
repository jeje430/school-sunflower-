#!/usr/bin/env python
"""نقطة تشغيل أوامر Django (migrate، runserver، وأوامر الإدارة)."""

import os
import sys


def main():
    # وضع التجربة هو الافتراضي حتى نجهّز ملف الإنتاج على الخادم.
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "تعذّر استيراد Django. ثبّت المتطلبات داخل البيئة .venv أولًا."
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
