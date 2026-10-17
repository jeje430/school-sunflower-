"""ينشئ مدير التجربة من ملف .env، بدون كتابة كلمة المرور داخل الكود."""

import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User


class Command(BaseCommand):
    help = "ينشئ حساب المدير الأول للتجربة المحلية من متغيرات DEV_ADMIN_* في ملف .env"

    def handle(self, *args, **options):
        # الأمر يرفض العمل إذا شُغّل بإعدادات الإنتاج حتى لا يُنشأ admin123 على الدومين.
        if not settings.DEBUG:
            raise CommandError("هذا الأمر للتجربة المحلية فقط، ولا يعمل في وضع الإنتاج.")

        username = os.environ.get("DEV_ADMIN_USERNAME", "").strip()
        password = os.environ.get("DEV_ADMIN_PASSWORD", "").strip()
        email = os.environ.get("DEV_ADMIN_EMAIL", "").strip()
        if not username or not password or not email:
            raise CommandError("ضع DEV_ADMIN_USERNAME و DEV_ADMIN_PASSWORD و DEV_ADMIN_EMAIL في ملف .env")

        existing = User.objects.filter(username=username).first()
        if existing:
            self.stdout.write(self.style.WARNING(f"الحساب «{username}» موجود مسبقًا. لم تُغيَّر كلمة المرور."))
            return

        User.objects.create_superuser(
            username=username,
            email=email,
            password=password,
            role=User.Role.ADMIN,
        )
        self.stdout.write(self.style.SUCCESS(f"تم إنشاء المدير «{username}»."))
