"""يفرغ قاعدة التجربة بإسقاطها وإعادة إنشائها. لا يلمس قاعدة المدرسة."""

from django.core.management.base import BaseCommand

from apps.core.demo_db import (
    migrate_demo,
    recreate_demo_database,
    report_school_unchanged,
    require_development,
    school_counts,
    spawn_against_demo,
)


class Command(BaseCommand):
    help = "يحذف قاعدة sunflower_demo ويعيد إنشاءها فارغة بعد التهجير. قاعدة المدرسة تبقى."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="للاستخدام الداخلي بعد التحويل إلى قاعدة التجربة.")

    def handle(self, *args, **options):
        require_development()
        if options["apply"]:
            migrate_demo()
            self.stdout.write(self.style.SUCCESS("قاعدة التجربة فارغة وجاهزة."))
            return
        before = school_counts()
        recreate_demo_database()
        spawn_against_demo("reset_demo")
        self.stdout.write(self.style.SUCCESS(report_school_unchanged(before)))
