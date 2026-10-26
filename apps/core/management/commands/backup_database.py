"""ينسخ قاعدة البيانات والمرفقات إلى backups/ ويحذف ما زاد على 14 يومًا."""

from django.core.management.base import BaseCommand, CommandError

from apps.core.backup import BackupError, create_backup


class Command(BaseCommand):
    help = "ينسخ PostgreSQL بأداة pg_dump، أو ينسخ ملف SQLite، مع المرفقات، ويبقي آخر 14 يومًا."

    def add_arguments(self, parser):
        parser.add_argument("--directory", default="", help="مجلد النسخ. الافتراضي backups/ داخل المشروع.")

    def handle(self, *args, **options):
        try:
            archive = create_backup(options["directory"] or None)
        except BackupError as exc:
            raise CommandError(exc.message) from exc
        self.stdout.write(self.style.SUCCESS(str(archive)))
