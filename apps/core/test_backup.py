"""نسخ القاعدة: المجلد، التدوير، وSQLite وPostgreSQL."""

import zipfile
from datetime import timedelta
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.academics.models import AuditLog
from apps.core.backup import BackupError, create_backup, prune_backups


class BackupTests(TestCase):
    def test_sqlite_backup_creates_directory_keeps_attachment_and_prunes(self):
        root = Path(self._dir())
        nested = root / "nested" / "copies"
        source = root / "school.sqlite3"
        source.write_bytes(b"sqlite-bytes")
        private = root / "notes"
        private.mkdir()
        (private / "file.txt").write_text("attachment-row", encoding="utf-8")
        old = nested / "sunflower-20000101-010101.zip"
        nested.mkdir(parents=True)
        old.write_bytes(b"old")
        kept = nested / "sunflower-20990101-010101.zip"
        kept.write_bytes(b"future")
        archive = create_backup(
            directory=nested,
            database={"ENGINE": "django.db.backends.sqlite3", "NAME": str(source)},
            attachment_roots=[private],
        )
        self.assertTrue(nested.is_dir())
        self.assertTrue(archive.is_file())
        self.assertGreater(archive.stat().st_size, 0)
        self.assertFalse(old.exists())
        self.assertTrue(kept.exists())
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            self.assertIn("database.dump", names)
            self.assertTrue(any(name.endswith("file.txt") for name in names))
            self.assertEqual(bundle.read("database.dump"), b"sqlite-bytes")
        row = AuditLog.objects.get(action="backup_database")
        self.assertEqual(row.new_value["size"], archive.stat().st_size)
        self.assertIn(archive.name, row.new_value["path"])
        self.assertIn("sunflower-20000101-010101.zip", row.new_value["removed"])

    def test_rotation_drops_only_backups_older_than_fourteen_days(self):
        root = Path(self._dir())
        today = timezone.localdate()
        recent = root / f"sunflower-{(today - timedelta(days=14)).strftime('%Y%m%d')}-120000.zip"
        stale = root / f"sunflower-{(today - timedelta(days=15)).strftime('%Y%m%d')}-120000.zip"
        other = root / "notes.txt"
        recent.write_bytes(b"keep")
        stale.write_bytes(b"drop")
        other.write_text("leave", encoding="utf-8")
        removed = prune_backups(root, today=today)
        self.assertEqual(removed, [stale.name])
        self.assertTrue(recent.exists())
        self.assertFalse(stale.exists())
        self.assertTrue(other.exists())

    def test_missing_sqlite_is_audited(self):
        root = Path(self._dir())
        with self.assertRaises(BackupError):
            create_backup(
                directory=root,
                database={"ENGINE": "django.db.backends.sqlite3", "NAME": str(root / "missing.sqlite3")},
                attachment_roots=[],
            )
        self.assertFalse(list(root.glob("sunflower-*.zip")))
        row = AuditLog.objects.get(action="backup_failed")
        self.assertIn("SQLite", row.new_value["error"])

    def test_postgres_command_writes_a_dump(self):
        root = Path(self._dir())
        call_command("backup_database", directory=str(root))
        archives = list(root.glob("sunflower-*.zip"))
        self.assertEqual(len(archives), 1)
        with zipfile.ZipFile(archives[0]) as bundle:
            self.assertIn("database.dump", bundle.namelist())
            self.assertGreater(len(bundle.read("database.dump")), 0)
        self.assertTrue(AuditLog.objects.filter(action="backup_database").exists())

    def _dir(self):
        import tempfile

        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        return holder.name
