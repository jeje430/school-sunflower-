"""نسخ قاعدة البيانات والمرفقات. الأسرار لا تُكتب في سجل الأثر."""

import os
import re
import shutil
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from apps.academics.audit import write_audit

KEEP_DAYS = 14
BACKUP_NAME = re.compile(r"^sunflower-(\d{8})-(\d{6})(?:-\d+)?\.zip$")


class BackupError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def backup_root():
    return Path(settings.BASE_DIR) / "backups"


def create_backup(directory=None, database=None, attachment_roots=None):
    root = Path(directory) if directory else backup_root()
    root.mkdir(parents=True, exist_ok=True)
    database = database or settings.DATABASES["default"]
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M%S")
    archive = _unique_archive(root, stamp)
    partial = archive.with_suffix(".zip.partial")
    secrets = [str(database.get("PASSWORD") or "")]
    try:
        with _temp_dir() as tmp:
            dump_path = Path(tmp) / "database.dump"
            _dump(database, dump_path)
            roots = _attachment_roots() if attachment_roots is None else attachment_roots
            _write_zip(partial, dump_path, roots)
        partial.replace(archive)
        removed = prune_backups(root)
        size = archive.stat().st_size
        write_audit(
            None,
            "backup_database",
            "backups",
            stamp,
            new_value={"path": str(archive), "size": size, "removed": removed},
        )
        return archive
    except Exception as exc:
        partial.unlink(missing_ok=True)
        write_audit(
            None,
            "backup_failed",
            "backups",
            stamp,
            new_value={"error": _public_error(exc, secrets)},
        )
        if isinstance(exc, BackupError):
            raise
        raise BackupError(_public_error(exc, secrets)) from exc


def prune_backups(root, keep_days=KEEP_DAYS, today=None):
    root = Path(root)
    today = today or timezone.localdate()
    removed = []
    if not root.is_dir():
        return removed
    for path in root.iterdir():
        match = BACKUP_NAME.match(path.name)
        if match is None or not path.is_file():
            continue
        day = datetime.strptime(match.group(1), "%Y%m%d").date()
        if (today - day).days > keep_days:
            path.unlink()
            removed.append(path.name)
    return removed


def _unique_archive(root, stamp):
    archive = root / f"sunflower-{stamp}.zip"
    suffix = 2
    while archive.exists():
        archive = root / f"sunflower-{stamp}-{suffix}.zip"
        suffix += 1
    return archive


def _temp_dir():
    import tempfile

    return tempfile.TemporaryDirectory()


def _attachment_roots():
    return [Path(settings.BASE_DIR) / "private", Path(settings.BASE_DIR) / "media"]


def _dump(database, dest):
    engine = database.get("ENGINE") or ""
    if "postgresql" in engine:
        _pg_dump(database, dest)
        return
    if "sqlite" in engine:
        _sqlite_copy(database, dest)
        return
    raise BackupError("محرك قاعدة البيانات غير مدعوم في النسخ.")


def pg_dump_binary():
    chosen = (os.environ.get("PG_DUMP") or "").strip() or shutil.which("pg_dump") or ""
    if chosen and Path(chosen).is_file():
        return chosen
    if os.name == "nt":
        root = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "PostgreSQL"
        if root.is_dir():
            found = sorted(root.glob("*/bin/pg_dump.exe"))
            if found:
                return str(found[-1])
    raise BackupError("أداة pg_dump غير موجودة.")


def _pg_dump(database, dest):
    # القراءة مفتوحة لكل الصفوف. العلم يجعل pg_dump يكمل رغم قفل الكتابة على المدير.
    binary = pg_dump_binary()
    env = os.environ.copy()
    password = str(database.get("PASSWORD") or "")
    if password:
        env["PGPASSWORD"] = password
    command = [
        binary,
        "--format=custom",
        "--no-owner",
        "--enable-row-security",
        "--file",
        str(dest),
        "--host",
        str(database.get("HOST") or "localhost"),
        "--port",
        str(database.get("PORT") or "5432"),
        "--username",
        str(database.get("USER") or ""),
        str(database.get("NAME") or ""),
    ]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode != 0 or not dest.is_file():
        detail = _public_error(result.stderr or result.stdout or "تعذّر pg_dump", [password])
        raise BackupError(detail or "تعذّر pg_dump")


def _sqlite_copy(database, dest):
    source = Path(str(database.get("NAME") or ""))
    if not source.is_file():
        raise BackupError("ملف SQLite غير موجود.")
    shutil.copyfile(source, dest)


def _write_zip(archive, dump_path, roots):
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.write(dump_path, "database.dump")
        for root in roots:
            base = Path(root)
            if not base.is_dir():
                continue
            label = base.name
            for path in base.rglob("*"):
                if not path.is_file() or path.is_symlink():
                    continue
                bundle.write(path, str(Path(label) / path.relative_to(base)))


def _public_error(exc, secrets):
    text = exc if isinstance(exc, str) else str(getattr(exc, "message", exc))
    for secret in secrets:
        if secret:
            text = text.replace(secret, "")
    return text.strip()[:500]
