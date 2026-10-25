"""يرسل بريد التذكير المستحق. الأمر نفسه لا يكرر القسط إذا أُعيد تشغيله."""

from django.core.management.base import BaseCommand

from apps.finance.reminders import send_scheduled_emails


class Command(BaseCommand):
    help = "يرسل رسائل البريد قبل استحقاق القسط وبعده عندما تكون القناة مفعّلة."

    def handle(self, *args, **options):
        count = send_scheduled_emails()
        self.stdout.write(f"أُرسل {count}")
