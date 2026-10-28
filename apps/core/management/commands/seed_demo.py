"""يملأ قاعدة التجربة فقط. قاعدة المدرسة في .env لا تُمس."""

from django.core.management.base import BaseCommand

from apps.core.demo_db import (
    ensure_demo_database,
    load_demo_data,
    migrate_demo,
    report_school_unchanged,
    require_development,
    school_counts,
    spawn_against_demo,
)


class Command(BaseCommand):
    help = "ينشئ قاعدة sunflower_demo ويملأها ببيانات عرض. لا يكتب في قاعدة المدرسة."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="للاستخدام الداخلي بعد التحويل إلى قاعدة التجربة.")

    def handle(self, *args, **options):
        require_development()
        if options["apply"]:
            migrate_demo()
            summary = load_demo_data()
            self.stdout.write(self.style.SUCCESS("امتلأت قاعدة التجربة."))
            self.stdout.write(
                f"السنة {summary['year']}: عائلات {summary['families']}، طلاب {summary['students']}، "
                f"دفعات {summary['payments']}، إيصالات {summary['receipts']}، حضور {summary['attendance']}، "
                f"درجات {summary['marks']}، إسناد {summary['assignments']}."
            )
            self.stdout.write(
                f"متأخرة: عائلة {summary['overdue_name']} — {summary['overdue_amount']} د.ل."
            )
            self.stdout.write(
                f"صك بانتظار التحصيل: عائلة {summary['cheque_name']} — {summary['pending']} د.ل."
            )
            self.stdout.write("")
            self.stdout.write(self.style.SUCCESS("حسابات الدخول (بريد + رمز):"))
            for label, email, code in summary["accounts"]:
                self.stdout.write(f"  {label}: {email} / {code}")
            self.stdout.write("")
            self.stdout.write("الرموز تُعرض هذه المرة فقط. الدخول بالبريد والرمز، ويبقى الرمز حتى يصدر المدير رمزًا جديدًا.")
            return
        before = school_counts()
        ensure_demo_database()
        spawn_against_demo("seed_demo")
        self.stdout.write(self.style.SUCCESS(report_school_unchanged(before)))
