"""ملفات لا تُخدم من /media/. الشعار العام يبقى في MEDIA_ROOT."""

from pathlib import Path

from django.conf import settings
from django.core.files.storage import FileSystemStorage


def private_path(folder, filename):
    """مسار داخل المجلد الخاص، أو None إذا كان الاسم يحاول الخروج منه."""
    if not filename or "/" in filename or "\\" in filename or filename.startswith("."):
        return None
    root = (Path(settings.PRIVATE_MEDIA_ROOT) / folder).resolve()
    path = (root / filename).resolve()
    if path.parent != root:
        return None
    return path


class PrivateFileSystemStorage(FileSystemStorage):
    """تخزين صور الطلاب بعيدًا عن رابط media العام."""

    def __init__(self, **kwargs):
        kwargs["location"] = str(settings.PRIVATE_MEDIA_ROOT)
        kwargs["base_url"] = "/blocked-private/"
        super().__init__(**kwargs)

    def deconstruct(self):
        return ("apps.core.storage.PrivateFileSystemStorage", [], {})

    def url(self, name):
        raise ValueError("الملف لا يُفتح برابط مباشر.")


private_storage = PrivateFileSystemStorage()
