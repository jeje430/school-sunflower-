"""يبلّغ عن كل طالب يختلف مؤشر صفه عن قيد السنة الحالية."""

from django.core.management.base import BaseCommand

from apps.students.enrollment import pointer_mismatches


class Command(BaseCommand):
    help = "يقارن صف الطالب وشعبته بقيد السنة الحالية."

    def handle(self, *args, **options):
        rows = pointer_mismatches()
        if not rows:
            self.stdout.write("المؤشر يطابق قيد السنة الحالية.")
            return
        for student in rows:
            self.stdout.write(f"{student.number} {student.full_name}")
